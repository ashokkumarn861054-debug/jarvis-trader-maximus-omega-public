"""Market facts the risk authority needs, computed from daily history."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from core.contracts.market import CandleSeries, FloatArray


@dataclass(frozen=True)
class ReferenceStats:
    previous_close: float | None = None
    daily_volatility: float | None = None
    annual_volatility: float | None = None
    volatility_ratio: float | None = None
    average_daily_quantity: float | None = None
    #: A very bad day, as a fraction of the price.
    one_day_shock: float | None = None


#: For normally distributed returns the mean absolute move is this many times the median absolute move.
_MEAN_TO_MEDIAN = 1.183


def one_day_shock(closes: FloatArray) -> float | None:
    """How far a price could jump past every stop: four usual days, or the worst day on record if that was larger."""
    if len(closes) < 11 or not np.all(closes > 0):
        return None
    moves = np.diff(closes) / closes[:-1]
    usual = 4.0 * float(np.std(moves[-60:], ddof=1))
    found = max(usual, float(np.max(np.abs(moves))))
    return min(1.0, found) if math.isfinite(found) else None


def return_correlation(first: CandleSeries, second: CandleSeries, days: int = 126, minimum: int = 40) -> float | None:
    """How closely two daily series moved together over about six months, on the days that both have."""
    other = {c.timestamp.date(): c.close for c in second.candles}
    pairs = [(c.close, other[c.timestamp.date()]) for c in first.candles if c.timestamp.date() in other][-days - 1 :]
    if len(pairs) < minimum + 1:
        return None
    moves = np.diff(np.log(np.array(pairs, dtype=float)), axis=0)
    if np.any(np.std(moves, axis=0) < 1e-9):
        return None
    found = float(np.corrcoef(moves, rowvar=False)[0, 1])
    return found if math.isfinite(found) else None


def reference_stats(daily: CandleSeries, periods_per_year: float) -> ReferenceStats:
    """Previous close, recent volatility, how unusual the last week was, and average volume."""
    closes = daily.closes
    if len(closes) == 0:
        return ReferenceStats()
    previous = float(closes[-1])
    volumes = daily.volumes[-20:]
    average = float(np.mean(volumes)) if len(volumes) and np.any(volumes > 0) else None
    if len(closes) < 11:
        return ReferenceStats(previous_close=previous, average_daily_quantity=average)
    returns = np.diff(np.log(closes))
    daily_vol = float(np.std(returns[-20:], ddof=1))
    ratio: float | None = None
    if len(returns) >= 40:
        usual = float(np.median(np.abs(returns[-250:]))) * _MEAN_TO_MEDIAN
        last = float(np.mean(np.abs(returns[-5:])))
        ratio = last / usual if usual > 0 else None
    return ReferenceStats(
        previous_close=previous,
        daily_volatility=daily_vol if math.isfinite(daily_vol) else None,
        annual_volatility=daily_vol * math.sqrt(periods_per_year) if math.isfinite(daily_vol) else None,
        volatility_ratio=ratio,
        average_daily_quantity=average,
        one_day_shock=one_day_shock(closes),
    )
