"""Forecasts and, above all, honest checks of them.

A forecast is only shown as useful when it beats a simple baseline on bars it has never seen. The baselines are
hard to beat: for prices, "no change"; for direction, the past share of rising bars; for volatility, a moving average.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats

from core.contracts.market import FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative.statistics import kalman_trend, newey_west_variance

# Scores ---------------------------------------------------------------------------------------------------


def brier_score(probabilities: FloatArray, outcomes: FloatArray) -> float:
    """Average squared error of a probability. Always saying 50% scores 0.25; lower is better."""
    return float(np.mean((probabilities - outcomes) ** 2))


def log_loss(probabilities: FloatArray, outcomes: FloatArray) -> float:
    p = np.clip(probabilities, 1e-9, 1.0 - 1e-9)
    return float(-np.mean(outcomes * np.log(p) + (1.0 - outcomes) * np.log(1.0 - p)))


def pinball_loss(quantile: float, forecasts: FloatArray, actuals: FloatArray) -> float:
    error = actuals - forecasts
    return float(np.mean(np.maximum(quantile * error, (quantile - 1.0) * error)))


def qlike(variances: FloatArray, squared_returns: FloatArray) -> float:
    """Loss for variance forecasts that stays fair when the truth is only seen as a squared return."""
    ratio = np.maximum(squared_returns, 1e-18) / np.maximum(variances, 1e-18)
    return float(np.mean(ratio - np.log(ratio) - 1.0))


@dataclass(frozen=True)
class Calibration:
    """Whether events given a probability of p happen about p of the time."""

    bins: tuple[dict[str, float], ...]
    expected_error: float
    observations: int

    def as_dict(self) -> dict[str, Any]:
        return {"bins": list(self.bins), "expected_error": self.expected_error, "observations": self.observations}


def calibration(probabilities: FloatArray, outcomes: FloatArray, bins: int = 10) -> Calibration:
    if len(probabilities) != len(outcomes) or len(outcomes) < 20:
        raise InsufficientDataError("Calibration needs at least 20 forecasts with known outcomes.")
    edges = np.linspace(0.0, 1.0, bins + 1)
    index = np.clip(np.searchsorted(edges, probabilities, side="right") - 1, 0, bins - 1)
    rows, error = [], 0.0
    for b in range(bins):
        chosen = index == b
        count = int(chosen.sum())
        if count == 0:
            continue
        said, happened = float(probabilities[chosen].mean()), float(outcomes[chosen].mean())
        margin = 1.96 * math.sqrt(max(happened * (1 - happened), 0.25 / count) / count)
        rows.append({"forecast": said, "observed": happened, "count": float(count), "margin": margin})
        error += count / len(outcomes) * abs(said - happened)
    return Calibration(tuple(rows), error, len(outcomes))


@dataclass(frozen=True)
class ComparisonTest:
    statistic: float
    p_value: float
    mean_difference: float
    observations: int

    @property
    def first_is_better(self) -> bool:
        return self.mean_difference < 0 and self.p_value < 0.05


def diebold_mariano(first_losses: FloatArray, second_losses: FloatArray, horizon: int = 1) -> ComparisonTest:
    """Whether one forecast's losses are really lower than another's, with the small-sample correction."""
    if len(first_losses) != len(second_losses):
        raise InvalidRequestError("The two loss series must have the same length.")
    difference = first_losses - second_losses
    n = len(difference)
    if n < 20:
        raise InsufficientDataError("Comparing forecasts needs at least 20 predictions.")
    variance = newey_west_variance(difference, max(0, horizon - 1)) / n
    mean = float(np.mean(difference))
    if variance <= 0:
        return ComparisonTest(0.0, 1.0, mean, n)
    correction = math.sqrt(max(0.0, (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n))
    statistic = mean / math.sqrt(variance) * correction
    return ComparisonTest(statistic, 2.0 * float(stats.t.sf(abs(statistic), n - 1)), mean, n)


# Walk-forward splits --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Fold:
    train: tuple[int, int]
    test: tuple[int, int]


def walk_forward_folds(
    observations: int, *, folds: int = 5, minimum_train: int = 200, gap: int = 0, rolling: int | None = None
) -> list[Fold]:
    """Train on the past, test on what follows, move forward, repeat.

    ``gap`` bars between the two are dropped. It must be at least the number of bars a label looks ahead, or the last
    training labels would already contain the start of the test period.
    """
    if folds < 1 or gap < 0:
        raise InvalidRequestError("The number of folds must be positive and the gap cannot be negative.")
    room = observations - minimum_train - gap
    size = room // folds
    if size < 10:
        raise InsufficientDataError(
            f"{observations} observations are too few for {folds} test periods after {minimum_train} for training."
        )
    out = []
    for k in range(folds):
        test_start = observations - (folds - k) * size
        train_end = test_start - gap
        train_start = max(0, train_end - rolling) if rolling is not None else 0
        out.append(Fold((train_start, train_end), (test_start, test_start + size)))
    return out


# Point and interval forecasts -----------------------------------------------------------------------------


@dataclass(frozen=True)
class ForecastEvaluation:
    """Out-of-sample errors of a model next to its baseline."""

    model: str
    baseline: str
    observations: int
    model_error: float
    baseline_error: float
    p_value: float
    coverage_80: float | None
    beats_baseline: bool

    @property
    def skill(self) -> float:
        """Share of the baseline's error removed. Negative when the model is worse."""
        return 1.0 - self.model_error / self.baseline_error if self.baseline_error > 0 else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "skill": self.skill}


