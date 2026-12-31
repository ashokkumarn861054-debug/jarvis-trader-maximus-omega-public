"""What a chart picture shows, what it may mean, and what real prices say about it.

The three are never mixed. The first is measured in the picture. The second is an interpretation by fixed rules. The
third comes from a real price source, and only this one is market data. None of them says where the price will go.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import product
from time import monotonic
from typing import Any

import cv2
import numpy as np
import numpy.typing as npt

from core.contracts.market import CandleSeries
from core.contracts.schemas import OHLCVCandle
from core.contracts.vocabulary import DataClass, Timeframe
from core.exceptions import ApexError
from core.security.guards import sanitize_untrusted_text
from services.markets.names import instruments_in
from services.ocr.extractor import Word, as_printed, words_in
from services.quantitative.indicators import atr, ema, sma
from services.quantitative.structure import (
    StructureEvent,
    candle_patterns,
    chart_patterns,
    market_structure,
    nearest_levels,
    price_levels,
)
from services.vision.candles import FEWEST, Mask, PictureCandles, PictureLine, as_dict, read_candles, read_lines
from services.vision.compare import Match, find_match
from services.vision.scale import PriceScale, on_grid_lines, read_scale
from services.vision.second_look import SecondLook

Bars = Callable[[str, Timeframe, int], CandleSeries]

#: Bar sizes that are tried when the picture does not say one, the most common first.
USUAL = (Timeframe.D1, Timeframe.H1, Timeframe.M15, Timeframe.M5, Timeframe.W1, Timeframe.H4)
HISTORY = 1_000
MOST_TRIES, PATIENCE_SECONDS = 9, 15.0
#: A candle whose ends lie further off than this many pixels, or this share of the chart's height, is another one.
CLOSE_ENOUGH, CLOSE_SHARE = 3.0, 0.012
#: How well the candles have to stand out before it is said that they are not in the real prices.
CLEAR = 0.5
#: In a picture that is tilted by more degrees than this, single candles are not judged.
UPRIGHT = 0.5
#: A picture is grainy if a quarter of its points differ from their neighbours by at least this, of 255.
GRAIN = 14.0
_SIZE = {
    "M1": "1-minute", "M3": "3-minute", "M5": "5-minute", "M15": "15-minute", "M30": "30-minute", "H1": "hourly",
    "H2": "2-hour", "H4": "4-hour", "H8": "8-hour", "H12": "12-hour", "D1": "daily", "W1": "weekly", "MN1": "monthly",
}  # fmt: skip
_TREND = {1: "an uptrend", -1: "a downtrend", 0: "no clear trend"}
_AVERAGES = [(name, rule, n) for name, rule in (("EMA", ema), ("SMA", sma)) for n in (9, 10, 20, 21, 50, 100, 200)]


@dataclass(frozen=True)
class ChartReading:
    """Everything measured in one picture, in pixels."""

    candles: PictureCandles | None
    scale: PriceScale | None = None
    lines: tuple[PictureLine, ...] = ()
    #: Places where words or a line lie over the candle.
    covered: Mask = field(default_factory=lambda: np.zeros(0, dtype=bool))
    #: Instruments named in or above the chart, the nearest first.
    names: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Fit:
    match: Match
    #: Finished bars and, as the last one, the bar that is still being formed.
    bars: CandleSeries
    finished: int
    #: For every candle of the picture, whether it was compared, whether it could not be judged, and whether it differs.
    checked: Mask
    unclear: Mask
    different: Mask
    #: The last candle is an earlier state of the real one, as in a picture that was taken before it was finished.
    early: bool = False

    @classmethod
    def of(cls, match: Match, bars: CandleSeries, finished: int, candles: PictureCandles, covered: Mask) -> _Fit:
        distance = match.distance
        height = candles.box[3] - candles.box[1]
        limit = max(CLOSE_ENOUGH, CLOSE_SHARE * height, 5 * float(np.nanmedian(distance)))
        checked = np.isfinite(distance) & (np.arange(len(distance)) + match.start < finished)
        off = checked & (distance > limit)
        # Compression blurs thin ends away. That makes a candle shorter, never longer, and leaves its body in place.
        high, low, open_, close = match.off.T
        within = (high >= -limit) & (low <= limit)
        unclear = off & (covered | (within & (np.abs(close) <= limit)) | (candles.beside & (distance <= 5 * limit)))
        # A candle begins at its open and then only grows, so an unfinished one has the open of the real one and lies
        # within its range.
        last = int(np.flatnonzero(candles.seen)[-1])
        early = bool((off & ~unclear & within & (np.abs(open_) <= limit))[last])
        unclear[last] |= early
        if _tilt(match, candles) > UPRIGHT:
            unclear = off  # Leaning wicks reach into the place of the next candle.
        look = SecondLook(candles, limit)
        for i in np.flatnonzero(off & ~unclear):
            unclear[i] = look.fits(int(i), match.off[i])
        return cls(match, bars, finished, checked, unclear, off & ~unclear, early)

    @property
    def alike(self) -> int:
        return int((self.checked & ~self.unclear & ~self.different).sum())


def _tilt(match: Match, candles: PictureCandles) -> float:
    """By how many degrees the picture is turned against the real prices."""
    return abs(float(np.degrees(np.arctan(match.drift / candles.spacing))))


def _without_grain(bgr: npt.NDArray[np.uint8]) -> npt.NDArray[np.uint8]:
    """A smoother copy of a grainy picture. In the grain the text reader looks for letters for a long time."""
    grain = float(np.percentile(np.abs(bgr.astype(np.int16) - cv2.medianBlur(bgr, 3)), 75))
    return np.asarray(cv2.GaussianBlur(bgr, (0, 0), 1.0), dtype=np.uint8) if grain >= GRAIN else bgr


def read_chart(bgr: npt.NDArray[np.uint8]) -> ChartReading:
    candles = read_candles(bgr)
    if candles is None:
        return ChartReading(None)
    page = _without_grain(bgr)
    enlarge = 3.0 if bgr.shape[1] < 1_700 else 2.0 if bgr.shape[1] < 2_600 else 1.5
    left, upper, right, lower = candles.box
    margin = max(20, (lower - upper) // 4)
    rows = (max(0, upper - margin), min(bgr.shape[0], lower + margin))
    # In grain the text reader sees numbers everywhere, and some of them lie on a line.
    sure = 0.2 if candles.clear >= CLEAR else 0.7
    beside = words_in(page, (right, rows[0], candles.ends_at, rows[1]), enlarge)
    scale = read_scale(beside, upper, lower, least_sure=sure)
    if scale is None and left > 40:
        beside = words_in(page, (max(0, left - 160), rows[0], left, rows[1]), enlarge)
        scale = read_scale(beside, upper, lower, leftwards=True, least_sure=sure)
    if scale is not None:
        scale = on_grid_lines(scale, bgr, left, right)
    above, small = max(0, upper - (lower - upper)), enlarge * 2 / 3
    # A title may begin to the left of the candles, and half a name is another name.
    words = words_in(page, (max(0, left - 240), above, candles.ends_at, lower), small)
    words = [word for word in words if word.left + word.width > left - 20]
    names = _names(words, upper)
    if not names and left > 240:  # A few candles at the right edge, and the title far to the left of them.
        names = _names(words_in(page, (0, above, left, upper + (lower - upper) // 4), small), upper)
    lines = tuple(read_lines(bgr, candles))
    return ChartReading(candles, scale, lines, _covered(candles, words), names)


def _names(words: Sequence[Word], upper: int) -> tuple[str, ...]:
    """The instruments that the words name. A chart's own title stands in it or just above it."""
    lines: dict[int, list[Word]] = {}
    for word in (w for w in words if w.confidence >= 0.7):
        row = next((row for row in lines if abs(row - word.middle) <= max(4.0, word.height / 2)), round(word.middle))
        lines.setdefault(row, []).append(word)
    found: list[str] = []
    for row in sorted(lines, key=lambda row: max(0, upper - row)):
        text, _, _ = sanitize_untrusted_text(" ".join(w.text for w in sorted(lines[row], key=lambda w: w.left)))
        found += instruments_in(as_printed(text))
    return tuple(dict.fromkeys(found))


