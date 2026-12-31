"""Technical indicators.

All functions take and return arrays aligned with the bars. The value at position ``i`` uses bars up to and
including ``i`` only, which a property test checks for every function here. Positions without enough history are
NaN. Smoothing follows the common convention of seeding with a simple average.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from core.contracts.market import CandleSeries, FloatArray
from services.quantitative.arrays import (
    check_period,
    lag,
    rolling_max,
    rolling_mean,
    rolling_min,
    rolling_std,
    rolling_sum,
    smooth,
    windows,
)

# Averages -------------------------------------------------------------------------------------------------


def sma(x: FloatArray, period: int = 20) -> FloatArray:
    return rolling_mean(x, period)


def ema(x: FloatArray, period: int = 20) -> FloatArray:
    return smooth(x, period, 2.0 / (period + 1.0))


def wilder(x: FloatArray, period: int = 14) -> FloatArray:
    return smooth(x, period, 1.0 / period)


def wma(x: FloatArray, period: int = 20) -> FloatArray:
    check_period(period)
    out = np.full(len(x), np.nan)
    if len(x) >= period:
        weights = np.arange(1, period + 1, dtype=np.float64)
        out[period - 1 :] = windows(x, period) @ weights / weights.sum()
    return out


def hma(x: FloatArray, period: int = 20) -> FloatArray:
    """Hull moving average."""
    check_period(period, 4)
    raw = 2.0 * wma(x, period // 2) - wma(x, period)
    n = int(np.sqrt(period))
    out = np.full(len(x), np.nan)
    start = period - 1
    if len(x) > start:
        out[start:] = wma(raw[start:], n)
    return out


# Momentum -------------------------------------------------------------------------------------------------


def rsi(closes: FloatArray, period: int = 14) -> FloatArray:
    """Wilder's relative strength index. A flat price gives 50."""
    out = np.full(len(closes), np.nan)
    if len(closes) <= period:
        return out
    change = np.diff(closes)
    gain = wilder(np.maximum(change, 0.0), period)
    loss = wilder(np.maximum(-change, 0.0), period)
    total = gain + loss
    with np.errstate(divide="ignore", invalid="ignore"):
        value = np.where(total > 0, 100.0 * gain / total, 50.0)
    out[1:] = np.where(np.isfinite(total), value, np.nan)
    return out


@dataclass(frozen=True)
class Macd:
    line: FloatArray
    signal: FloatArray
    histogram: FloatArray


def macd(closes: FloatArray, fast: int = 12, slow: int = 26, signal: int = 9) -> Macd:
    line = ema(closes, fast) - ema(closes, slow)
    trigger = ema(line, signal)
    return Macd(line, trigger, line - trigger)


@dataclass(frozen=True)
class Stochastic:
    k: FloatArray
    d: FloatArray


def stochastic(
    highs: FloatArray, lows: FloatArray, closes: FloatArray, period: int = 14, smooth_k: int = 3, smooth_d: int = 3
) -> Stochastic:
    top, bottom = rolling_max(highs, period), rolling_min(lows, period)
    span = top - bottom
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = np.where(span > 0, 100.0 * (closes - bottom) / span, 50.0)
    raw = np.where(np.isfinite(span), raw, np.nan)
    k = rolling_mean(raw, smooth_k)
    return Stochastic(k, rolling_mean(k, smooth_d))


def williams_r(highs: FloatArray, lows: FloatArray, closes: FloatArray, period: int = 14) -> FloatArray:
    top, bottom = rolling_max(highs, period), rolling_min(lows, period)
    span = top - bottom
    with np.errstate(divide="ignore", invalid="ignore"):
        value = np.where(span > 0, -100.0 * (top - closes) / span, -50.0)
    return np.where(np.isfinite(span), value, np.nan)


