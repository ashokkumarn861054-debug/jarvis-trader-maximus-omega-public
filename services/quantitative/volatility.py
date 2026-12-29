"""Volatility estimates and forecasts."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import optimize, stats

from core.contracts.market import CandleSeries, FloatArray
from core.exceptions import InsufficientDataError
from services.markets.calendars import TradingCalendar
from services.quantitative.arrays import log_returns


def annualisation(series: CandleSeries, calendar: TradingCalendar) -> float:
    """Factor that turns a per-bar volatility into an annual one for this timeframe and venue."""
    return math.sqrt(calendar.periods_per_year(series.timeframe))


# Range-based estimators -----------------------------------------------------------------------------------


def close_to_close(series: CandleSeries) -> float:
    """Standard deviation of log returns per bar."""
    series.require(3, "Volatility")
    return float(np.std(log_returns(series.closes), ddof=1))


def parkinson(series: CandleSeries) -> float:
    """From high and low. More precise than closes, but assumes no gaps and no drift."""
    series.require(2, "Parkinson volatility")
    span = np.log(series.highs / series.lows)
    return float(np.sqrt(np.mean(span**2) / (4.0 * math.log(2.0))))


def garman_klass(series: CandleSeries) -> float:
    series.require(2, "Garman-Klass volatility")
    span = np.log(series.highs / series.lows)
    move = np.log(series.closes / series.opens)
    return float(np.sqrt(max(0.0, np.mean(0.5 * span**2 - (2.0 * math.log(2.0) - 1.0) * move**2))))


def yang_zhang(series: CandleSeries) -> float:
    """Handles overnight gaps and drift, which suits shares."""
    series.require(4, "Yang-Zhang volatility")
    o, h, low, c = series.opens[1:], series.highs[1:], series.lows[1:], series.closes[1:]
    overnight = np.log(o / series.closes[:-1])
    session = np.log(c / o)
    rogers = np.log(h / c) * np.log(h / o) + np.log(low / c) * np.log(low / o)
    n = len(o)
    k = 0.34 / (1.34 + (n + 1) / (n - 1))
    variance = np.var(overnight, ddof=1) + k * np.var(session, ddof=1) + (1.0 - k) * np.mean(rogers)
    return float(np.sqrt(max(0.0, variance)))


def ewma_variance(returns: FloatArray, decay: float = 0.94) -> FloatArray:
    """Variance known *before* each return, so it can be compared with that return fairly."""
    out = np.empty(len(returns))
    if len(returns) == 0:
        return out
    seed = float(np.mean(returns[: min(20, len(returns))] ** 2))
    current = seed
    for i, value in enumerate(returns):
        out[i] = current
        current = decay * current + (1.0 - decay) * float(value) ** 2
    return out


def ewma_next_variance(returns: FloatArray, decay: float = 0.94) -> float:
    """Variance expected for the bar after the last return, so that the newest move counts."""
    if len(returns) == 0:
        raise InsufficientDataError("There are no returns to measure.")
    known = float(ewma_variance(returns, decay)[-1])
    return decay * known + (1.0 - decay) * float(returns[-1]) ** 2


def volatility_percentile(series: CandleSeries, window: int = 20, history: int = 250) -> float:
    """Where the latest rolling volatility stands among the last ``history`` readings, from 0 to 1."""
    series.require(window + 30, "Volatility percentile")
    returns = log_returns(series.closes)
    rolling = np.array([np.std(returns[i - window : i], ddof=1) for i in range(window, len(returns) + 1)])[-history:]
    return float(np.mean(rolling <= rolling[-1]))


# Clustering -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ClusteringTest:
    statistic: float
    p_value: float
    lags: int
    clustered: bool


def arch_test(returns: FloatArray, lags: int = 5) -> ClusteringTest:
    """Engle's test for volatility clustering: whether past squared moves help explain the next one."""
    if len(returns) < 5 * lags + 20:
        raise InsufficientDataError(f"The clustering test needs at least {5 * lags + 20} returns.")
    squared = (returns - returns.mean()) ** 2
    y = squared[lags:]
    x = np.column_stack([np.ones(len(y))] + [squared[lags - k : len(squared) - k] for k in range(1, lags + 1)])
    beta, *_ = np.linalg.lstsq(x, y, rcond=None)
    residual = y - x @ beta
    total = float(np.sum((y - y.mean()) ** 2))
    r_squared = 1.0 - float(residual @ residual) / total if total > 0 else 0.0
    statistic = len(y) * r_squared
    p = float(stats.chi2.sf(statistic, lags))
    return ClusteringTest(statistic, p, lags, p < 0.05)


