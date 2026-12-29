"""Statistical tests and models used by the research agents.

Results always include the sample size and, for tests, the p-value. Running many tests and reporting the best one
is the usual way to fool oneself, so :func:`adjust_p_values` is applied wherever more than one is run.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
from scipy import stats

from core.contracts.market import FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError


def _need(count: int, minimum: int, what: str) -> None:
    if count < minimum:
        raise InsufficientDataError(f"{what} needs at least {minimum} observations; {count} available.")


# Description ----------------------------------------------------------------------------------------------


def describe(returns: FloatArray) -> dict[str, Any]:
    _need(len(returns), 8, "A return summary")
    jb, p = stats.jarque_bera(returns)
    return {
        "observations": len(returns),
        "mean": float(np.mean(returns)),
        "median": float(np.median(returns)),
        "std": float(np.std(returns, ddof=1)),
        "skew": float(stats.skew(returns)),
        "excess_kurtosis": float(stats.kurtosis(returns)),
        "minimum": float(np.min(returns)),
        "maximum": float(np.max(returns)),
        "share_positive": float(np.mean(returns > 0)),
        "jarque_bera": float(jb),
        "normality_p_value": float(p),
        "looks_normal": bool(p > 0.05),
    }


def autocorrelation(x: FloatArray, lags: int = 10) -> FloatArray:
    _need(len(x), lags + 10, "Autocorrelation")
    centred = x - x.mean()
    denominator = float(centred @ centred)
    if denominator <= 0:
        return np.zeros(lags)
    return np.array([float(centred[k:] @ centred[:-k]) / denominator for k in range(1, lags + 1)])


def ljung_box(x: FloatArray, lags: int = 10, *, clustered: bool = False) -> tuple[float, float]:
    """Whether a series has any autocorrelation up to ``lags``. Returns the statistic and p-value.

    Market returns have calm and wild times. On such series the classic test finds a link that is not there about one
    time in three instead of one in twenty. ``clustered`` allows for it: each lag is judged against the noise that the
    changing size of the moves really gives it (Diebold 1986).
    """
    rho = autocorrelation(x, lags)
    n = len(x)
    noise = np.ones(lags)
    if clustered:
        squares = (x - x.mean()) ** 2
        level = float(squares.mean())
        if level > 0:
            off = squares - level
            shared = np.array([float(off[k:] @ off[:-k]) / n for k in range(1, lags + 1)])
            noise = 1.0 + np.maximum(shared, 0.0) / level**2
    statistic = n * (n + 2) * float(np.sum(rho**2 / noise / (n - np.arange(1, lags + 1))))
    return statistic, float(stats.chi2.sf(statistic, lags))


# Hypothesis tests -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MeanTest:
    statistic: float
    p_value: float
    observations: int
    estimate: float
    low: float
    high: float

    def as_dict(self) -> dict[str, float]:
        return {
            "statistic": self.statistic,
            "p_value": self.p_value,
            "observations": self.observations,
            "estimate": self.estimate,
            "confidence_low": self.low,
            "confidence_high": self.high,
        }


def mean_test(returns: FloatArray, *, lags: int | None = None, confidence: float = 0.95) -> MeanTest:
    """Whether an average return differs from zero, with Newey-West errors that allow for autocorrelation."""
    n = len(returns)
    _need(n, 20, "A test of the average return")
    mean = float(np.mean(returns))
    error = math.sqrt(newey_west_variance(returns, lags) / n)
    if error <= 0:
        return MeanTest(0.0, 1.0, n, mean, mean, mean)
    statistic = mean / error
    p = 2.0 * float(stats.t.sf(abs(statistic), n - 1))
    margin = float(stats.t.ppf(0.5 + confidence / 2.0, n - 1)) * error
    return MeanTest(statistic, p, n, mean, mean - margin, mean + margin)


def newey_west_variance(x: FloatArray, lags: int | None = None) -> float:
    """Long-run variance. With no lags it is the ordinary variance."""
    n = len(x)
    count = lags if lags is not None else int(4 * (n / 100.0) ** (2.0 / 9.0))
    centred = x - x.mean()
    total = float(centred @ centred) / n
    for k in range(1, min(count, n - 1) + 1):
        weight = 1.0 - k / (count + 1.0)
        total += 2.0 * weight * float(centred[k:] @ centred[:-k]) / n
    return max(0.0, total) * n / (n - 1)


def adjust_p_values(p_values: Sequence[float]) -> list[float]:
    """Benjamini-Hochberg adjustment for running several tests at once."""
    p = np.asarray(p_values, dtype=np.float64)
    n = len(p)
    order = np.argsort(p)
    scaled = p[order] * n / np.arange(1, n + 1)
    adjusted = np.minimum(1.0, np.minimum.accumulate(scaled[::-1])[::-1])
    out = np.empty(n)
    out[order] = adjusted
    return [float(v) for v in out]


def bootstrap_interval(
    x: FloatArray,
    statistic: Callable[[FloatArray], float],
    *,
    samples: int = 1_000,
    block: int = 1,
    confidence: float = 0.95,
    seed: int = 7,
) -> tuple[float, float]:
    """Percentile interval from resampling blocks of consecutive values, which keeps short-term dependence."""
    n = len(x)
    _need(n, 10, "A bootstrap interval")
    if not 1 <= block <= n:
        raise InvalidRequestError("The block length must be between 1 and the number of observations.")
    rng = np.random.default_rng(seed)
    pieces = int(math.ceil(n / block))
    values = np.empty(samples)
    for i in range(samples):
        starts = rng.integers(0, n - block + 1, size=pieces)
        index = (starts[:, None] + np.arange(block)[None, :]).ravel()[:n]
        values[i] = statistic(x[index])
    tail = (1.0 - confidence) / 2.0
    return float(np.quantile(values, tail)), float(np.quantile(values, 1.0 - tail))


# Bayesian updating ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class BetaBelief:
    """What is believed about a success rate, as a beta distribution."""

    alpha: float = 1.0
    beta: float = 1.0

    def update(self, successes: float, failures: float) -> BetaBelief:
        if successes < 0 or failures < 0:
            raise InvalidRequestError("Counts cannot be negative.")
        return BetaBelief(self.alpha + successes, self.beta + failures)

    @property
    def mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)

    def interval(self, confidence: float = 0.95) -> tuple[float, float]:
        tail = (1.0 - confidence) / 2.0
        low, high = stats.beta.ppf([tail, 1.0 - tail], self.alpha, self.beta)
        return float(low), float(high)

    def probability_above(self, level: float) -> float:
        return float(stats.beta.sf(level, self.alpha, self.beta))


@dataclass(frozen=True)
class NormalBelief:
    """What is believed about an average with known noise, as a normal distribution."""

    mean: float
    variance: float

    def update(self, observations: FloatArray, noise_variance: float) -> NormalBelief:
        if self.variance <= 0 or noise_variance <= 0:
            raise InvalidRequestError("Variances must be positive.")
        n = len(observations)
        if n == 0:
            return self
        precision = 1.0 / self.variance + n / noise_variance
        mean = (self.mean / self.variance + float(np.sum(observations)) / noise_variance) / precision
        return NormalBelief(mean, 1.0 / precision)

    def probability_positive(self) -> float:
        return float(stats.norm.sf(0.0, self.mean, math.sqrt(self.variance)))


# Correlation ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CorrelationResult:
    pearson: float
    spearman: float
    p_value: float
    low: float
    high: float
    observations: int
    recent: float | None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def correlation(x: FloatArray, y: FloatArray, *, recent: int = 30) -> CorrelationResult:
    """Correlation of two return series with a confidence interval, and how it looks lately."""
    if len(x) != len(y):
        raise InvalidRequestError("The two series must have the same length.")
    n = len(x)
    _need(n, 20, "A correlation")
    if np.std(x) == 0 or np.std(y) == 0:
        raise InsufficientDataError("One of the series did not move, so it has no correlation.")
    r, p = stats.pearsonr(x, y)
    z, margin = math.atanh(min(max(float(r), -0.999999), 0.999999)), 1.96 / math.sqrt(n - 3)
    lately = None
    if n >= 2 * recent and np.std(x[-recent:]) > 0 and np.std(y[-recent:]) > 0:
        lately = float(np.corrcoef(x[-recent:], y[-recent:])[0, 1])
    return CorrelationResult(
        float(r),
        float(stats.spearmanr(x, y).statistic),
        float(p),
        math.tanh(z - margin),
        math.tanh(z + margin),
        n,
        lately,
    )


def lead_lag(x: FloatArray, y: FloatArray, max_lag: int = 5) -> dict[str, Any]:
    """The shift at which ``x`` lines up best with ``y``. A positive lag means ``x`` moves first."""
    _need(len(x), 50, "A lead-lag study")
    values: dict[int, float] = {}
    for k in range(-max_lag, max_lag + 1):
        a, b = (x[: len(x) - k], y[k:]) if k >= 0 else (x[-k:], y[: len(y) + k])
        values[k] = float(np.corrcoef(a, b)[0, 1])
    best = max((k for k in values if k != 0), key=lambda k: abs(values[k]))
    # Several lags were tried, so the threshold is the one for the largest of them.
    threshold = float(stats.norm.ppf(1.0 - 0.025 / (2 * max_lag))) / math.sqrt(len(x))
    return {
        "correlations": {str(k): round(v, 4) for k, v in values.items()},
        "best_lag": best,
        "correlation_at_best_lag": values[best],
        "threshold": threshold,
        "significant": abs(values[best]) > threshold,
        "observations": len(x),
    }


def shrunk_covariance(returns: npt.NDArray[np.float64]) -> tuple[npt.NDArray[np.float64], float]:
    """Ledoit-Wolf covariance: the sample estimate pulled towards a scaled identity. Returns the pull too."""
    t, n = returns.shape
    _need(t, max(20, n + 2), "A covariance matrix")
    x = returns - returns.mean(axis=0)
    sample = x.T @ x / t
    scale = float(np.trace(sample)) / n
    target = scale * np.eye(n)
    distance = float(np.sum((sample - target) ** 2)) / n
    if distance <= 0:
        return sample, 0.0
    noise = float(np.mean([np.sum((np.outer(row, row) - sample) ** 2) for row in x])) / (n * t)
    pull = min(1.0, noise / distance)
    return pull * target + (1.0 - pull) * sample, pull


# Regression -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RegressionResult:
    coefficients: tuple[float, ...]
    standard_errors: tuple[float, ...]
    t_values: tuple[float, ...]
    p_values: tuple[float, ...]
    r_squared: float
    residual_std: float
    observations: int
    residuals: FloatArray

    def as_dict(self, names: Sequence[str] | None = None) -> dict[str, Any]:
        labels = list(names) if names is not None else [f"x{i}" for i in range(len(self.coefficients))]
        return {
            "terms": [
                {"name": n, "coefficient": c, "standard_error": s, "t": t, "p_value": p}
                for n, c, s, t, p in zip(
                    labels, self.coefficients, self.standard_errors, self.t_values, self.p_values, strict=True
                )
            ],
            "r_squared": self.r_squared,
            "residual_std": self.residual_std,
            "observations": self.observations,
        }


def regress(y: FloatArray, x: npt.NDArray[np.float64], *, robust_lags: int | None = None) -> RegressionResult:
    """Least squares with a constant first. ``robust_lags`` switches to Newey-West standard errors."""
    design = np.column_stack([np.ones(len(y)), x])
    n, k = design.shape
    _need(n, k + 10, "A regression")
    inverse = np.linalg.pinv(design.T @ design)
    beta = inverse @ design.T @ y
    residuals = y - design @ beta
    if robust_lags is None:
        covariance = inverse * float(residuals @ residuals) / (n - k)
    else:
        scores = design * residuals[:, None]
        middle = scores.T @ scores
        for lag in range(1, robust_lags + 1):
            step = scores[lag:].T @ scores[:-lag]
            middle += (1.0 - lag / (robust_lags + 1.0)) * (step + step.T)
        covariance = inverse @ middle @ inverse * n / (n - k)
    errors = np.sqrt(np.maximum(np.diag(covariance), 0.0))
    with np.errstate(divide="ignore", invalid="ignore"):
        t = np.where(errors > 0, beta / errors, 0.0)
    p = 2.0 * stats.t.sf(np.abs(t), n - k)
    total = float(np.sum((y - y.mean()) ** 2))
    return RegressionResult(
        tuple(float(v) for v in beta),
        tuple(float(v) for v in errors),
        tuple(float(v) for v in t),
        tuple(float(v) for v in p),
        1.0 - float(residuals @ residuals) / total if total > 0 else 0.0,
        float(np.sqrt(residuals @ residuals / (n - k))),
        n,
        residuals,
    )


# Stationarity and cointegration ---------------------------------------------------------------------------

#: MacKinnon (2010) response surfaces for the 1%, 5%, and 10% critical values, with a constant.
_MACKINNON: dict[int, tuple[tuple[float, float, float, float], ...]] = {
    1: ((-3.43035, -6.5393, -16.786, -79.433), (-2.86154, -2.8903, -4.234, -40.040), (-2.56677, -1.5384, -2.809, 0.0)),
    2: ((-3.89644, -10.9519, -33.527, 0.0), (-3.33613, -6.1101, -6.823, 0.0), (-3.04445, -4.2412, -2.720, 0.0)),
}


@dataclass(frozen=True)
class UnitRootTest:
    statistic: float
    lags: int
    observations: int
    critical_1: float
    critical_5: float
    critical_10: float

    @property
    def stationary(self) -> bool:
        """Whether a random walk is rejected at the 5% level."""
        return self.statistic < self.critical_5

    def as_dict(self) -> dict[str, Any]:
        return {
            "statistic": round(self.statistic, 4),
            "critical_values": {"1%": self.critical_1, "5%": self.critical_5, "10%": self.critical_10},
            "lags": self.lags,
            "observations": self.observations,
            "stationary_at_5pct": self.stationary,
        }


def adf_test(x: FloatArray, max_lag: int | None = None, *, variables: int = 1, constant: bool = True) -> UnitRootTest:
    """Augmented Dickey-Fuller test. The lag count is chosen by AIC."""
    n = len(x)
    _need(n, 30, "A stationarity test")
    limit = max_lag if max_lag is not None else min(int(math.ceil(12.0 * (n / 100.0) ** 0.25)), n // 2 - 3)
    change = np.diff(x)

    def fit(lags: int, skip: int) -> tuple[float, float, int]:
        y = change[skip:]
        columns = [x[skip:-1]] + [change[skip - k : len(change) - k] for k in range(1, lags + 1)]
        if constant:
            columns.append(np.ones(len(y)))
        design = np.column_stack(columns)
        beta, *_ = np.linalg.lstsq(design, y, rcond=None)
        residuals = y - design @ beta
        count, terms = design.shape
        ssr = float(residuals @ residuals)
        aic = count * math.log(max(ssr, 1e-300) / count) + 2.0 * terms
        error = math.sqrt(ssr / (count - terms) * float(np.linalg.pinv(design.T @ design)[0, 0]))
        return aic, float(beta[0]) / error if error > 0 else 0.0, count

    lags = min(range(limit + 1), key=lambda k: fit(k, limit)[0])
    _, statistic, used = fit(lags, lags)
    critical = tuple(b0 + b1 / used + b2 / used**2 + b3 / used**3 for b0, b1, b2, b3 in _MACKINNON[variables])
    return UnitRootTest(statistic, lags, used, *(round(c, 4) for c in critical))


def half_life(spread: FloatArray) -> float | None:
    """Bars for a gap from the average to close by half. ``None`` when the series does not revert."""
    _need(len(spread), 30, "A half-life")
    result = regress(np.diff(spread), spread[:-1, None])
    speed = result.coefficients[1]
    if speed >= 0 or speed <= -1:
        return None if speed >= 0 else 1.0
    return -math.log(2.0) / math.log(1.0 + speed)


def reversion_p_value(changes: FloatArray, *, samples: int = 400, seed: int = 7) -> float:
    """How likely luck alone pulls the running sum of ``changes`` back to its average this strongly.

    What a regression leaves over adds up to zero, so its path always ends where it began, and an ordinary test takes
    that for a pull. Here the path is compared with the same changes in random order, which end there too.
    """
    _need(len(changes), 30, "A test for mean reversion")
    orders = np.random.default_rng(seed).permuted(np.tile(changes, (samples, 1)), axis=1)

    def pull(steps: npt.NDArray[np.float64]) -> FloatArray:
        before = np.cumsum(steps, axis=1)[:, :-1]
        before = before - before.mean(axis=1, keepdims=True)
        size = np.maximum(np.sum(before**2, axis=1), 1e-300)
        return np.asarray(np.sum(before * steps[:, 1:], axis=1) / size, dtype=np.float64)

    stronger = int(np.sum(pull(orders) <= pull(changes[None, :])[0]))
    return (1 + stronger) / (1 + samples)


def variance_ratio_test(prices: FloatArray, lag: int = 10) -> tuple[float, float]:
    """Variance of ``lag``-bar moves against that of single bars, and its distance from 1 in standard errors.

    Below 1 the price turns back, above 1 it keeps going. The errors are those of Lo and MacKinlay (1988), which stay
    right when calm and wild times alternate.
    """
    n = len(prices) - 1
    _need(n, 5 * lag, "A variance ratio")
    average = float(prices[-1] - prices[0]) / n
    single, long = np.diff(prices) - average, prices[lag:] - prices[:-lag] - lag * average
    squares = single**2
    total = float(squares.sum())
    if total <= 0:
        raise InsufficientDataError("The price did not move enough for a variance ratio.")
    ratio = float(long @ long) / (lag * (n - lag + 1) * (1 - lag / n)) / (total / (n - 1))
    spread = sum((2 * (lag - k) / lag) ** 2 * n * float(squares[k:] @ squares[:-k]) / total**2 for k in range(1, lag))
    return ratio, (ratio - 1) * math.sqrt(n / spread) if spread > 0 else 0.0


def hurst_exponent(x: FloatArray, max_lag: int = 50) -> float:
    """From how the spread of differences grows with their length: 0.5 is a random walk, lower reverts."""
    _need(len(x), max_lag * 2, "A Hurst exponent")
    lags = np.unique(np.logspace(math.log10(2), math.log10(max_lag), 15).astype(int))
    spread = np.array([np.std(x[k:] - x[:-k]) for k in lags])
    if np.any(spread <= 0):
        raise InsufficientDataError("The series did not move enough to estimate a Hurst exponent.")
    return float(np.polyfit(np.log(lags), np.log(spread), 1)[0])


@dataclass(frozen=True)
class Cointegration:
    hedge_ratio: float
    intercept: float
    test: UnitRootTest
    half_life: float | None
    spread: FloatArray
    zscore: float

    @property
    def cointegrated(self) -> bool:
        return self.test.stationary

    def as_dict(self) -> dict[str, Any]:
        return {
            "hedge_ratio": self.hedge_ratio,
            "intercept": self.intercept,
            "test": self.test.as_dict(),
            "cointegrated_at_5pct": self.cointegrated,
            "half_life_bars": self.half_life,
            "spread_zscore": self.zscore,
        }


def engle_granger(y: FloatArray, x: FloatArray) -> Cointegration:
    """Whether two prices share a long-run relation, with the hedge ratio from least squares."""
    if len(y) != len(x):
        raise InvalidRequestError("The two series must have the same length.")
    _need(len(y), 60, "A cointegration test")
    fit = regress(y, x[:, None])
    spread = fit.residuals
    test = adf_test(spread, variables=2, constant=False)
    deviation = float(np.std(spread, ddof=1))
    return Cointegration(
        fit.coefficients[1],
        fit.coefficients[0],
        test,
        half_life(spread),
        spread,
        float(spread[-1]) / deviation if deviation > 0 else 0.0,
    )


# Kalman filters -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DynamicRegression:
    """Hedge ratio and intercept that are allowed to drift."""

    slope: FloatArray
    intercept: FloatArray
    #: Prediction error known at each bar, and its standard deviation.
    errors: FloatArray
    error_std: FloatArray


def kalman_regression(
    y: FloatArray, x: FloatArray, *, drift: float = 1e-4, noise: float | None = None
) -> DynamicRegression:
    """Regression of ``y`` on ``x`` with coefficients that follow a random walk.

    Each prediction uses only earlier bars. ``drift`` is how fast the relation may change.
    """
    n = len(y)
    _need(n, 20, "A Kalman regression")
    observation = noise if noise is not None else max(float(np.var(np.diff(y))), 1e-12)
    state = np.array([0.0, float(y[0])])
    covariance = np.diag([1.0, observation * 100.0 + 1.0])
    wander = drift / (1.0 - drift) * np.eye(2)
    slope, intercept, errors, spread = (np.empty(n) for _ in range(4))
    for i in range(n):
        h = np.array([float(x[i]), 1.0])
        covariance = covariance + wander
        variance = float(h @ covariance @ h) + observation
        error = float(y[i]) - float(h @ state)
        gain = covariance @ h / variance
        state = state + gain * error
        covariance = covariance - np.outer(gain, h @ covariance)
        slope[i], intercept[i], errors[i], spread[i] = state[0], state[1], error, math.sqrt(variance)
    return DynamicRegression(slope, intercept, errors, spread)


@dataclass(frozen=True)
class LocalTrend:
    level: FloatArray
    trend: FloatArray
    prediction: FloatArray
    prediction_std: FloatArray


def kalman_trend(x: FloatArray, *, level_noise: float = 0.05, trend_noise: float = 0.002) -> LocalTrend:
    """A smooth level and its slope, estimated one bar at a time. ``prediction`` was made before each bar."""
    n = len(x)
    _need(n, 20, "A Kalman trend")
    scale = max(float(np.var(np.diff(x))), 1e-16)
    # The state is (level, slope) and its covariance is symmetric, so plain numbers are enough and much faster.
    wander_level, wander_slope = level_noise * scale, trend_noise * scale
    now, slope = float(x[0]), 0.0
    p_level, p_both, p_slope = scale * 10.0, 0.0, scale
    level, trend, prediction, spread = (np.empty(n) for _ in range(4))
    for i, value in enumerate(x.tolist()):
        now += slope
        p_level, p_both, p_slope = (
            p_level + 2.0 * p_both + p_slope + wander_level,
            p_both + p_slope,
            p_slope + wander_slope,
        )
        variance = p_level + scale
        prediction[i], spread[i] = now, math.sqrt(variance)
        gain_level, gain_slope = p_level / variance, p_both / variance
        error = value - now
        now, slope = now + gain_level * error, slope + gain_slope * error
        p_level, p_both, p_slope = (
            p_level - gain_level * p_level,
            p_both - gain_level * p_both,
            p_slope - gain_slope * p_both,
        )
        level[i], trend[i] = now, slope
    return LocalTrend(level, trend, prediction, spread)


# Factors --------------------------------------------------------------------------------------------------


def principal_components(returns: npt.NDArray[np.float64], names: Sequence[str], count: int = 3) -> dict[str, Any]:
    """Common drivers of several return series, from the correlation matrix."""
    t, n = returns.shape
    _need(t, max(30, 2 * n), "A factor model")
    spread = returns.std(axis=0, ddof=1)
    if np.any(spread <= 0):
        raise InsufficientDataError("One of the series did not move, so it cannot be part of a factor model.")
    standard = (returns - returns.mean(axis=0)) / spread
    values, vectors = np.linalg.eigh(standard.T @ standard / (t - 1))
    order = np.argsort(values)[::-1]
    values, vectors = values[order], vectors[:, order]
    vectors = vectors * np.where(vectors.sum(axis=0) < 0, -1.0, 1.0)
    # Eigenvalues below this edge are what unrelated series of this size would show by chance.
    noise_edge = (1.0 + math.sqrt(n / t)) ** 2
    return {
        "observations": t,
        "series": list(names),
        "explained": [float(v) / n for v in values[:count]],
        "noise_edge": noise_edge,
        "meaningful_factors": int(np.sum(values > noise_edge)),
        "loadings": [
            {name: round(float(vectors[i, k]), 4) for i, name in enumerate(names)} for k in range(min(count, n))
        ],
        "scores": standard @ vectors[:, :count],
    }