def cci(highs: FloatArray, lows: FloatArray, closes: FloatArray, period: int = 20) -> FloatArray:
    """Commodity channel index."""
    typical = (highs + lows + closes) / 3.0
    out = np.full(len(closes), np.nan)
    if len(closes) < period:
        return out
    w = windows(typical, period)
    mean = w.mean(axis=1)
    deviation = np.abs(w - mean[:, None]).mean(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        out[period - 1 :] = np.where(deviation > 0, (typical[period - 1 :] - mean) / (0.015 * deviation), 0.0)
    return out


def roc(closes: FloatArray, period: int = 10) -> FloatArray:
    """Rate of change in percent."""
    return 100.0 * (closes / lag(closes, period) - 1.0)


# Volatility and range -------------------------------------------------------------------------------------


def true_range(highs: FloatArray, lows: FloatArray, closes: FloatArray) -> FloatArray:
    """The first bar has no previous close, so its range is high minus low."""
    if len(closes) == 0:
        return np.zeros(0)
    previous = np.concatenate([[closes[0]], closes[:-1]])
    out = np.maximum(highs - lows, np.maximum(np.abs(highs - previous), np.abs(lows - previous)))
    out[0] = highs[0] - lows[0]
    return np.asarray(out, dtype=np.float64)


def atr(highs: FloatArray, lows: FloatArray, closes: FloatArray, period: int = 14) -> FloatArray:
    return wilder(true_range(highs, lows, closes), period)


@dataclass(frozen=True)
class Bands:
    lower: FloatArray
    middle: FloatArray
    upper: FloatArray

    @property
    def width(self) -> FloatArray:
        return np.asarray((self.upper - self.lower) / self.middle, dtype=np.float64)

    def position(self, closes: FloatArray) -> FloatArray:
        """0 at the lower band, 1 at the upper band."""
        span = self.upper - self.lower
        with np.errstate(divide="ignore", invalid="ignore"):
            value = np.where(span > 0, (closes - self.lower) / span, 0.5)
        return np.where(np.isfinite(span), value, np.nan)


def bollinger(closes: FloatArray, period: int = 20, deviations: float = 2.0) -> Bands:
    middle = rolling_mean(closes, period)
    spread = deviations * rolling_std(closes, period, ddof=0)
    return Bands(middle - spread, middle, middle + spread)


def keltner(highs: FloatArray, lows: FloatArray, closes: FloatArray, period: int = 20, multiple: float = 1.5) -> Bands:
    middle = ema(closes, period)
    spread = multiple * atr(highs, lows, closes, period)
    return Bands(middle - spread, middle, middle + spread)


def donchian(highs: FloatArray, lows: FloatArray, period: int = 20) -> Bands:
    upper, lower = rolling_max(highs, period), rolling_min(lows, period)
    return Bands(lower, (upper + lower) / 2.0, upper)


# Trend strength -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Directional:
    adx: FloatArray
    plus: FloatArray
    minus: FloatArray


def adx(highs: FloatArray, lows: FloatArray, closes: FloatArray, period: int = 14) -> Directional:
    """Wilder's directional movement. The first ADX value needs about twice ``period`` bars."""
    n = len(closes)
    empty = np.full(n, np.nan)
    if n < 2 * period + 1:
        return Directional(empty, empty.copy(), empty.copy())
    up, down = np.diff(highs), -np.diff(lows)
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = wilder(true_range(highs, lows, closes)[1:], period)
    with np.errstate(divide="ignore", invalid="ignore"):
        plus = np.where(tr > 0, 100.0 * wilder(plus_dm, period) / tr, 0.0)
        minus = np.where(tr > 0, 100.0 * wilder(minus_dm, period) / tr, 0.0)
        total = plus + minus
        dx = np.where(total > 0, 100.0 * np.abs(plus - minus) / total, 0.0)
    ready = np.isfinite(tr)
    plus, minus, dx = (np.where(ready, a, np.nan) for a in (plus, minus, dx))
    pad = [np.nan]
    return Directional(
        np.concatenate([pad, wilder(dx, period)]), np.concatenate([pad, plus]), np.concatenate([pad, minus])
    )


@dataclass(frozen=True)
class SuperTrend:
    line: FloatArray
    direction: npt.NDArray[np.int64]


def supertrend(
    highs: FloatArray, lows: FloatArray, closes: FloatArray, period: int = 10, multiple: float = 3.0
) -> SuperTrend:
    """Trailing line on the side of the trend. ``direction`` is 1 for up, -1 for down, 0 before it starts."""
    n = len(closes)
    line, direction = np.full(n, np.nan), np.zeros(n, dtype=np.int64)
    reach = multiple * atr(highs, lows, closes, period)
    middle = (highs + lows) / 2.0
    upper, lower = middle + reach, middle - reach
    start = period - 1
    if n <= start:
        return SuperTrend(line, direction)
    top, bottom = float(upper[start]), float(lower[start])
    trend = 1 if closes[start] >= middle[start] else -1
    direction[start], line[start] = trend, bottom if trend == 1 else top
    for i in range(start + 1, n):
        top = float(upper[i]) if upper[i] < top or closes[i - 1] > top else top
        bottom = float(lower[i]) if lower[i] > bottom or closes[i - 1] < bottom else bottom
        if trend == 1 and closes[i] < bottom:
            trend = -1
        elif trend == -1 and closes[i] > top:
            trend = 1
        direction[i], line[i] = trend, bottom if trend == 1 else top
    return SuperTrend(line, direction)


def slope(x: FloatArray, period: int = 20) -> FloatArray:
    """Slope of a straight line fitted to the last ``period`` values, per bar."""
    check_period(period, 2)
    out = np.full(len(x), np.nan)
    if len(x) >= period:
        t = np.arange(period, dtype=np.float64)
        t -= t.mean()
        out[period - 1 :] = windows(x, period) @ t / float(t @ t)
    return out


def efficiency_ratio(closes: FloatArray, period: int = 20) -> FloatArray:
    """Net move divided by the path travelled: 1 is a straight line, near 0 is noise."""
    out = np.full(len(closes), np.nan)
    if len(closes) <= period:
        return out
    net = np.abs(closes[period:] - closes[:-period])
    path = rolling_sum(np.abs(np.diff(closes)), period)[period - 1 :]
    with np.errstate(divide="ignore", invalid="ignore"):
        out[period:] = np.where(path > 0, net / path, 0.0)
    return out


def zscore(x: FloatArray, period: int = 20) -> FloatArray:
    mean, spread = rolling_mean(x, period), rolling_std(x, period)
    with np.errstate(divide="ignore", invalid="ignore"):
        value = np.where(spread > 0, (x - mean) / spread, 0.0)
    return np.where(np.isfinite(spread), value, np.nan)


@dataclass(frozen=True)
class Ichimoku:
    conversion: FloatArray
    base: FloatArray
    #: Cloud edges as drawn on the current bar, which were known 26 bars earlier.
    span_a: FloatArray
    span_b: FloatArray


def ichimoku(highs: FloatArray, lows: FloatArray) -> Ichimoku:
    def middle(period: int) -> FloatArray:
        return np.asarray((rolling_max(highs, period) + rolling_min(lows, period)) / 2.0, dtype=np.float64)

    conversion, base = middle(9), middle(26)
    return Ichimoku(conversion, base, lag((conversion + base) / 2.0, 26), lag(middle(52), 26))


# Volume ---------------------------------------------------------------------------------------------------


def obv(closes: FloatArray, volumes: FloatArray) -> FloatArray:
    """On-balance volume, starting at zero."""
    if len(closes) == 0:
        return np.zeros(0)
    return np.concatenate([[0.0], np.cumsum(np.sign(np.diff(closes)) * volumes[1:])])


def mfi(highs: FloatArray, lows: FloatArray, closes: FloatArray, volumes: FloatArray, period: int = 14) -> FloatArray:
    """Money flow index."""
    out = np.full(len(closes), np.nan)
    if len(closes) <= period:
        return out
    typical = (highs + lows + closes) / 3.0
    flow = typical[1:] * volumes[1:]
    change = np.diff(typical)
    positive = rolling_sum(np.where(change > 0, flow, 0.0), period)
    negative = rolling_sum(np.where(change < 0, flow, 0.0), period)
    total = positive + negative
    with np.errstate(divide="ignore", invalid="ignore"):
        value = np.where(total > 0, 100.0 * positive / total, 50.0)
    out[1:] = np.where(np.isfinite(total), value, np.nan)
    return out


# Alternative bars -----------------------------------------------------------------------------------------


def heikin_ashi(series: CandleSeries) -> tuple[FloatArray, FloatArray, FloatArray, FloatArray]:
    """Averaged open, high, low, and close. These are not prices anyone could trade at."""
    o, h, low, c = series.opens, series.highs, series.lows, series.closes
    close = (o + h + low + c) / 4.0
    opens = np.empty(len(c))
    if len(c):
        opens[0] = (o[0] + c[0]) / 2.0
        for i in range(1, len(c)):
            opens[i] = (opens[i - 1] + close[i - 1]) / 2.0
    return opens, np.maximum(h, np.maximum(opens, close)), np.minimum(low, np.minimum(opens, close)), close
