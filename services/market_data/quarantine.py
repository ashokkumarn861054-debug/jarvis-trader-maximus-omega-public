"""Prices that are set aside because they are probably wrong, until something confirms them.

Two mistakes reach every price source sooner or later. One bar shows a price far away and the next is back where it
was, which is nearly always a wrong print. Or the newest price is suddenly far from the last one. That can be a mistake,
a split, or a crash, and in that moment nobody can know.

A doubtful bar is left out of the series and written down with its numbers. It comes back when the next bar agrees or
when the newest price, once believed, is near it. A doubtful newest price counts as out of date, so nothing is bought,
sold, or signalled on it. It is believed as soon as a second source shows the same or it is still there two minutes
later. An administrator can decide earlier, and each decision is logged.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy import select

from core.contracts.market import CandleSeries, Timeframe
from core.contracts.schemas import MarketClass, MarketQuote, OHLCVCandle
from core.exceptions import NotFoundError
from core.observability import METRICS, get_logger
from infrastructure.database.models import SetAsideRecord
from infrastructure.database.session import DatabaseManager
from services.markets.instruments import Instrument

log = get_logger(__name__)

#: How far a price may be from its neighbours, as a share of the price. NSE and BSE stop a share at 20% a day, and an
#: index that moves 20% closes the whole market.
_LIMITS = {
    MarketClass.STOCKS: 0.25,
    MarketClass.ETFS: 0.25,
    MarketClass.INDICES: 0.21,
    MarketClass.FOREX: 0.06,
    MarketClass.COMMODITIES: 0.15,
    MarketClass.CRYPTO: 0.35,
}
#: And it has to be this many usual bar ranges away, so that a calm market and a wild one are treated alike.
_RANGES = 12.0
_LONGER = {Timeframe.W1: 2.0, Timeframe.MN1: 3.0}
_CONFIRMED_AFTER = timedelta(minutes=2)
#: A price that was believed is a yardstick for this long. After that the last daily close takes over.
_YARDSTICK = timedelta(minutes=15)
_LATELY = timedelta(days=1)
_SAME = 0.02
#: A share that costs less than a rupee moves by a tenth with one tick, so a jump has to be this many ticks as well.
_TICKS = 10
#: More broken rows than this, and the whole answer of a source is refused.
_BROKEN_SHARE = 0.10
_AT_ONCE = 50

HELD, RELEASED = "held", "released"


def limit_for(instrument: Instrument) -> float:
    """A volatility index doubles in a panic, so it has nearly no limit."""
    return 1.5 if "VIX" in instrument.symbol else _LIMITS.get(instrument.market, 0.25)


def doubtful_bars(candles: Sequence[OHLCVCandle], limit: float, *, newest: bool, least: float = 0.0) -> dict[int, str]:
    """Places of the bars to set aside, and why.

    ``newest`` says that the last bar really is the newest there is, and ``least`` is a distance that is never too far.
    """
    n = len(candles)
    if n < 5:
        return {}
    high = np.fromiter((c.high for c in candles), dtype=float, count=n)
    low = np.fromiter((c.low for c in candles), dtype=float, count=n)
    close = np.fromiter((c.close for c in candles), dtype=float, count=n)
    opened = np.fromiter((c.open for c in candles), dtype=float, count=n)
    least = max(least, _RANGES * float(np.median(high - low)))
    before = close[:-2]
    above = high[1:-1] - np.maximum(high[:-2], high[2:])
    below = np.minimum(low[:-2], low[2:]) - low[1:-1]
    away = np.maximum(above, below)
    back = np.abs(opened[2:] / before - 1.0) < limit / 3.0
    found: dict[int, str] = {}
    for i in np.flatnonzero((away > limit * before) & (away > least) & back):
        size = f"{away[i] / before[i]:.0%}"
        found[int(i) + 1] = f"It reached {size} beyond the bars around it, and the next bar was back at the old price."
    if newest:
        last = max(high[-1] - high[-3:-1].max(), low[-3:-1].min() - low[-1])
        if last > limit * close[-2] and last > least:
            size = f"{last / close[-2]:.0%}"
            found[n - 1] = f"The newest bar is {size} beyond the ones before it. It counts when the next bar agrees."
    return found


@dataclass(frozen=True)
class Refused:
    """A row or a price that is not used."""

    stamp: datetime
    values: dict[str, float]
    code: str
    detail: str


@dataclass(frozen=True)
class _Doubt:
    price: float
    since: datetime
    stamp: datetime
    source: str


class Quarantine:
    def __init__(self, db: DatabaseManager | None, clock: Callable[[], datetime]) -> None:
        self._db, self._clock = db, clock
        self._lock = threading.Lock()
        self._believed: dict[str, tuple[float, datetime]] = {}
        self._waiting: dict[str, _Doubt] = {}
        self._released: dict[tuple[str, str, str], set[int]] | None = None

    # Bars -----------------------------------------------------------------------------------------------------

    def screen(self, series: CandleSeries, instrument: Instrument, *, newest: bool) -> CandleSeries:
        """The series without its doubtful bars. A bar that somebody released stays."""
        if not series.is_real:
            return series
        limit = limit_for(instrument) * _LONGER.get(series.timeframe, 1.0)
        found = doubtful_bars(series.candles, limit, newest=newest, least=_TICKS * instrument.tick_size)
        if len(series) - 1 in found and self._agrees(instrument, series.candles[-1].close, limit):
            del found[len(series) - 1]
        released = self._released_for(series) if found else set()
        found = {i: why for i, why in found.items() if int(series.candles[i].timestamp.timestamp()) not in released}
        if not found:
            return series
        rows = [
            Refused(c.timestamp, {"open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume},
                    "far_from_neighbours", found[i])
            for i, c in enumerate(series.candles) if i in found
        ]  # fmt: skip
        self.write(series.symbol, series.timeframe.value, series.source, rows)
        taker = series.taker_buy_volume
        keep = [i for i in range(len(series.candles)) if i not in found]
        return replace(
            series,
            candles=tuple(series.candles[i] for i in keep),
            taker_buy_volume=tuple(taker[i] for i in keep) if taker is not None else None,
            quality={**series.quality, "set_aside": series.quality.get("set_aside", 0) + len(found)},
            steps=(*series.steps, f"{len(found)} doubtful bar{'s' if len(found) > 1 else ''} set aside"),
        )

    def _agrees(self, instrument: Instrument, close: float, limit: float) -> bool:
        """Whether a newest price that was believed lately is near this one."""
        with self._lock:
            known = self._believed.get(instrument.symbol)
        return known is not None and self._clock() - known[1] <= _LATELY and abs(close / known[0] - 1.0) < limit / 2.0

    @staticmethod
    def broken(rows: int, refused: int) -> str | None:
        """Why a whole answer is not used: a source that sends many impossible rows cannot be trusted with the rest."""
        if refused >= 3 and refused > _BROKEN_SHARE * rows:
            return f"{refused} of {rows} bars were impossible, so none of them is used."
        return None

    def write(self, instrument: str, timeframe: str, source: str, rows: Iterable[Refused]) -> None:
        """Keep the numbers and the reason. The same row is written once."""
        wanted = {int(r.stamp.timestamp()): r for r in list(rows)[-_AT_ONCE:]}
        METRICS.increment("prices_set_aside_total", len(wanted), provider=source)
        if self._db is None or not wanted:
            return
        where = (
            SetAsideRecord.instrument == instrument, SetAsideRecord.timeframe == timeframe,
            SetAsideRecord.source == source, SetAsideRecord.ts.in_(wanted),
        )  # fmt: skip
        with self._db.read_session() as db:
            known = set(db.execute(select(SetAsideRecord.ts).where(*where)).scalars())
        fresh = [ts for ts in wanted if ts not in known]
        if not fresh:
            return
        log.warning("prices_set_aside", extra={"instrument": instrument, "source": source, "count": len(fresh)})
        with self._db.session() as db:
            for ts in fresh:
                row = wanted[ts]
                db.add(
                    SetAsideRecord(
                        id=f"aside_{uuid.uuid4().hex[:20]}", instrument=instrument, timeframe=timeframe, source=source,
                        ts=ts, values_json=row.values, reason=row.code, detail=row.detail, state=HELD,
                        found_at=self._clock(),
                    )
                )  # fmt: skip

    def _released_for(self, series: CandleSeries) -> set[int]:
        released = self._released
        if released is None:
            released = {}
            if self._db is not None:
                with self._db.read_session() as db:
                    query = select(
                        SetAsideRecord.instrument, SetAsideRecord.timeframe, SetAsideRecord.source, SetAsideRecord.ts
                    ).where(SetAsideRecord.state == RELEASED)
                    for symbol, frame, source, ts in db.execute(query):
                        released.setdefault((symbol, frame, source), set()).add(ts)
            self._released = released
        return released.get((series.symbol, series.timeframe.value, series.source), set())

    # The newest price -------------------------------------------------------------------------------------------

    def judge(self, instrument: Instrument, quote: MarketQuote, last_close: Callable[[], float | None]) -> str | None:
        """Why the newest price is not believed yet, or ``None`` when it is."""
        price = quote.last if quote.last is not None else quote.mid
        if not quote.data_class.is_real or price <= 0:
            return None
        now, symbol = self._clock(), instrument.symbol
        with self._lock:
            known, waiting = self._believed.get(symbol), self._waiting.get(symbol)
        yardstick = known[0] if known is not None and now - known[1] <= _YARDSTICK else last_close()
        gap = abs(price / yardstick - 1.0) if yardstick else 0.0
        if gap <= limit_for(instrument) or self._confirms(waiting, quote, price, now):
            with self._lock:
                self._believed[symbol] = (price, now)
                self._waiting.pop(symbol, None)
            return None
        why = f"it is {gap:.0%} away from the last price that was believed, and nothing confirms it yet"
        if waiting is None or abs(price / waiting.price - 1.0) > _SAME:
            with self._lock:
                self._waiting[symbol] = _Doubt(price, now, quote.timestamp, quote.provider)
            values = {"price": price, "believed": float(yardstick or 0.0)}
            self.write(symbol, "", quote.provider, [Refused(quote.timestamp, values, "far_from_last_price", why)])
        return why

    @staticmethod
    def _confirms(waiting: _Doubt | None, quote: MarketQuote, price: float, now: datetime) -> bool:
        """A second source says the same, or the same source says it again, with a newer time, two minutes later."""
        if waiting is None or abs(price / waiting.price - 1.0) > _SAME:
            return False
        later = now - waiting.since >= _CONFIRMED_AFTER and quote.timestamp > waiting.stamp
        return quote.provider != waiting.source or later

    # Reading and deciding ----------------------------------------------------------------------------------------

    def all(self, *, instrument: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if self._db is None:
            return []
        query = select(SetAsideRecord).order_by(SetAsideRecord.found_at.desc(), SetAsideRecord.ts.desc()).limit(limit)
        if instrument is not None:
            query = query.where(SetAsideRecord.instrument == instrument)
        with self._db.read_session() as db:
            return [_view(r) for r in db.execute(query).scalars()]

    def decide(self, record_id: str, *, release: bool, actor: str) -> dict[str, Any]:
        """``release`` says that the price was real, so it is used from now on. The other way takes that back."""
        if self._db is None:
            raise NotFoundError("Nothing is stored.")
        with self._db.session() as db:
            row = db.get(SetAsideRecord, record_id)
            if row is None:
                raise NotFoundError("This price is not on the list.")
            row.state, row.decided_by, row.decided_at = RELEASED if release else HELD, actor, self._clock()
            if release and row.timeframe == "":
                with self._lock:
                    self._believed[row.instrument] = (float(row.values_json["price"]), self._clock())
                    self._waiting.pop(row.instrument, None)
            self._db.append_audit_event(
                db, "PRICE_RELEASED" if release else "PRICE_HELD", actor,
                {"instrument": row.instrument, "timeframe": row.timeframe, "source": row.source, "ts": row.ts},
            )  # fmt: skip
            view = _view(row)
        self._released = None
        return view


def _view(row: SetAsideRecord) -> dict[str, Any]:
    return {
        "id": row.id, "instrument": row.instrument, "timeframe": row.timeframe or None, "source": row.source,
        "at": datetime.fromtimestamp(row.ts, UTC).isoformat(), "values": row.values_json, "reason": row.reason,
        "detail": row.detail, "state": row.state, "found_at": row.found_at.isoformat(),
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
    }  # fmt: skip


__all__ = ["Quarantine", "Refused", "doubtful_bars", "limit_for"]