def _covered(candles: PictureCandles, words: Sequence[Word]) -> Mask:
    half = candles.spacing / 2
    out = np.asarray(candles.doubtful | (candles.x - half < 0), dtype=bool)  # The first candle may be cut in two.
    for word in words:
        if word.confidence < 0.35 or sum(c.isalnum() for c in word.text) < 4:
            continue
        beside = (candles.x + half >= word.left - 4) & (candles.x - half <= word.left + word.width + 4)
        out |= beside & (candles.bottom >= word.top - 30) & (candles.top <= word.top + word.height + 30)
    return out


# The interpretation ---------------------------------------------------------------------------------------------


def _as_bars(candles: PictureCandles, price_at: Callable[[float], float]) -> CandleSeries:
    """The candles as bars for the rules. The dates only count the places: a picture does not say when they were."""
    start = datetime(2000, 1, 1, tzinfo=UTC)
    columns = (candles.first, candles.top, candles.bottom, candles.last)
    bars = []
    for i in np.flatnonzero(candles.seen):
        opened, high, low, closed = (price_at(float(rows[i])) for rows in columns)
        day = start + timedelta(days=int(i))
        bars.append(OHLCVCandle(timestamp=day, open=opened, high=high, low=low, close=closed, volume=0.0))
    return CandleSeries(
        "PICTURE", Timeframe.D1, tuple(bars), "picture", DataClass.SIMULATED, start, has_volume=False
    )  # fmt: skip


