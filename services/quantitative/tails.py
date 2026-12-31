"""Loss measures: value at risk, expected shortfall, extreme values, and drawdowns.

Losses are positive numbers throughout. A 95% value at risk of 0.02 means a loss of 2% or more is expected on about
one bar in twenty.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats

from core.contracts.market import FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError


def _check(returns: FloatArray, confidence: float, minimum: int = 30) -> None:
    if not 0.5 < confidence < 1.0:
        raise InvalidRequestError("The confidence level must be between 0.5 and 1.")
    if len(returns) < minimum:
        raise InsufficientDataError(f"This loss measure needs at least {minimum} returns; {len(returns)} available.")


def historical_var(returns: FloatArray, confidence: float = 0.95) -> float:
    _check(returns, confidence)
    return max(0.0, -float(np.quantile(returns, 1.0 - confidence)))


def expected_shortfall(returns: FloatArray, confidence: float = 0.95) -> float:
    """Average loss on the bars that are at least as bad as the value at risk."""
    _check(returns, confidence)
    ordered = np.sort(returns)
    count = max(1, int(math.floor(len(ordered) * (1.0 - confidence) + 1e-9)))
    return max(0.0, -float(ordered[:count].mean()))


def normal_var(returns: FloatArray, confidence: float = 0.95, *, volatility: float | None = None) -> float:
    """Assumes normal returns, which understates rare losses. ``volatility`` allows a forecast to be used."""
    _check(returns, confidence)
    spread = volatility if volatility is not None else float(np.std(returns, ddof=1))
    return max(0.0, float(stats.norm.ppf(confidence)) * spread - float(np.mean(returns)))


def normal_shortfall(returns: FloatArray, confidence: float = 0.95, *, volatility: float | None = None) -> float:
    _check(returns, confidence)
    spread = volatility if volatility is not None else float(np.std(returns, ddof=1))
    z = float(stats.norm.ppf(confidence))
    return max(0.0, spread * float(stats.norm.pdf(z)) / (1.0 - confidence) - float(np.mean(returns)))


def cornish_fisher_var(returns: FloatArray, confidence: float = 0.95) -> float:
    """Normal value at risk adjusted for skew and fat tails."""
    _check(returns, confidence)
    z = float(stats.norm.ppf(1.0 - confidence))
    s, k = float(stats.skew(returns)), float(stats.kurtosis(returns))
    adjusted = z + (z**2 - 1) * s / 6 + (z**3 - 3 * z) * k / 24 - (2 * z**3 - 5 * z) * s**2 / 36
    return max(0.0, -(float(np.mean(returns)) + adjusted * float(np.std(returns, ddof=1))))


@dataclass(frozen=True)
class VarBacktest:
    """Whether losses beyond a value-at-risk forecast happened as often as promised."""

    exceptions: int
    observations: int
    expected: float
    kupiec_p_value: float
    independence_p_value: float

    @property
    def acceptable(self) -> bool:
        return self.kupiec_p_value > 0.05 and self.independence_p_value > 0.05

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "acceptable": self.acceptable}


def backtest_var(returns: FloatArray, forecasts: FloatArray, confidence: float = 0.95) -> VarBacktest:
    """Kupiec's test for the number of exceptions and Christoffersen's for whether they cluster."""
    _check(returns, confidence, 50)
    hits = (returns < -forecasts).astype(int)
    n, x, p = len(hits), int(hits.sum()), 1.0 - confidence

    def term(count: float, chance: float) -> float:
        return count * math.log(chance) if count > 0 else 0.0

    rate = x / n
    ratio = -2.0 * (term(n - x, 1 - p) + term(x, p) - term(n - x, 1 - rate) - term(x, rate))
    pairs = list(zip(hits[:-1], hits[1:], strict=True))
    n00, n01, n10, n11 = (pairs.count(pair) for pair in ((0, 0), (0, 1), (1, 0), (1, 1)))
    after_calm = n01 / (n00 + n01) if n00 + n01 else 0.0
    after_hit = n11 / (n10 + n11) if n10 + n11 else 0.0
    overall = (n01 + n11) / max(1, len(pairs))
    cluster = -2.0 * (
        term(n00 + n10, 1 - overall)
        + term(n01 + n11, overall)
        - term(n00, 1 - after_calm)
        - term(n01, after_calm)
        - term(n10, 1 - after_hit)
        - term(n11, after_hit)
    )
    return VarBacktest(
        x, n, n * p, float(stats.chi2.sf(max(0.0, ratio), 1)), float(stats.chi2.sf(max(0.0, cluster), 1))
    )


# Extreme values -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ExtremeValueFit:
    """Generalised Pareto fit to losses beyond a threshold."""

    threshold: float
    shape: float
    scale: float
    exceedances: int
    observations: int

    def var(self, confidence: float) -> float:
        share = self.exceedances / self.observations
        beyond = (1.0 - confidence) / share
        if beyond >= 1.0:
            raise InvalidRequestError("This confidence level is inside the threshold. Use a higher one.")
        if abs(self.shape) < 1e-6:
            return self.threshold - self.scale * math.log(beyond)
        return self.threshold + self.scale / self.shape * (math.pow(beyond, -self.shape) - 1.0)

    def shortfall(self, confidence: float) -> float | None:
        """``None`` when the tail is so heavy that the average loss has no finite value."""
        if self.shape >= 1.0:
            return None
        return (self.var(confidence) + self.scale - self.shape * self.threshold) / (1.0 - self.shape)

    def as_dict(self) -> dict[str, Any]:
        return {
            "threshold": self.threshold,
            "shape": self.shape,
            "scale": self.scale,
            "exceedances": self.exceedances,
            "observations": self.observations,
            "heavy_tailed": self.shape > 0.05,
            "var_99": self.var(0.99),
            "var_99_9": self.var(0.999),
            "shortfall_99": self.shortfall(0.99),
        }


def fit_extremes(returns: FloatArray, quantile: float = 0.92) -> ExtremeValueFit:
    """Peaks over threshold. Needs enough history for the tail itself to have at least 20 losses."""
    _check(returns, quantile, 250)
    losses = -returns
    threshold = float(np.quantile(losses, quantile))
    excess = losses[losses > threshold] - threshold
    if len(excess) < 20 or threshold <= 0:
        raise InsufficientDataError("There are too few large losses to model the tail.")
    shape, _, scale = stats.genpareto.fit(excess, floc=0.0)
    return ExtremeValueFit(threshold, float(shape), float(scale), len(excess), len(returns))


# Drawdowns ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Drawdown:
    depth: float
    peak: int
    trough: int
    recovery: int | None
    current: float
    longest: int
    average: float

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def drawdown(equity: FloatArray) -> Drawdown:
    """The deepest fall from a peak, how long the account was under water, and where it stands now."""
    if len(equity) < 2:
        raise InsufficientDataError("A drawdown needs at least two values.")
    if np.any(equity <= 0):
        raise InvalidRequestError("Equity must stay positive for a percentage drawdown.")
    tops = np.maximum.accumulate(equity)
    falls = 1.0 - equity / tops
    trough = int(np.argmax(falls))
    peak = int(np.argmax(equity[: trough + 1]))
    later = np.flatnonzero(equity[trough:] >= equity[peak])
    under = falls > 0
    longest = run = 0
    for wet in under:
        run = run + 1 if wet else 0
        longest = max(longest, run)
    return Drawdown(
        float(falls[trough]),
        peak,
        trough,
        int(later[0]) + trough if len(later) and falls[trough] > 0 else None,
        float(falls[-1]),
        longest,
        float(falls[under].mean()) if np.any(under) else 0.0,
    )