Forecaster = Callable[[FloatArray, int], tuple[float, float]]


def random_walk(history: FloatArray, horizon: int) -> tuple[float, float]:
    """No expected change, with an error that grows with the square root of time."""
    return 0.0, float(np.std(history, ddof=1)) * math.sqrt(horizon)


def drift_forecast(history: FloatArray, horizon: int) -> tuple[float, float]:
    """The past average continues. The error includes how uncertain that average is."""
    spread = float(np.std(history, ddof=1))
    return float(np.mean(history)) * horizon, spread * math.sqrt(horizon + horizon**2 / len(history))


def autoregressive_forecast(history: FloatArray, horizon: int, *, lags: int = 3) -> tuple[float, float]:
    """Returns depend linearly on the last few. Forecast by repeating the one-step rule."""
    y = history[lags:]
    x = np.column_stack([np.ones(len(y))] + [history[lags - k : len(history) - k] for k in range(1, lags + 1)])
    beta, *_ = np.linalg.lstsq(x, y, rcond=None)
    spread = float(np.std(y - x @ beta, ddof=lags + 1))
    recent, total = list(history[-lags:][::-1]), 0.0
    for _ in range(horizon):
        step = float(beta[0] + np.dot(beta[1:], recent))
        total += step
        recent = [step, *recent[:-1]]
    return total, spread * math.sqrt(horizon)


def exponential_forecast(history: FloatArray, horizon: int, *, alpha: float = 0.1) -> tuple[float, float]:
    """The exponentially weighted average return continues."""
    weights = (1.0 - alpha) ** np.arange(len(history))[::-1]
    return float(history @ weights / weights.sum()) * horizon, float(np.std(history, ddof=1)) * math.sqrt(horizon)


def kalman_forecast(history: FloatArray, horizon: int) -> tuple[float, float]:
    """A level and a slope followed by a Kalman filter carry on. It adapts faster than a long average."""
    path = np.cumsum(history)
    state = kalman_trend(path)
    expected = float(state.level[-1] + horizon * state.trend[-1] - path[-1])
    return expected, float(np.std(history, ddof=1)) * math.sqrt(horizon)


FORECASTERS: dict[str, Forecaster] = {
    "random_walk": random_walk,
    "drift": drift_forecast,
    "autoregressive": autoregressive_forecast,
    "exponential": exponential_forecast,
    "kalman_trend": kalman_forecast,
}


def evaluate_forecaster(
    returns: FloatArray, name: str, horizon: int = 1, *, minimum_train: int = 150, step: int | None = None
) -> ForecastEvaluation:
    """Forecast repeatedly from an expanding window and compare with "no change" on the same bars."""
    if name not in FORECASTERS:
        raise InvalidRequestError(f"Unknown forecaster '{name}'. Choose from {', '.join(FORECASTERS)}.")
    stride = step or horizon
    origins = range(minimum_train, len(returns) - horizon + 1, stride)
    if len(origins) < 20:
        raise InsufficientDataError("There is not enough history to test this forecast on unseen bars.")
    z80 = float(stats.norm.ppf(0.9))
    losses, base, inside = [], [], 0
    for origin in origins:
        history = returns[:origin]
        actual = float(np.sum(returns[origin : origin + horizon]))
        centre, spread = FORECASTERS[name](history, horizon)
        reference, _ = random_walk(history, horizon)
        losses.append((actual - centre) ** 2)
        base.append((actual - reference) ** 2)
        inside += abs(actual - centre) <= z80 * spread
    model, baseline = np.array(losses), np.array(base)
    if name == "random_walk":
        p_value, better = 1.0, False
    else:
        test = diebold_mariano(model, baseline, max(1, math.ceil(horizon / stride)))
        p_value, better = test.p_value, test.first_is_better
    return ForecastEvaluation(
        name,
        "random_walk",
        len(losses),
        math.sqrt(float(model.mean())),
        math.sqrt(float(baseline.mean())),
        p_value,
        inside / len(losses),
        better,
    )