def zones_of(bars: CandleSeries) -> list[dict[str, Any]]:
    """The nearest support and resistance and the two strongest others. A zone is half an average range wide."""
    if len(bars) < 40:
        return []
    levels = price_levels(bars)
    half = 0.25 * float(atr(bars.highs, bars.lows, bars.closes)[-1])
    chosen = [lv for lv in nearest_levels(levels) if lv is not None]
    chosen += [lv for lv in levels if lv not in chosen][: 4 - len(chosen)]
    return [
        {"kind": lv.kind, "low": lv.price - half, "high": lv.price + half, "touches": lv.touches}
        for lv in sorted(chosen, key=lambda lv: -lv.price)
    ]


def _money(value: float) -> str:
    return f"{value:,.2f}" if abs(value) >= 1 else f"{value:.5g}"


def interpretation(bars: CandleSeries, *, share_read: float, has_prices: bool) -> list[dict[str, Any]]:
    """What the shapes may mean, each with what it rests on. Fewer or unclear candles make it weaker."""
    sure = "likely" if share_read >= 0.9 and len(bars) >= 40 else "weak"
    out: list[dict[str, Any]] = []

    def add(about: str, statement: str, why: str, confidence: str = sure) -> None:
        out.append({"about": about, "statement": statement, "why": why, "confidence": confidence})

    if len(bars) >= 17:
        found = market_structure(bars)
        statement, why = f"The chart shows {_TREND[found.trend]}.", "No close has passed an earlier turning point."
        turned = False
        if found.breaks:
            sign = found.breaks[-1]
            turned = sign.event is StructureEvent.CHANGE_OF_CHARACTER
            what, side = ("rose above", "high") if sign.direction == 1 else ("fell below", "low")
            level = f" at {_money(sign.level)}" if has_prices else ""
            ago = len(bars) - 1 - sign.index
            when = "in the last candle" if ago == 0 else f"{ago} candle{'s' if ago > 1 else ''} before the last"
            why = f"The newest sign: a close {what} the {side} before it{level}, {when}."
        if turned:
            statement = f"{_TREND[-found.trend].capitalize()} may have turned into {_TREND[found.trend]}."
            why += " It is the first of its kind. A second one would confirm the turn."
        add("trend", statement, why, sure if len(found.breaks) > 1 and not turned else "weak")
    for zone in zones_of(bars):
        place = f"between {_money(zone['low'])} and {_money(zone['high'])}" if has_prices else (
            "below the last price" if zone["kind"] == "support" else "above the last price"
        )  # fmt: skip
        add("zone", f"A zone of {zone['kind']} {place}.", f"The price turned there {zone['touches']} times.")
    if len(bars) >= 40:
        recent = [p for p in chart_patterns(bars) if p.end >= len(bars) * 2 // 3 and p.fit >= 0.4][:2]
        for shape in recent:
            trigger = f" at {_money(shape.trigger)}" if has_prices else ""
            add(
                "shape", f"It looks like {_a(shape.name)}.",
                f"A close has passed its trigger{trigger}." if shape.confirmed
                else f"No close has passed its trigger{trigger} yet, so it may still come to nothing.",
                sure if shape.confirmed and shape.fit >= 0.7 else "weak",
            )  # fmt: skip
    if len(bars) >= 20:
        for candle in candle_patterns(bars, 1)[:2]:
            add("candle", f"The last candle looks like {_a(candle.name)}.", candle.description, "weak")
    return out


def _a(name: str) -> str:
    words = name.replace("_", " ")
    return words if words.endswith(("s", "soldiers", "crows")) else f"{'an' if words[0] in 'aeiou' else 'a'} {words}"


# The comparison with real prices ----------------------------------------------------------------------------------


class ChartReader:
    """Reads a picture and compares it with the bars that ``bars`` gives. It asks for real prices only."""

    def __init__(self, bars: Bars | None) -> None:
        self._bars = bars

    def report(
        self,
        reading: ChartReading,
        symbols: Sequence[str],
        frames: Sequence[Timeframe],
        *,
        frame_read: str | None = None,
    ) -> dict[str, Any]:
        """The three parts, and a question if the answer to it would change the result."""
        candles = reading.candles
        if candles is None:
            return {
                "shows": None, "meaning": [], "zones": [],
                "market": _not_compared("The candles of this picture could not be told apart."),
                "question": "Is there a sharper picture with green and red candles? This one gives only its words.",
                "drawing": None,
            }  # fmt: skip
        fit, tried = self._search(candles, reading.covered, symbols, frames)
        remark, scale = None, reading.scale
        if fit is not None and scale is not None:
            times = _times_the_real_prices(scale, candles, fit.match)
            points = 0 if times is None or times <= 0 else round(float(np.log10(times)))
            if times is None:
                remark = (
                    "The numbers beside the chart do not fit these prices. They were read wrongly or changed, so the "
                    "real prices are used."
                )
                reading = replace(reading, scale=None)
            elif points and abs(times / 10.0**points - 1) < 0.01:
                remark = "The decimal points beside the chart could not be read. They were set as in the real prices."
                reading = replace(reading, scale=scale.divided_by(10.0**points))
        price_at = reading.scale.price_at if reading.scale else fit.match.price_at if fit else None
        lowest = float(np.nanmax(candles.bottom)) + 1
        bars = _as_bars(candles, price_at or (lambda row: lowest - row))
        market = self._market(candles, reading, fit, tried, symbols, frame_read)
        if remark:
            market["notes"].append(remark)
        question = None
        if not symbols:
            question = "Which instrument is it? With its name, the picture can be compared with real prices."
        elif fit is None and len(tried) > 1 and market["state"] != "not_compared":
            question = "Is the instrument right? Choose it and the bar size to be sure."
        return {
            "shows": self._shows(candles, reading, fit, bars if price_at else None),
            "meaning": interpretation(bars, share_read=candles.share_seen, has_prices=price_at is not None),
            "zones": _zone_rows(bars, reading, fit, lowest),
            "market": market,
            "question": question,
            "drawing": _drawing(candles, reading, fit),
        }

    def _search(
        self, candles: PictureCandles, covered: Mask, symbols: Sequence[str], frames: Sequence[Timeframe]
    ) -> tuple[_Fit | None, list[dict[str, Any]]]:
        """The first instrument and bar size whose real bars look like the picture."""
        tried: list[dict[str, Any]] = []
        end = monotonic() + PATIENCE_SECONDS
        for frame, symbol in list(product(frames, symbols))[:MOST_TRIES]:
            if self._bars is None or monotonic() > end:
                break
            outcome: dict[str, Any] = {"instrument": symbol, "timeframe": frame.value}
            tried.append(outcome)
            try:
                series = self._bars(symbol, frame, HISTORY)
            except ApexError as exc:
                outcome["problem"] = str(exc)
                continue
            outcome |= {"bars": len(series), "from": series.start.isoformat() if series.start else None}
            whole = replace(series, candles=(*series.candles, series.forming)) if series.forming else series
            match = find_match(candles, whole)
            outcome["fits"] = match is not None and not match.bent
            if match is not None and match.bent:
                outcome["bent"] = True
            elif match is not None:
                return _Fit.of(match, whole, len(series), candles, covered), tried
        return None, tried

    @staticmethod
    def _shows(
        candles: PictureCandles, reading: ChartReading, fit: _Fit | None, bars: CandleSeries | None
    ) -> dict[str, Any]:
        scale = reading.scale
        lines = []
        for line in reading.lines:
            seen = np.flatnonzero(np.isfinite(line.rows))
            end, last = line.rows[seen[-1]], candles.last[np.flatnonzero(candles.seen)[-1]]
            lines.append({
                "colour": line.colour, "ends": "above" if end < last else "below",
                "at": scale.price_at(float(end)) if scale else None, "is": _average(line, fit) if fit else None,
            })  # fmt: skip
        return {
            **as_dict(candles),
            "confidence": round(candles.share_seen, 2),
            "scale": None if scale is None else {
                "low": scale.price_at(candles.box[3]), "high": scale.price_at(candles.box[1]),
                "numbers": len(scale.labels), "logarithmic": scale.logarithmic, "confidence": scale.confidence,
            },
            "last_close": None if bars is None else bars.candles[-1].close,
            # Without grid lines a number may be written some rows above or below the price it stands for.
            "give_or_take": None if scale is None else (2 if scale.on_grid else 4)
            * scale.per_pixel(float(np.nanmean(candles.last))),
            "lines": lines,
        }  # fmt: skip

    def _market(
        self, candles: PictureCandles, reading: ChartReading, fit: _Fit | None, tried: list[dict[str, Any]],
        symbols: Sequence[str], frame_read: str | None,
    ) -> dict[str, Any]:  # fmt: skip
        if fit is None:
            looked = [t for t in tried if "bars" in t]
            if not symbols:
                return _not_compared("Without the name of the instrument there is nothing to compare it with.", tried)
            if not looked:
                reason = next((t["problem"] for t in tried if "problem" in t), "No price source is set up.")
                return _not_compared(f"No real prices could be read. {reason}", tried)
            bent = next((t["instrument"] for t in looked if t.get("bent")), None)
            if bent is not None:
                return _not_compared(
                    f"The candles move like those of {bent} but do not lie where its prices are. The picture seems to "
                    "be tilted or bent, as photos of a screen often are. A screenshot can be compared.", tried,
                )  # fmt: skip
            where = " and ".join(dict.fromkeys(t["instrument"] for t in looked))
            if candles.share_seen < 0.85 or candles.seen.sum() < 25:
                return _not_compared("Too few candles were read clearly to find them among the real prices.", tried)
            if candles.clear < CLEAR:
                return _not_compared(
                    "Grain, blur, or strong compression hides the candles, so it cannot be said whether they are in "
                    "the real prices. A saved picture or a screenshot works better than a photo of the screen.", tried,
                )  # fmt: skip
            if (candles.doubtful | candles.beside).mean() > 0.2:
                return _not_compared("Lines in the colors of the candles hide too much of them to find them.", tried)
            return {
                "state": "differs", "tried": tried,
                "statement": f"These candles are not in the real prices of {where} that were looked through. It can be "
                "another instrument, an unusual bar size, an older time, or a picture that was changed.",
            }  # fmt: skip
        return _comparison(reading, candles, fit, tried, frame_read)


def _not_compared(reason: str, tried: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"state": "not_compared", "statement": reason, "tried": tried or []}


def _average(line: PictureLine, fit: _Fit) -> str | None:
    """Which average of the real closes runs where the line runs, if one does."""
    closes, match = fit.bars.closes, fit.match
    best: tuple[float, str] | None = None
    for name, rule, period in _AVERAGES:
        if len(closes) < period + 5:
            continue
        start = max(0, match.start)
        real = rule(closes, period)[start : match.start + len(line.rows)]
        rows = line.rows[start - match.start :][: len(real)]
        value = np.log(real) if match.logarithmic else real
        places = np.arange(len(real)) + start - match.start - (len(line.rows) - 1) / 2
        off = np.abs(match.slope * value + match.offset + match.drift * places - rows)
        off = off[np.isfinite(off)]
        if len(off) >= FEWEST and (best is None or np.median(off) < best[0]):
            best = (float(np.median(off)), f"{name} {period}")
    return best[1] if best is not None and best[0] <= 1.5 else None


def _zone_rows(
    bars: CandleSeries, reading: ChartReading, fit: _Fit | None, lowest: float
) -> list[dict[str, Any]]:  # fmt: skip
    """The zones with their rows in the picture, for drawing them."""
    line = reading.scale or (fit.match if fit else None)

    def row(price: float) -> float:
        if line is None:
            return lowest - price
        return line.slope * (float(np.log(price)) if line.logarithmic else price) + line.offset

    logarithmic = line is not None and line.logarithmic
    return [
        {**zone, "rows": [round(row(zone["high"])), round(row(zone["low"]))], "has_price": line is not None}
        for zone in zones_of(bars)
        if zone["low"] > 0 or not logarithmic  # A logarithmic scale has no place for zero.
    ]


def _drawing(candles: PictureCandles, reading: ChartReading, fit: _Fit | None) -> dict[str, Any]:
    """Where everything stands in the picture, for a page that draws it over the picture."""
    count = len(candles.x)
    marks = np.where(candles.seen, "read", "missed").astype(object)
    bars: list[OHLCVCandle | None] = [None] * count
    if fit is not None:
        for mark, places in (("alike", fit.checked), ("unclear", fit.unclear), ("different", fit.different)):
            marks[places] = mark
        for i in range(count):
            if 0 <= i + fit.match.start < len(fit.bars):
                bars[i] = fit.bars.candles[i + fit.match.start]
    return {
        "first_x": round(float(candles.x[0]), 2),
        "spacing": round(candles.spacing, 4),
        "top": [None if np.isnan(v) else int(v) for v in candles.top],
        "bottom": [None if np.isnan(v) else int(v) for v in candles.bottom],
        "marks": list(marks),
        "times": [None if bar is None else bar.timestamp.isoformat() for bar in bars],
        "closes": [None if bar is None else bar.close for bar in bars],
        "numbers": [[round(row, 1), price] for row, price in reading.scale.labels] if reading.scale else [],
        "ends_at": candles.ends_at,
    }


def _times_the_real_prices(scale: PriceScale, candles: PictureCandles, match: Match) -> float | None:
    """How many times the real prices the numbers beside the chart are.

    Another currency has the same ratio everywhere. If both ends of the chart disagree, the numbers were read wrongly.
    """
    high, low = (
        scale.price_at(row) / match.price_at(row)
        for row in (float(np.nanmin(candles.top)), float(np.nanmax(candles.bottom)))
    )
    return (high + low) / 2 if abs(high - low) <= 0.02 * abs(high + low) / 2 else None


def _comparison(
    reading: ChartReading, candles: PictureCandles, fit: _Fit, tried: list[dict[str, Any]], frame_read: str | None
) -> dict[str, Any]:
    match, series = fit.match, fit.bars
    first, count = max(0, match.start), len(candles.x)
    until = min(len(series), match.start + count)
    window = series.slice(first, until)
    different, alike = fit.different, fit.alike
    size = _SIZE.get(series.timeframe.value, series.timeframe.value)
    notes, state = [], "agrees"
    if different.sum() > 0.1 * max(1, alike):
        state = "changed"
        notes.append(
            "Many candles differ from the real ones. Do not rely on this picture."
            if candles.clear >= CLEAR
            else "Many candles do not lie where the real prices are. The picture was changed, or it is bent or "
            "unclear, as photos of a screen often are. Do not rely on it."
        )
    elif different.any():
        state = "partly"
        notes.append(
            "The candles named below differ from the real ones. Something may be drawn over them, or they were changed."
        )
    ratio = _times_the_real_prices(reading.scale, candles, match) if reading.scale else None
    if ratio is not None and abs(ratio - 1) > 0.01:
        state = "changed"
        notes.append(
            f"The numbers beside the chart are {ratio:.3g} times the real prices. A share split, another currency, or "
            "a change to the picture can be the reason."
        )
    if (tilt := _tilt(match, candles)) > UPRIGHT:
        notes.append(
            f"The picture is tilted by about {tilt:.1f} degrees, so a changed candle cannot be told from one that was "
            "read wrongly. A screenshot can be checked candle by candle."
        )
    if fit.early:
        notes.append(
            "The last candle begins like the real one and has not reached its whole range. That is normal if the "
            "picture was taken before this candle was finished."
        )
    if frame_read is not None and frame_read != series.timeframe.value:
        notes.append(f"The words in the picture say {_SIZE.get(frame_read, frame_read)}, but {size} bars fit.")
    count_off = int(different.sum())
    unlike = f", except {count_off} that differ{'s' if count_off == 1 else ''}" if count_off else ""
    ends = series.candles[until - 1]
    newest = series.candles[-1]
    return {
        "state": state,
        "statement": f"The candles are found in the real {size} prices of {series.symbol}{unlike}.",
        "notes": notes,
        "instrument": series.symbol,
        "timeframe": series.timeframe.value,
        "source": series.source,
        "data_state": series.state.value,
        "retrieved_at": series.retrieved_at.isoformat(),
        "currency": series.currency,
        "likeness": round(match.likeness, 3),
        "first_bar": series.candles[first].timestamp.isoformat(),
        "last_bar": ends.timestamp.isoformat(),
        "compared": int(fit.checked.sum()),
        "alike": alike,
        "unclear": int(fit.unclear.sum()),
        "different": [
            series.candles[match.start + int(i)].timestamp.isoformat() for i in np.flatnonzero(different)[-8:]
        ],
        "different_count": count_off,
        "scale_ratio": None if ratio is None else round(ratio, 4),
        "last_close": ends.close,
        "since": None if until >= len(series) else {
            "bars": len(series) - until, "close": newest.close, "pct": round((newest.close / ends.close - 1) * 100, 2),
        },
        "meaning": interpretation(window, share_read=1.0, has_prices=True),
        "tried": tried,
    }  # fmt: skip
