"""Cleaning, validation, and scoring of market data.

Every bar the platform uses passes through :func:`clean_bars`. Impossible rows are dropped and counted,
never repaired, and the counts travel with the series so a reader can see what was wrong with it.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np

from core.contracts.market import Timeframe
from core.contracts.schemas import OHLCVCandle
from services.market_data.providers.base import RawBars
from services.market_data.quarantine import Refused
from services.markets.calendars import TradingCalendar


@dataclass(frozen=True)
class CleanResult:
    candles: tuple[OHLCVCandle, ...]
    forming: OHLCVCandle | None
    taker_buy: tuple[float, ...] | None
    dropped: dict[str, int] = field(default_factory=dict)
    refused: tuple[Refused, ...] = ()


def bar_close_time(stamp: datetime, timeframe: Timeframe, calendar: TradingCalendar) -> datetime:
    """When a bar stops changing."""
    if timeframe.is_intraday:
        return stamp + timeframe.delta
    day = stamp.date()
    if timeframe is Timeframe.D1:
        if calendar.session(day) is None:
            # No session is named after this date (a Sunday opening, a special weekend session), so the bar is
            # only final once the date is over.
            return datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
        last_day = day
    elif timeframe is Timeframe.W1:
        last_day = day + timedelta(days=6 - day.weekday())
    else:
        last_day = date(day.year + day.month // 12, day.month % 12 + 1, 1) - timedelta(days=1)
    probe = last_day
    for _ in range(8):
        session = calendar.session(probe)
        if session is not None:
            # The closing auction can still move the daily close after continuous trading ends.
            return session.close + timedelta(minutes=calendar.closing_auction_minutes)
        probe -= timedelta(days=1)
    return datetime.combine(last_day + timedelta(days=1), datetime.min.time(), tzinfo=UTC)


_COLUMNS = ("open", "high", "low", "close", "volume")
_PROBLEMS = {
    "not_a_number": "One of the prices is not a number.",
    "non_positive_price": "One of the prices is zero or below.",
    "negative_volume": "The traded volume is below zero.",
    "impossible_range": "The opening or closing price is outside the bar's own high and low.",
}


def _row_problem(o: float, h: float, low: float, c: float, v: float) -> str | None:
    if not all(math.isfinite(x) for x in (o, h, low, c, v)):
        return "not_a_number"
    if min(o, h, low, c) <= 0.0:
        return "non_positive_price"
    if v < 0.0:
        return "negative_volume"
    # Sources round each field on its own, so allow the last digit to disagree.
    slack = 1e-9 * max(abs(h), 1.0)
    if h + slack < max(o, c) or low - slack > min(o, c) or h + slack < low:
        return "impossible_range"
    return None


def clean_bars(raw: RawBars, timeframe: Timeframe, calendar: TradingCalendar, now: datetime) -> CleanResult:
    """Sort, de-duplicate, drop impossible rows, and separate the bar still being formed."""
    dropped: dict[str, int] = {}
    refused: list[Refused] = []

    def drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    chosen: dict[datetime, tuple[float, float, float, float, float, float | None]] = {}
    for i, stamp in enumerate(raw.stamps):
        row = (raw.opens[i], raw.highs[i], raw.lows[i], raw.closes[i], raw.volumes[i])
        problem = _row_problem(*row)
        if problem is not None:
            drop(problem)
            values = {k: v for k, v in zip(_COLUMNS, row, strict=True) if math.isfinite(v)}
            refused.append(Refused(stamp, values, problem, _PROBLEMS[problem]))
            continue
        if stamp > now + timedelta(minutes=1):
            drop("future_timestamp")
            continue
        if stamp in chosen:
            drop("duplicate_timestamp")
        taker = raw.taker_buy[i] if raw.taker_buy is not None and i < len(raw.taker_buy) else None
        chosen[stamp] = (*row, taker)

    candles: list[OHLCVCandle] = []
    takers: list[float] = []
    forming: OHLCVCandle | None = None
    for stamp in sorted(chosen):
        o, h, low, c, v, taker = chosen[stamp]
        candle = OHLCVCandle(timestamp=stamp, open=o, high=max(h, o, c), low=min(low, o, c), close=c, volume=v)
        if bar_close_time(stamp, timeframe, calendar) > now:
            forming = candle
            continue
        candles.append(candle)
        if taker is not None:
            takers.append(taker)
    has_taker = raw.taker_buy is not None and len(takers) == len(candles)
    return CleanResult(tuple(candles), forming, tuple(takers) if has_taker else None, dropped, tuple(refused))


def _midnight(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=UTC)


def _period_start(day: date, timeframe: Timeframe) -> date:
    """The Monday or the first of the month that names the weekly or monthly bar around ``day``."""
    return day - timedelta(days=day.weekday()) if timeframe is Timeframe.W1 else day.replace(day=1)


def expected_last_bar(timeframe: Timeframe, calendar: TradingCalendar, now: datetime) -> datetime | None:
    """Open time of the newest bar that should be complete by ``now``.

    ``None`` when it cannot be known, for example outside the loaded holiday table.
    """
    if timeframe is Timeframe.D1:
        session = calendar.last_completed_session(now - timedelta(minutes=calendar.closing_auction_minutes))
        return datetime.combine(session.day, datetime.min.time(), tzinfo=UTC) if session else None
    if not timeframe.is_intraday:
        start = _period_start(now.date(), timeframe)
        if bar_close_time(_midnight(start), timeframe, calendar) > now:
            start = _period_start(start - timedelta(days=1), timeframe)
        return _midnight(start)
    reference = now if calendar.is_open(now) else None
    if reference is None:
        session = calendar.last_completed_session(now)
        if session is None:
            return None
        reference = session.close
    return reference - 2 * timeframe.delta


@dataclass(frozen=True)
class QualityReport:
    score: int
    issues: tuple[str, ...]
    metrics: dict[str, Any]

    @property
    def grade(self) -> str:
        return "good" if self.score >= 85 else "usable" if self.score >= 60 else "poor"

    def with_set_aside(self, count: int) -> QualityReport:
        """The same report when bars were set aside as doubtful before it was written."""
        note = f"{count} doubtful bar{'s were' if count > 1 else ' was'} set aside and not used."
        return QualityReport(
            max(0, self.score - min(15, 4 * count)), (*self.issues, note), {**self.metrics, "set_aside": count}
        )

    def as_dict(self) -> dict[str, Any]:
        return {"score": self.score, "grade": self.grade, "issues": list(self.issues), **self.metrics}


#: How a price changes on the day of a split or a bonus issue: new shares for each old one.
_SPLITS = {1.5: "3 for 2", 2.0: "2 for 1", 3.0: "3 for 1", 4.0: "4 for 1", 5.0: "5 for 1", 10.0: "10 for 1"}


def probable_split(before: float, after: float) -> str | None:
    """``2 for 1`` when a price falls to about half overnight, and the like. A fall alone is no proof of a split."""
    if after <= 0 or before <= 0:
        return None
    ratio = before / after
    return next((name for size, name in _SPLITS.items() if abs(ratio / size - 1.0) <= 0.04), None)


def assess_quality(
    candles: Sequence[OHLCVCandle],
    timeframe: Timeframe,
    calendar: TradingCalendar,
    now: datetime,
    *,
    requested: int | None = None,
    dropped: dict[str, int] | None = None,
    expects_volume: bool = True,
) -> QualityReport:
    """Score a series from 0 to 100 and list what lowered the score."""
    issues: list[str] = []
    score = 100.0
    dropped = dropped or {}
    n = len(candles)
    if n == 0:
        return QualityReport(0, ("No usable bars.",), {"bars": 0, "dropped_rows": dropped})

    bad_rows = sum(count for reason, count in dropped.items() if reason != "duplicate_timestamp")
    if bad_rows:
        share = bad_rows / (n + bad_rows)
        score -= min(40.0, 10.0 + 200.0 * share)
        issues.append(f"{bad_rows} impossible row(s) were dropped.")
    if dropped.get("duplicate_timestamp"):
        score -= min(10.0, 2.0 + dropped["duplicate_timestamp"])
        issues.append(f"{dropped['duplicate_timestamp']} repeated bar(s) were merged.")

    missing = count_missing_bars(candles, timeframe, calendar)
    if missing is not None and missing > 0:
        share = missing / (n + missing)
        score -= min(30.0, 100.0 * share)
        if share > 0.01:
            issues.append(f"{missing} expected bar(s) are missing.")

    closes = np.fromiter((c.close for c in candles), dtype=float, count=n)
    outliers = 0
    if n >= 30:
        returns = np.diff(np.log(closes))
        centre = float(np.median(returns))
        spread = float(np.median(np.abs(returns - centre))) * 1.4826
        if spread > 0:
            far = np.flatnonzero(np.abs(returns - centre) > 15.0 * spread)
            outliers = len(far)
            if outliers:
                score -= min(10.0, 3.0 * outliers)
                issues.append(f"{outliers} move(s) larger than 15 robust standard deviations. Check for splits.")
                splits = [(i, probable_split(closes[i], closes[i + 1])) for i in map(int, far)]
                for i, split in [found for found in splits if found[1] is not None][-3:]:
                    day = candles[i + 1].timestamp.date()
                    issues.append(
                        f"On {day} the price fell as in a split of {split}. If there was one, the older prices are not "
                        "adjusted for it."
                    )

    flat = sum(1 for c in candles if c.high == c.low)
    if flat / n > 0.5:
        score -= 15.0
        issues.append("Most bars have no range, so range-based indicators carry no information.")
    zero_volume = sum(1 for c in candles if c.volume == 0.0)
    if expects_volume and zero_volume / n > 0.5:
        score -= 5.0
        issues.append("Volume is missing, so volume-based indicators are unavailable.")

    closed = 0
    if timeframe is Timeframe.D1:
        closed = sum(1 for c in candles if calendar.session(c.timestamp.date()) is None)
        if closed:
            score -= min(5.0, closed)
            issues.append(f"{closed} bar(s) are dated on a weekend or holiday and may cover little or no trading.")

    late = None
    expected = expected_last_bar(timeframe, calendar, now)
    if expected is not None and candles[-1].timestamp < expected:
        late = (expected - candles[-1].timestamp).total_seconds()
        # One missing session, week, or month usually means the source has not published yet.
        days = {Timeframe.D1: 4, Timeframe.W1: 10, Timeframe.MN1: 45}.get(timeframe)
        tolerance = days * 86_400 if days is not None else 3 * timeframe.seconds
        if late > tolerance:
            score -= 25.0
            issues.append(f"The newest bar is out of date ({candles[-1].timestamp:%Y-%m-%d %H:%M} UTC).")
        elif late > 0:
            score -= 3.0
    if requested is not None and n < requested:
        score -= min(10.0, 10.0 * (requested - n) / requested)

    return QualityReport(
        max(0, round(score)),
        tuple(issues),
        {
            "bars": n,
            "requested_bars": requested,
            "missing_bars": missing,
            "dropped_rows": dropped,
            "outlier_moves": outliers,
            "zero_volume_share": round(zero_volume / n, 4),
            "closed_day_bars": closed,
            "seconds_behind": late,
            "holidays_known": calendar.holidays_known(candles[-1].timestamp.date()),
        },
    )


def count_missing_bars(candles: Sequence[OHLCVCandle], timeframe: Timeframe, calendar: TradingCalendar) -> int | None:
    """Bars the calendar says should exist between the first and last bar but do not.

    Returns ``None`` where the holiday table does not cover the period, because an unknown holiday would be
    counted as missing data.
    """
    if len(candles) < 2 or timeframe in (Timeframe.W1, Timeframe.MN1, Timeframe.S1):
        return None
    first, last = candles[0].timestamp, candles[-1].timestamp
    if not (calendar.holidays_known(first.date()) and calendar.holidays_known(last.date())):
        if calendar.kind in ("session", "futures"):
            return None
    if calendar.kind == "continuous":
        expected = round((last - first).total_seconds() / timeframe.seconds) + 1
        return max(0, expected - len(candles))
    if timeframe is Timeframe.D1:
        expected = len(calendar.sessions_between(first.date(), last.date()))
        return max(0, expected - len(candles))
    if (last - first).days > 1_500:
        return None
    present = {c.timestamp for c in candles}
    step = timeframe.delta
    missing = 0
    # Look only for holes inside a session; sources differ on where session edges fall.
    for earlier, later in zip(candles, candles[1:], strict=False):
        gap = later.timestamp - earlier.timestamp
        if gap <= step:
            continue
        probe = earlier.timestamp + step
        while probe < later.timestamp:
            if calendar.is_open(probe) and calendar.is_open(probe + step / 2) and probe not in present:
                missing += 1
            probe += step
            if missing > 100_000:
                return missing
    return missing
