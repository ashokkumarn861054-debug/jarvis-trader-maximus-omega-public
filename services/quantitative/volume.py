"""Volume-based analysis: VWAP, volume and market profile, cumulative delta, and order-flow imbalance.

Two kinds of buying and selling pressure appear here and are never mixed up:

* **Measured** uses the exchange's own record of which side started each trade, or changes in the real order
  book.
* **Estimated** infers it from the shape of each bar. It is labelled as a proxy everywhere it is shown.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, FloatArray, OrderBookSnapshot, TradePrint
from core.exceptions import InsufficientDataError
from services.markets.calendars import TradingCalendar
from services.quantitative.arrays import rolling_mean, rolling_std


def typical_price(series: CandleSeries) -> FloatArray:
    return np.asarray((series.highs + series.lows + series.closes) / 3.0, dtype=np.float64)


def _need_volume(series: CandleSeries, purpose: str) -> FloatArray:
    volumes = series.volumes
    if not series.has_volume or not np.any(volumes > 0):
        raise InsufficientDataError(f"{purpose} needs traded volume, and the source has none for {series.symbol}.")
    return volumes


def session_ids(series: CandleSeries, calendar: TradingCalendar) -> np.ndarray:
    """A number per bar that changes when a new trading session begins."""
    days = [calendar_day(c.timestamp, calendar) for c in series.candles]
    out = np.zeros(len(days), dtype=np.int64)
    for i in range(1, len(days)):
        out[i] = out[i - 1] + (days[i] != days[i - 1])
    return out


def calendar_day(stamp: datetime, calendar: TradingCalendar) -> Any:
    session = calendar.current_session(stamp)
    return session.day if session is not None else stamp.astimezone(calendar.tz).date()


@dataclass(frozen=True)
class VwapBands:
    vwap: FloatArray
    upper: FloatArray
    lower: FloatArray


def session_vwap(series: CandleSeries, calendar: TradingCalendar, deviations: float = 2.0) -> VwapBands:
    """Volume-weighted average price that restarts each session, with volume-weighted deviation bands."""
    volumes = _need_volume(series, "VWAP")
    if not series.timeframe.is_intraday:
        raise InsufficientDataError("Session VWAP needs intraday bars. Use an anchored VWAP on daily bars.")
    price = typical_price(series)
    ids = session_ids(series, calendar)
    starts = np.concatenate([[True], ids[1:] != ids[:-1]])
    return _vwap_from(price, volumes, starts, deviations)


def anchored_vwap(series: CandleSeries, anchor: int, deviations: float = 2.0) -> VwapBands:
    """VWAP from the bar at index ``anchor`` onwards. Earlier bars are NaN."""
    volumes = _need_volume(series, "Anchored VWAP")
    if not 0 <= anchor < len(series):
        raise InsufficientDataError("The anchor is outside the series.")
    starts = np.zeros(len(series), dtype=bool)
    starts[anchor] = True
    return _vwap_from(typical_price(series), volumes, starts, deviations)


def _vwap_from(price: FloatArray, volume: FloatArray, starts: np.ndarray, deviations: float) -> VwapBands:
    first = int(np.argmax(starts))
    group = np.cumsum(starts)
    # Measured from the first price, so that squaring large prices does not lose precision.
    origin = float(price[0])
    moved = price - origin
    pv, v, ppv = np.cumsum(moved * volume), np.cumsum(volume), np.cumsum(moved * moved * volume)
    begin = np.flatnonzero(starts)
    base = begin[np.maximum(group - 1, 0)]

    def since_start(total: FloatArray) -> FloatArray:
        before = np.where(base > 0, total[np.maximum(base - 1, 0)], 0.0)
        return np.asarray(total - before, dtype=np.float64)

    sum_v = since_start(v)
    with np.errstate(divide="ignore", invalid="ignore"):
        vwap = np.where(sum_v > 0, since_start(pv) / sum_v, np.nan)
        variance = np.where(sum_v > 0, since_start(ppv) / sum_v - vwap * vwap, np.nan)
    spread = deviations * np.sqrt(np.maximum(variance, 0.0))
    vwap = vwap + origin
    vwap[:first] = np.nan
    return VwapBands(vwap, vwap + spread, vwap - spread)


# Profiles -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Profile:
    """How activity was spread across prices."""

    kind: str
    edges: FloatArray
    weights: FloatArray
    point_of_control: float
    value_area_low: float
    value_area_high: float
    value_area_share: float
    high_volume_nodes: tuple[float, ...] = ()
    low_volume_nodes: tuple[float, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        centres = (self.edges[:-1] + self.edges[1:]) / 2.0
        return {
            "kind": self.kind,
            "levels": [
                {"price": round(float(p), 8), "weight": round(float(w), 6)}
                for p, w in zip(centres, self.weights, strict=True)
            ],
            "point_of_control": self.point_of_control,
            "value_area_low": self.value_area_low,
            "value_area_high": self.value_area_high,
            "value_area_share": round(self.value_area_share, 4),
            "high_volume_nodes": list(self.high_volume_nodes),
            "low_volume_nodes": list(self.low_volume_nodes),
        }


def _profile(kind: str, edges: FloatArray, weights: FloatArray, share: float) -> Profile:
    total = float(weights.sum())
    if total <= 0:
        raise InsufficientDataError("There is no activity to build a profile from.")
    centres = (edges[:-1] + edges[1:]) / 2.0
    peak = int(np.argmax(weights))
    low = high = peak
    held = float(weights[peak])
    while held < share * total and (low > 0 or high < len(weights) - 1):
        below = float(weights[low - 1]) if low > 0 else -1.0
        above = float(weights[high + 1]) if high < len(weights) - 1 else -1.0
        if above >= below:
            high += 1
            held += above
        else:
            low -= 1
            held += below
    inner = weights[1:-1]
    mean = float(weights.mean())
    peaks = np.flatnonzero((inner > weights[:-2]) & (inner >= weights[2:]) & (inner > 1.3 * mean)) + 1
    dips = np.flatnonzero((inner < weights[:-2]) & (inner <= weights[2:]) & (inner < 0.6 * mean)) + 1
    return Profile(
        kind,
        edges,
        weights,
        float(centres[peak]),
        float(edges[low]),
        float(edges[high + 1]),
        held / total,
        tuple(float(centres[i]) for i in peaks),
        tuple(float(centres[i]) for i in dips),
    )


def volume_profile(series: CandleSeries, bins: int = 40, share: float = 0.70) -> Profile:
    """Volume by price. Each bar's volume is spread evenly over its range, because bars do not say where in the
    range it traded."""
    volumes = _need_volume(series, "A volume profile")
    series.require(10, "A volume profile")
    lows, highs = series.lows, series.highs
    edges = np.linspace(lows.min(), highs.max(), bins + 1)
    if edges[-1] <= edges[0]:
        raise InsufficientDataError("The price did not move, so there is no profile to build.")
    left, right = edges[:-1][None, :], edges[1:][None, :]
    overlap = np.clip(np.minimum(highs[:, None], right) - np.maximum(lows[:, None], left), 0.0, None)
    span = overlap.sum(axis=1, keepdims=True)
    flat = span[:, 0] <= 0
    fraction = np.divide(overlap, span, out=np.zeros_like(overlap), where=span > 0)
    weights = (fraction * volumes[:, None]).sum(axis=0)
    for i in np.flatnonzero(flat):
        weights[min(bins - 1, int(np.searchsorted(edges, lows[i], side="right") - 1))] += volumes[i]
    return _profile("volume", edges, weights, share)


def market_profile(series: CandleSeries, bins: int = 40, share: float = 0.70) -> Profile:
    """Time by price: how many bars traded at each level. Works without volume."""
    series.require(10, "A market profile")
    lows, highs = series.lows, series.highs
    edges = np.linspace(lows.min(), highs.max(), bins + 1)
    if edges[-1] <= edges[0]:
        raise InsufficientDataError("The price did not move, so there is no profile to build.")
    touched = (highs[:, None] >= edges[:-1][None, :]) & (lows[:, None] <= edges[1:][None, :])
    return _profile("time", edges, touched.sum(axis=0).astype(np.float64), share)


def initial_balance(series: CandleSeries, calendar: TradingCalendar, minutes: int = 60) -> dict[str, Any]:
    """High and low of the first part of the latest session, and how far the price has moved beyond them."""
    if not series.timeframe.is_intraday or series.timeframe.seconds > minutes * 60:
        raise InsufficientDataError(f"The initial balance needs bars of {minutes} minutes or less.")
    ids = session_ids(series, calendar)
    today = series.slice(int(np.argmax(ids == ids[-1])), len(series))
    count = max(1, minutes * 60 // series.timeframe.seconds)
    opening = today.head(count)
    high, low = float(opening.highs.max()), float(opening.lows.min())
    return {
        "high": high,
        "low": low,
        "complete": len(today) >= count,
        "extended_above": bool(today.highs.max() > high),
        "extended_below": bool(today.lows.min() < low),
    }


# Volume behaviour -----------------------------------------------------------------------------------------


def relative_volume(series: CandleSeries, period: int = 20) -> FloatArray:
    """Each bar's volume divided by the average of the ``period`` bars before it."""
    volumes = _need_volume(series, "Relative volume")
    average = np.concatenate([[np.nan], rolling_mean(volumes, period)[:-1]])
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(average > 0, volumes / average, np.nan)