def best_forecast(returns: FloatArray, price: float, horizon: int) -> dict[str, Any]:
    """Test every forecaster, use the best one that beats "no change", and otherwise say there is no edge."""
    evaluations = [evaluate_forecaster(returns, name, horizon) for name in FORECASTERS if name != "random_walk"]
    better = [e for e in evaluations if e.beats_baseline]
    chosen = max(better, key=lambda e: e.skill).model if better else "random_walk"
    centre, spread = FORECASTERS[chosen](returns, horizon)
    quantiles = {q: math.exp(centre + float(stats.norm.ppf(q)) * spread) * price for q in (0.05, 0.1, 0.5, 0.9, 0.95)}
    baseline = evaluate_forecaster(returns, "random_walk", horizon)
    return {
        "model": chosen,
        "has_edge": chosen != "random_walk",
        "horizon_bars": horizon,
        "price_now": price,
        "expected_log_return": centre,
        "range_80": [quantiles[0.1], quantiles[0.9]],
        "range_90": [quantiles[0.05], quantiles[0.95]],
        "probability_up": float(stats.norm.cdf(centre / spread)) if spread > 0 else 0.5,
        "coverage_80_out_of_sample": (
            next(e.coverage_80 for e in evaluations if e.model == chosen)
            if chosen != "random_walk"
            else baseline.coverage_80
        ),
        "evaluations": [e.as_dict() for e in evaluations],
        "note": (
            "This model beat 'no change' on unseen bars. The edge is small and may not last."
            if better
            else "No model beat 'no change' on unseen bars, so only the likely range is informative."
        ),
    }


# Direction forecasts --------------------------------------------------------------------------------------


def evaluate_direction(
    probabilities: FloatArray, outcomes: FloatArray, base_rates: FloatArray, *, horizon: int = 1
) -> dict[str, Any]:
    """Score probabilities of a rise against always quoting the share of rises known at the time."""
    if not len(probabilities) == len(outcomes) == len(base_rates):
        raise InvalidRequestError("Probabilities, outcomes, and base rates must have the same length.")
    test = diebold_mariano((probabilities - outcomes) ** 2, (base_rates - outcomes) ** 2, horizon)
    model, base = brier_score(probabilities, outcomes), brier_score(base_rates, outcomes)
    hits = float(np.mean((probabilities > 0.5) == (outcomes > 0.5)))
    return {
        "observations": len(outcomes),
        "brier": model,
        "baseline_brier": base,
        "brier_skill": 1.0 - model / base if base > 0 else 0.0,
        "log_loss": log_loss(probabilities, outcomes),
        "accuracy": hits,
        "p_value": test.p_value,
        "beats_baseline": test.first_is_better,
        "calibration": calibration(probabilities, outcomes).as_dict(),
    }


# Volatility forecasts -------------------------------------------------------------------------------------


def har_forecast(ranges: FloatArray) -> float:
    """Heterogeneous autoregression on a per-bar volatility measure: last bar, last week, last month."""
    n = len(ranges)
    if n < 60:
        raise InsufficientDataError("A HAR forecast needs at least 60 bars.")
    week = np.convolve(ranges, np.ones(5) / 5, mode="valid")
    month = np.convolve(ranges, np.ones(22) / 22, mode="valid")
    y = ranges[22:]
    x = np.column_stack([np.ones(n - 22), ranges[21:-1], week[17:-1], month[:-1]])
    beta, *_ = np.linalg.lstsq(x, y, rcond=None)
    newest = np.array([1.0, ranges[-1], week[-1], month[-1]])
    return max(float(newest @ beta), float(np.min(ranges)))


# Combining forecasts --------------------------------------------------------------------------------------


def combine_probabilities(
    probabilities: Sequence[float], weights: Sequence[float], *, base_rate: float = 0.5
) -> dict[str, float]:
    """Weighted average in log-odds, shrunk towards the base rate, with a measure of disagreement."""
    if len(probabilities) != len(weights) or not probabilities:
        raise InvalidRequestError("Give one weight per probability.")
    p = np.clip(np.asarray(probabilities, dtype=np.float64), 0.01, 0.99)
    w = np.asarray(weights, dtype=np.float64)
    if np.any(w < 0):
        raise InvalidRequestError("Weights cannot be negative.")
    prior = math.log(base_rate / (1.0 - base_rate))
    odds = np.log(p / (1.0 - p))
    # The extra unit of weight sits on the base rate, so weak evidence stays close to it.
    combined = (float(w @ odds) + prior) / (float(w.sum()) + 1.0)
    return {
        "probability": 1.0 / (1.0 + math.exp(-combined)),
        "disagreement": float(np.std(p)),
        "total_weight": float(w.sum()),
    }
