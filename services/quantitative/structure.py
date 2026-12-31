"""Price structure: swings, trend structure, support and resistance, and patterns.

A swing point is only known some bars after it happens. Every swing carries the bar on which it was confirmed, and
everything built on swings uses that bar, so nothing here depends on the future.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, FloatArray
from services.quantitative.indicators import atr


@dataclass(frozen=True)
class Swing:
    index: int
    confirmed_at: int
    price: float
    is_high: bool


def find_swings(highs: FloatArray, lows: FloatArray, left: int = 3, right: int = 3) -> list[Swing]:
    """Local extremes: higher (or lower) than ``left`` bars before and ``right`` bars after."""
    out: list[Swing] = []
    n = len(highs)
    for i in range(left, n - right):
        before, after = slice(i - left, i), slice(i + 1, i + right + 1)
        if highs[i] > highs[before].max() and highs[i] >= highs[after].max():
            out.append(Swing(i, i + right, float(highs[i]), True))
        if lows[i] < lows[before].min() and lows[i] <= lows[after].min():
            out.append(Swing(i, i + right, float(lows[i]), False))
    return out


def alternate(swings: Sequence[Swing]) -> list[Swing]:
    """Merge runs of the same kind, keeping the most extreme one, so highs and lows alternate."""
    out: list[Swing] = []
    for swing in swings:
        if out and out[-1].is_high == swing.is_high:
            better = swing.price > out[-1].price if swing.is_high else swing.price < out[-1].price
            if better:
                out[-1] = swing
            continue
        out.append(swing)
    return out


# Trend structure ------------------------------------------------------------------------------------------


class StructureEvent(StrEnum):
    BREAK_OF_STRUCTURE = "break_of_structure"
    CHANGE_OF_CHARACTER = "change_of_character"


@dataclass(frozen=True)
class StructureBreak:
    index: int
    event: StructureEvent
    direction: int
    level: float


@dataclass(frozen=True)
class MarketStructure:
    trend: int
    labels: tuple[tuple[int, str, float], ...]
    breaks: tuple[StructureBreak, ...]
    last_high: float | None
    last_low: float | None

    def as_dict(self) -> dict[str, Any]:
        names = {1: "uptrend", -1: "downtrend", 0: "no clear structure"}
        return {
            "trend": names[self.trend],
            "direction": self.trend,
            "swings": [{"index": i, "label": label, "price": p} for i, label, p in self.labels[-12:]],
            "breaks": [
                {"index": b.index, "event": b.event.value, "direction": b.direction, "level": b.level}
                for b in self.breaks[-6:]
            ],
            "last_swing_high": self.last_high,
            "last_swing_low": self.last_low,
        }


def market_structure(series: CandleSeries, left: int = 3, right: int = 3) -> MarketStructure:
    """Higher highs and lows, and the closes that break them.

    A close beyond the last confirmed swing in the direction of the trend is a break of structure. A close beyond it
    against the trend is a change of character, which flips the trend.
    """
    series.require(left + right + 10, "Market structure")
    highs, lows, closes = series.highs, series.lows, series.closes
    swings = find_swings(highs, lows, left, right)
    labels: list[tuple[int, str, float]] = []
    previous: dict[bool, float] = {}
    for swing in alternate(swings):
        before = previous.get(swing.is_high)
        if before is not None:
            higher = swing.price > before
            labels.append((swing.index, ("H" if higher else "L") + ("H" if swing.is_high else "L"), swing.price))
        previous[swing.is_high] = swing.price

    by_bar: dict[int, list[Swing]] = {}
    for swing in swings:
        by_bar.setdefault(swing.confirmed_at, []).append(swing)
    trend = 0
    high = low = None
    breaks: list[StructureBreak] = []
    for i in range(len(closes)):
        if high is not None and closes[i] > high:
            event = StructureEvent.CHANGE_OF_CHARACTER if trend == -1 else StructureEvent.BREAK_OF_STRUCTURE
            breaks.append(StructureBreak(i, event, 1, high))
            trend, high = 1, None
        elif low is not None and closes[i] < low:
            event = StructureEvent.CHANGE_OF_CHARACTER if trend == 1 else StructureEvent.BREAK_OF_STRUCTURE
            breaks.append(StructureBreak(i, event, -1, low))
            trend, low = -1, None
        for swing in by_bar.get(i, []):
            if swing.is_high:
                high = swing.price
            else:
                low = swing.price
    known_highs = [s.price for s in swings if s.is_high]
    known_lows = [s.price for s in swings if not s.is_high]
    return MarketStructure(
        trend,
        tuple(labels),
        tuple(breaks),
        known_highs[-1] if known_highs else None,
        known_lows[-1] if known_lows else None,
    )


# Support and resistance -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class PriceLevel:
    price: float
    kind: str
    touches: int
    last_touch: int
    strength: float
    distance_pct: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def price_levels(series: CandleSeries, *, tolerance_atr: float = 0.5, minimum_touches: int = 2) -> list[PriceLevel]:
    """Prices where swings cluster, strongest first.

    ``strength`` combines the number of touches with how recent they are. It ranks levels against each other; it is
    not a probability that the level will hold.
    """
    series.require(40, "Support and resistance")
    closes = series.closes
    reach = float(atr(series.highs, series.lows, closes)[-1]) * tolerance_atr
    price = float(closes[-1])
    if reach <= 0:
        return []
    swings = sorted(find_swings(series.highs, series.lows), key=lambda s: s.price)
    clusters: list[list[Swing]] = []
    for swing in swings:
        if clusters and swing.price - float(np.mean([s.price for s in clusters[-1]])) <= reach:
            clusters[-1].append(swing)
        else:
            clusters.append([swing])
    n = len(series)
    levels = []
    for members in clusters:
        if len(members) < minimum_touches:
            continue
        level = float(np.mean([s.price for s in members]))
        recency = sum(0.5 ** ((n - s.index) / max(50.0, n / 4.0)) for s in members)
        levels.append(
            PriceLevel(
                price=level,
                kind="support" if level < price else "resistance",
                touches=len(members),
                last_touch=max(s.index for s in members),
                strength=round(recency, 4),
                distance_pct=round((level / price - 1.0) * 100.0, 4),
            )
        )
    return sorted(levels, key=lambda lv: -lv.strength)


def nearest_levels(levels: Sequence[PriceLevel]) -> tuple[PriceLevel | None, PriceLevel | None]:
    """The closest support below and resistance above."""
    below = [lv for lv in levels if lv.kind == "support"]
    above = [lv for lv in levels if lv.kind == "resistance"]
    return (
        max(below, key=lambda lv: lv.price) if below else None,
        min(above, key=lambda lv: lv.price) if above else None,
    )


def fibonacci_levels(series: CandleSeries, lookback: int = 120) -> dict[str, Any]:
    """Retracement levels of the largest recent move, from its first extreme to its last."""
    window = series.tail(lookback).require(20, "Fibonacci levels")
    top, bottom = int(np.argmax(window.highs)), int(np.argmin(window.lows))
    high, low = float(window.highs[top]), float(window.lows[bottom])
    rising = bottom < top
    ratios = (0.236, 0.382, 0.5, 0.618, 0.786)
    span = high - low
    return {
        "from": low if rising else high,
        "to": high if rising else low,
        "direction": "up" if rising else "down",
        "levels": {str(r): (high - r * span) if rising else (low + r * span) for r in ratios},
    }


# Gaps and sweeps ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FairValueGap:
    index: int
    direction: int
    low: float
    high: float
    filled: bool


def fair_value_gaps(series: CandleSeries, *, minimum_atr: float = 0.25) -> list[FairValueGap]:
    """Three-bar gaps where the first and third bars do not overlap."""
    if len(series) < 20:
        return []
    highs, lows = series.highs, series.lows
    reach = atr(highs, lows, series.closes) * minimum_atr
    out: list[FairValueGap] = []
    for i in range(15, len(series)):
        if lows[i] - highs[i - 2] > reach[i]:
            low, high = float(highs[i - 2]), float(lows[i])
            out.append(FairValueGap(i, 1, low, high, bool(np.any(lows[i + 1 :] <= low))))
        elif lows[i - 2] - highs[i] > reach[i]:
            low, high = float(highs[i]), float(lows[i - 2])
            out.append(FairValueGap(i, -1, low, high, bool(np.any(highs[i + 1 :] >= high))))
    return out


@dataclass(frozen=True)
class LiquiditySweep:
    index: int
    level: float
    direction: int
    depth_atr: float
    volume_ratio: float | None


def liquidity_sweeps(series: CandleSeries, *, minimum_depth_atr: float = 0.05) -> list[LiquiditySweep]:
    """Bars that trade beyond a confirmed swing and close back inside it.

    ``direction`` is where price turned: 1 after a sweep below a low, -1 after a sweep above a high. This is inferred
    from bars. It shows that stops beyond the swing could have been reached, not that they were.
    """
    if len(series) < 30:
        return []
    highs, lows, closes, volumes = series.highs, series.lows, series.closes, series.volumes
    reach = atr(highs, lows, closes)
    waiting = sorted(find_swings(highs, lows), key=lambda s: s.confirmed_at)
    active: list[Swing] = []
    out: list[LiquiditySweep] = []
    for i in range(15, len(series)):
        while waiting and waiting[0].confirmed_at < i:
            active.append(waiting.pop(0))
        kept: list[Swing] = []
        for swing in active:
            beyond = highs[i] - swing.price if swing.is_high else swing.price - lows[i]
            if beyond <= 0:
                kept.append(swing)
                continue
            back_inside = closes[i] < swing.price if swing.is_high else closes[i] > swing.price
            depth = beyond / reach[i] if reach[i] > 0 else 0.0
            if back_inside and depth >= minimum_depth_atr:
                usual = float(volumes[max(0, i - 20) : i].mean()) if series.has_volume else 0.0
                ratio = float(volumes[i]) / usual if usual > 0 else None
                out.append(LiquiditySweep(i, swing.price, -1 if swing.is_high else 1, float(depth), ratio))
        active = kept[-40:]
    return out


@dataclass(frozen=True)
class OrderBlock:
    index: int
    #: 1 for the bar before a large move up, -1 for the bar before a large move down.
    direction: int
    low: float
    high: float
    #: Whether price has traded back into the zone since the move.
    revisited: bool


def order_blocks(series: CandleSeries, *, impulse_atr: float = 1.8, look_back: int = 3) -> list[OrderBlock]:
    """The last opposite bar before a bar whose body is much larger than the usual range.

    The usual range is the one known before the large bar, so a block never depends on later bars. The zone is a
    place some traders watch. Nothing in bar data shows that large orders rest there.
    """
    if len(series) < 30:
        return []
    opens, highs, lows, closes = series.opens, series.highs, series.lows, series.closes
    usual = atr(highs, lows, closes)
    out: list[OrderBlock] = []
    for i in range(15, len(series)):
        body = closes[i] - opens[i]
        if abs(body) <= impulse_atr * usual[i - 1]:
            continue
        direction = 1 if body > 0 else -1
        for j in range(i - 1, max(-1, i - 1 - look_back), -1):
            if (closes[j] - opens[j]) * direction >= 0:
                continue
            low, high = float(lows[j]), float(highs[j])
            later = lows[i + 1 :] <= high if direction > 0 else highs[i + 1 :] >= low
            out.append(OrderBlock(j, direction, low, high, bool(np.any(later))))
            break
    return out


# Candlestick patterns -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CandlePattern:
    name: str
    index: int
    direction: int
    description: str


def candle_patterns(series: CandleSeries, lookback: int = 5) -> list[CandlePattern]:
    """Named candle shapes in the newest ``lookback`` bars, newest first.

    Reversal shapes are only reported after a move in the opposite direction, because the same shape inside a range
    has no such meaning.
    """
    series.require(20, "Candlestick patterns")
    o, h, low, c = series.opens, series.highs, series.lows, series.closes
    body, span = np.abs(c - o), np.maximum(h - low, 1e-12)
    top_wick, bottom_wick = h - np.maximum(o, c), np.minimum(o, c) - low
    usual_body = np.array([body[max(0, i - 14) : i].mean() if i else 0.0 for i in range(len(c))])
    out: list[CandlePattern] = []

    def add(name: str, i: int, direction: int, description: str) -> None:
        out.append(CandlePattern(name, i, direction, description))

    for i in range(len(c) - 1, max(9, len(c) - 1 - lookback), -1):
        move = float(c[i - 1] - c[i - 6]) / float(span[i - 6 : i].mean())
        fell, rose = move < -1.0, move > 1.0
        green, red = c[i] > o[i], c[i] < o[i]
        was_green, was_red = c[i - 1] > o[i - 1], c[i - 1] < o[i - 1]
        big = body[i] > 1.2 * usual_body[i]
        if body[i] <= 0.1 * span[i]:
            add("doji", i, 0, "Open and close are almost equal.")
        elif bottom_wick[i] >= 2 * body[i] and top_wick[i] <= 0.3 * body[i] + 0.05 * span[i]:
            if fell:
                add("hammer", i, 1, "A long lower wick after a fall.")
            elif rose:
                add("hanging_man", i, -1, "A long lower wick after a rise.")
        elif top_wick[i] >= 2 * body[i] and bottom_wick[i] <= 0.3 * body[i] + 0.05 * span[i]:
            if rose:
                add("shooting_star", i, -1, "A long upper wick after a rise.")
            elif fell:
                add("inverted_hammer", i, 1, "A long upper wick after a fall.")
        if big and green and was_red and c[i] >= o[i - 1] and o[i] <= c[i - 1] and fell:
            add("bullish_engulfing", i, 1, "A rising body covers the falling body before it.")
        if big and red and was_green and c[i] <= o[i - 1] and o[i] >= c[i - 1] and rose:
            add("bearish_engulfing", i, -1, "A falling body covers the rising body before it.")
        small_middle = body[i - 1] < 0.5 * body[i - 2]
        if c[i - 2] < o[i - 2] and small_middle and green and c[i] > (o[i - 2] + c[i - 2]) / 2 and fell:
            add("morning_star", i, 1, "A fall, a pause, then a rise back above the middle of the fall.")
        if c[i - 2] > o[i - 2] and small_middle and red and c[i] < (o[i - 2] + c[i - 2]) / 2 and rose:
            add("evening_star", i, -1, "A rise, a pause, then a fall back below the middle of the rise.")
        three = slice(i - 2, i + 1)
        if np.all(c[three] > o[three]) and np.all(np.diff(c[three]) > 0) and np.all(body[three] > 0.5 * span[three]):
            add("three_white_soldiers", i, 1, "Three strong rises in a row.")
        if np.all(c[three] < o[three]) and np.all(np.diff(c[three]) < 0) and np.all(body[three] > 0.5 * span[three]):
            add("three_black_crows", i, -1, "Three strong falls in a row.")
        if h[i] <= h[i - 1] and low[i] >= low[i - 1]:
            add("inside_bar", i, 0, "The whole bar is inside the one before it.")
    return out


# Chart patterns -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ChartPattern:
    name: str
    direction: int
    start: int
    end: int
    confirmed: bool
    trigger: float
    invalidation: float
    measured_target: float
    fit: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def chart_patterns(series: CandleSeries, lookback: int = 150) -> list[ChartPattern]:
    """Double tops and bottoms, head and shoulders, and triangles in the recent bars.

    A pattern is ``confirmed`` when a close has crossed its trigger. ``fit`` is how well the points match the ideal
    shape, from 0 to 1. The target is the conventional measured move and has no statistical backing on its own.
    """
    window = series.tail(lookback).require(40, "Chart patterns")
    offset = len(series) - len(window)
    highs, lows, closes = window.highs, window.lows, window.closes
    unit = float(atr(highs, lows, closes)[-1])
    if unit <= 0:
        return []
    points = alternate(find_swings(highs, lows))
    out: list[ChartPattern] = []

    def confirmed_after(index: int, level: float, direction: int) -> bool:
        later = closes[index + 1 :]
        return bool(np.any(later > level)) if direction == 1 else bool(np.any(later < level))

    for a, b, c in zip(points, points[1:], points[2:], strict=False):
        # Two similar extremes with a clear swing between them.
        gap, height = abs(a.price - c.price), abs(b.price - (a.price + c.price) / 2)
        if gap > 0.75 * unit or height < 2.0 * unit or c.index - a.index < 8:
            continue
        direction = -1 if a.is_high else 1
        extreme = max(a.price, c.price) if a.is_high else min(a.price, c.price)
        out.append(
            ChartPattern(
                "double_top" if a.is_high else "double_bottom",
                direction,
                a.index + offset,
                c.index + offset,
                confirmed_after(c.index, b.price, direction),
                b.price,
                extreme,
                b.price + direction * height,
                round(1.0 - gap / (0.75 * unit), 3),
            )
        )
    for s1, n1, head, n2, s2 in zip(points, points[1:], points[2:], points[3:], points[4:], strict=False):
        sign = 1 if s1.is_high else -1
        shoulders = (s1.price + s2.price) / 2
        rise = (head.price - shoulders) * sign
        uneven = abs(s1.price - s2.price)
        neck = (n1.price + n2.price) / 2
        if rise < 1.0 * unit or uneven > 1.0 * unit or abs(n1.price - n2.price) > 1.5 * unit:
            continue
        height = abs(head.price - neck)
        out.append(
            ChartPattern(
                "head_and_shoulders" if s1.is_high else "inverse_head_and_shoulders",
                -sign,
                s1.index + offset,
                s2.index + offset,
                confirmed_after(s2.index, neck, -sign),
                neck,
                s2.price,
                neck - sign * height,
                round(1.0 - uneven / (1.0 * unit), 3),
            )
        )
    triangle = _triangle(points, closes, unit, offset)
    if triangle is not None:
        out.append(triangle)
    return sorted(out, key=lambda p: (-p.end, -p.fit))


def _triangle(points: Sequence[Swing], closes: FloatArray, unit: float, offset: int) -> ChartPattern | None:
    """Converging lines through the last three highs and the last three lows."""
    tops = [p for p in points if p.is_high][-3:]
    bottoms = [p for p in points if not p.is_high][-3:]
    if len(tops) < 3 or len(bottoms) < 3:
        return None
    n = len(closes)
    top = np.polyfit([p.index for p in tops], [p.price for p in tops], 1)
    bottom = np.polyfit([p.index for p in bottoms], [p.price for p in bottoms], 1)
    error = max(
        max(abs(float(np.polyval(top, p.index)) - p.price) for p in tops),
        max(abs(float(np.polyval(bottom, p.index)) - p.price) for p in bottoms),
    )
    start = min(tops[0].index, bottoms[0].index)
    width_then = float(np.polyval(top, start) - np.polyval(bottom, start))
    width_now = float(np.polyval(top, n - 1) - np.polyval(bottom, n - 1))
    if error > 0.75 * unit or width_then < 2.0 * unit or not 0 < width_now < 0.6 * width_then:
        return None
    flat = 0.02 * unit
    if abs(top[0]) < flat < bottom[0]:
        name, direction = "ascending_triangle", 1
    elif abs(bottom[0]) < flat < -top[0]:
        name, direction = "descending_triangle", -1
    else:
        name, direction = "symmetrical_triangle", 0
    upper, lower = float(np.polyval(top, n - 1)), float(np.polyval(bottom, n - 1))
    price = float(closes[-1])
    broke = 1 if price > upper else -1 if price < lower else 0
    bias = broke or direction or 1
    return ChartPattern(
        name,
        broke or direction,
        start + offset,
        n - 1 + offset,
        broke != 0,
        upper if bias == 1 else lower,
        lower if bias == 1 else upper,
        (upper if bias == 1 else lower) + bias * width_then,
        round(1.0 - error / (0.75 * unit), 3),
    )


# Breakouts and reversals ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Breakout:
    direction: int
    level: float
    index: int
    margin_atr: float
    volume_ratio: float | None
    held: bool
    squeeze: bool


def detect_breakout(series: CandleSeries, period: int = 20, within: int = 3) -> Breakout | None:
    """A close beyond the range of the ``period`` bars before it, in the newest ``within`` bars."""
    series.require(period + within + 20, "Breakout detection")
    highs, lows, closes, volumes = series.highs, series.lows, series.closes, series.volumes
    unit = atr(highs, lows, closes)
    n = len(closes)
    for i in range(n - within, n):
        top, bottom = float(highs[i - period : i].max()), float(lows[i - period : i].min())
        direction = 1 if closes[i] > top else -1 if closes[i] < bottom else 0
        if direction == 0:
            continue
        level = top if direction == 1 else bottom
        usual = float(volumes[i - period : i].mean()) if series.has_volume else 0.0
        spans = np.array([np.ptp(closes[j - period : j]) for j in range(max(period, i - 100), i + 1)])
        return Breakout(
            direction=direction,
            level=level,
            index=i,
            margin_atr=float(abs(closes[i] - level) / unit[i]) if unit[i] > 0 else 0.0,
            volume_ratio=float(volumes[i]) / usual if usual > 0 else None,
            held=bool(np.all((closes[i:] - level) * direction > 0)),
            squeeze=bool(spans[-1] <= np.quantile(spans, 0.25)),
        )
    return None


def oscillator_divergence(
    series: CandleSeries, oscillator: FloatArray, lookback: int = 60
) -> tuple[int, dict[str, float]] | None:
    """Price and an oscillator disagreeing at the last two confirmed swings.

    Returns 1 for a bullish divergence, -1 for a bearish one, with the values compared.
    """
    swings = [s for s in find_swings(series.highs, series.lows) if s.index >= len(series) - lookback]
    for is_high, direction in ((False, 1), (True, -1)):
        pair = [s for s in swings if s.is_high == is_high][-2:]
        if len(pair) < 2 or pair[1].index < len(series) - 15:
            continue
        first, second = pair
        a, b = float(oscillator[first.index]), float(oscillator[second.index])
        if not (np.isfinite(a) and np.isfinite(b)):
            continue
        price_extends = second.price > first.price if is_high else second.price < first.price
        oscillator_fades = b < a - 1.0 if is_high else b > a + 1.0
        if price_extends and oscillator_fades:
            return direction, {
                "first_price": first.price,
                "second_price": second.price,
                "first_oscillator": a,
                "second_oscillator": b,
            }
    return None