def volume_zscore(series: CandleSeries, period: int = 20) -> FloatArray:
    volumes = np.log1p(_need_volume(series, "A volume score"))
    mean = np.concatenate([[np.nan], rolling_mean(volumes, period)[:-1]])
    spread = np.concatenate([[np.nan], rolling_std(volumes, period)[:-1]])
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(spread > 0, (volumes - mean) / spread, np.nan)


# Delta and order flow -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DeltaSeries:
    """Buying minus selling volume per bar and its running total."""

    delta: FloatArray
    cumulative: FloatArray
    measured: bool
    method: str


def cumulative_delta(series: CandleSeries) -> DeltaSeries:
    """Cumulative volume delta, measured when the exchange reports aggressor volume and estimated otherwise."""
    volumes = _need_volume(series, "Cumulative volume delta")
    if series.taker_buy_volume is not None:
        bought = np.asarray(series.taker_buy_volume, dtype=np.float64)
        delta = 2.0 * bought - volumes
        return DeltaSeries(delta, np.cumsum(delta), True, "aggressor volume reported by the exchange")
    span = series.highs - series.lows
    with np.errstate(divide="ignore", invalid="ignore"):
        lean = np.where(span > 0, (2.0 * series.closes - series.highs - series.lows) / span, 0.0)
    delta = lean * volumes
    return DeltaSeries(delta, np.cumsum(delta), False, "proxy from where each bar closed inside its range")


