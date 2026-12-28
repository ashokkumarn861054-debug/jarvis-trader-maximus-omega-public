"""Market facts the risk authority needs, computed from daily history."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from core.contracts.market import CandleSeries


@dataclass(frozen=True)
class ReferenceStats:
    previous_close: float | None = None
    daily_volatility: float | None = None
    annual_volatility: float | None = None
    volatility_ratio: float | None = None
    average_daily_quantity: float | None = None


#: For normally distributed returns the mean absolute move is this many times the median absolute move.
_MEAN_TO_MEDIAN = 1.183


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
    )