# GARCH ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GarchFit:
    """GARCH(1,1) with a constant mean, fitted by maximum likelihood with normal errors."""

    mu: float
    omega: float
    alpha: float
    beta: float
    log_likelihood: float
    variance: FloatArray
    next_variance: float
    converged: bool
    observations: int

    @property
    def persistence(self) -> float:
        return self.alpha + self.beta

    @property
    def long_run_variance(self) -> float | None:
        return self.omega / (1.0 - self.persistence) if self.persistence < 1.0 else None

    @property
    def half_life(self) -> float | None:
        """Bars for a volatility shock to fade by half."""
        return math.log(0.5) / math.log(self.persistence) if 0.0 < self.persistence < 1.0 else None

    def variance_for(self, returns: FloatArray) -> FloatArray:
        """The variance this fit expects before each of ``returns``, using only the returns before it."""
        start = float(self.variance[0])
        return _garch_variance(returns - self.mu, self.omega, self.alpha, self.beta, start)

    def forecast(self, horizon: int) -> FloatArray:
        """Variance expected for each of the next ``horizon`` bars."""
        out = np.empty(horizon)
        value = self.next_variance
        for i in range(horizon):
            out[i] = value
            value = self.omega + self.persistence * value
        return out

    def as_dict(self, factor: float = 1.0) -> dict[str, Any]:
        long_run = self.long_run_variance
        return {
            "alpha": round(self.alpha, 5),
            "beta": round(self.beta, 5),
            "persistence": round(self.persistence, 5),
            "half_life_bars": round(self.half_life, 2) if self.half_life is not None else None,
            "next_bar_volatility": math.sqrt(self.next_variance),
            "next_bar_volatility_annual": math.sqrt(self.next_variance) * factor,
            "long_run_volatility_annual": math.sqrt(long_run) * factor if long_run is not None else None,
            "converged": self.converged,
            "observations": self.observations,
        }


def _garch_variance(residuals: FloatArray, omega: float, alpha: float, beta: float, start: float) -> FloatArray:
    from scipy.signal import lfilter

    squared = residuals**2
    drive = omega + alpha * np.concatenate([[start], squared[:-1]])
    out, _ = lfilter([1.0], [1.0, -beta], drive, zi=[beta * start])
    return np.asarray(out, dtype=np.float64)


def fit_garch(returns: FloatArray) -> GarchFit:
    """Fit GARCH(1,1). Returns are rescaled internally so that the optimiser works with sensible numbers."""
    if len(returns) < 100:
        raise InsufficientDataError("GARCH needs at least 100 returns to be worth fitting.")
    scale = float(np.std(returns))
    if scale <= 0:
        raise InsufficientDataError("The price did not move, so its volatility cannot be modelled.")
    x = returns / scale
    # Seed the recursion with a weighted average of early squared moves, as the arch package does.
    weights = 0.94 ** np.arange(min(75, len(x)))
    start = float(np.sum(weights * (x[: len(weights)] - x.mean()) ** 2) / weights.sum())

    def loss(params: FloatArray) -> float:
        mu, omega, alpha, beta = params
        residuals = x - mu
        variance = _garch_variance(residuals, omega, alpha, beta, start)
        if np.any(variance <= 1e-10) or not np.all(np.isfinite(variance)):
            return 1e10
        return 0.5 * float(np.sum(math.log(2 * math.pi) + np.log(variance) + residuals**2 / variance))

    best = None
    for alpha0, beta0 in ((0.05, 0.90), (0.10, 0.80), (0.20, 0.50)):
        guess = np.array([x.mean(), max(1e-4, 1.0 - alpha0 - beta0), alpha0, beta0])
        result = optimize.minimize(
            loss,
            guess,
            method="SLSQP",
            bounds=[(-1.0, 1.0), (1e-8, 5.0), (0.0, 1.0), (0.0, 1.0)],
            constraints=[{"type": "ineq", "fun": lambda p: 0.99999 - p[2] - p[3]}],
            options={"maxiter": 300, "ftol": 1e-9},
        )
        if best is None or result.fun < best.fun:
            best = result
    if best is None:
        raise InsufficientDataError("The volatility model could not be fitted.")
    mu, omega, alpha, beta = (float(v) for v in best.x)
    residuals = x - mu
    variance = _garch_variance(residuals, omega, alpha, beta, start)
    following = omega + alpha * float(residuals[-1]) ** 2 + beta * float(variance[-1])
    return GarchFit(
        mu=mu * scale,
        omega=omega * scale**2,
        alpha=alpha,
        beta=beta,
        log_likelihood=-float(best.fun) - len(x) * math.log(scale),
        variance=variance * scale**2,
        next_variance=following * scale**2,
        converged=bool(best.success),
        observations=len(x),
    )