def trade_delta(trades: Sequence[TradePrint]) -> dict[str, Any]:
    """Buying and selling volume from individual trades."""
    if not trades:
        raise InsufficientDataError("No trades are available.")
    bought = sum(t.quantity for t in trades if t.buyer_initiated)
    sold = sum(t.quantity for t in trades if not t.buyer_initiated)
    total = bought + sold
    return {
        "trades": len(trades),
        "bought": bought,
        "sold": sold,
        "delta": bought - sold,
        "imbalance": (bought - sold) / total if total > 0 else 0.0,
        "vwap": sum(t.price * t.quantity for t in trades) / total if total > 0 else None,
        "largest": max(t.quantity for t in trades),
        "first": min(t.timestamp for t in trades).isoformat(),
        "last": max(t.timestamp for t in trades).isoformat(),
        "measured": True,
    }


def order_flow_imbalance(books: Sequence[OrderBookSnapshot]) -> FloatArray:
    """Order-flow imbalance at the best quotes between successive snapshots (Cont, Kukanov, Stoikov 2014).

    Needs real order-book snapshots in time order. Positive means net demand at the touch.
    """
    if len(books) < 2:
        raise InsufficientDataError("Order-flow imbalance needs at least two order-book snapshots.")
    out = np.zeros(len(books) - 1)
    for i in range(1, len(books)):
        (bid0, bid_size0), (ask0, ask_size0) = books[i - 1].bids[0], books[i - 1].asks[0]
        (bid1, bid_size1), (ask1, ask_size1) = books[i].bids[0], books[i].asks[0]
        demand = (bid_size1 if bid1 >= bid0 else 0.0) - (bid_size0 if bid1 <= bid0 else 0.0)
        supply = (ask_size1 if ask1 <= ask0 else 0.0) - (ask_size0 if ask1 >= ask0 else 0.0)
        out[i - 1] = demand - supply
    return out


@dataclass(frozen=True)
class Divergence:
    kind: str
    detail: str
    strength: float
    extra: dict[str, float] = field(default_factory=dict)


def price_flow_divergence(closes: FloatArray, flow: FloatArray, lookback: int = 30) -> Divergence | None:
    """Price making a new extreme while buying or selling pressure does not."""
    if len(closes) < lookback + 1:
        return None
    price, line = closes[-lookback:], flow[-lookback:]
    half = lookback // 2
    if price[-1] >= price.max() and line[-1] < line[:half].max():
        gap = float(line[:half].max() - line[-1]) / (float(np.ptp(line)) or 1.0)
        return Divergence("bearish", "Price is at a new high, but net buying is lower than before.", gap)
    if price[-1] <= price.min() and line[-1] > line[:half].min():
        gap = float(line[-1] - line[:half].min()) / (float(np.ptp(line)) or 1.0)
        return Divergence("bullish", "Price is at a new low, but net selling is lower than before.", gap)
    return None
