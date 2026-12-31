"""Portfolio construction and position sizing."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import numpy.typing as npt
from scipy import optimize
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.spatial.distance import squareform

from core.contracts.market import FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative.statistics import shrunk_covariance

Matrix = npt.NDArray[np.float64]


def equal_weights(count: int) -> FloatArray:
    return np.full(count, 1.0 / count)


def inverse_volatility(covariance: Matrix) -> FloatArray:
    weight = 1.0 / np.sqrt(np.diag(covariance))
    return np.asarray(weight / weight.sum(), dtype=np.float64)


def _solve(objective, count: int, ceiling: float) -> FloatArray:  # type: ignore[no-untyped-def]
    if ceiling * count < 1.0 - 1e-9:
        raise InvalidRequestError(f"With {count} assets, a cap of {ceiling:.0%} each cannot add up to 100%.")
    result = optimize.minimize(
        objective,
        equal_weights(count),
        method="SLSQP",
        bounds=[(0.0, ceiling)] * count,
        constraints=[{"type": "eq", "fun": lambda w: float(np.sum(w)) - 1.0}],
        options={"maxiter": 500, "ftol": 1e-12},
    )
    if not result.success:
        raise InsufficientDataError(f"The optimiser did not settle: {result.message}")
    weights = np.clip(result.x, 0.0, None)
    return np.asarray(weights / weights.sum(), dtype=np.float64)


def minimum_variance(covariance: Matrix, *, ceiling: float = 1.0) -> FloatArray:
    scale = float(np.trace(covariance)) / len(covariance)
    return _solve(lambda w: float(w @ covariance @ w) / scale, len(covariance), ceiling)


def maximum_sharpe(means: FloatArray, covariance: Matrix, *, ceiling: float = 1.0) -> FloatArray:
    """Highest expected return per unit of risk. Very sensitive to the expected returns, which are hard to know."""
    if float(np.max(means)) <= 0:
        raise InvalidRequestError("No asset has a positive expected return, so there is nothing to optimize.")
    return _solve(lambda w: -float(w @ means) / math.sqrt(float(w @ covariance @ w)), len(covariance), ceiling)


def risk_parity(covariance: Matrix) -> FloatArray:
    """Every asset contributes the same share of risk (long only), by cyclical coordinate descent."""
    n = len(covariance)
    weights = inverse_volatility(covariance)
    for _ in range(500):
        before = weights.copy()
        for i in range(n):
            rest = float(covariance[i] @ weights) - covariance[i, i] * weights[i]
            risk = math.sqrt(float(weights @ covariance @ weights))
            weights[i] = (-rest + math.sqrt(rest**2 + 4 * covariance[i, i] * risk / n)) / (2 * covariance[i, i])
        if float(np.max(np.abs(weights - before))) < 1e-10:
            break
    return np.asarray(weights / weights.sum(), dtype=np.float64)


def hierarchical_risk_parity(covariance: Matrix) -> FloatArray:
    """Splits risk down a tree of similar assets (Lopez de Prado 2016). Needs no matrix inversion."""
    n = len(covariance)
    if n == 1:
        return np.ones(1)
    spread = np.sqrt(np.diag(covariance))
    correlation = np.clip(covariance / np.outer(spread, spread), -1.0, 1.0)
    distance = np.sqrt(np.maximum(0.0, (1.0 - correlation) / 2.0))
    np.fill_diagonal(distance, 0.0)
    order = [int(i) for i in leaves_list(linkage(squareform(distance, checks=False), method="single"))]
    weights = np.ones(n)

    def cluster_variance(items: Sequence[int]) -> float:
        part = covariance[np.ix_(items, items)]
        inverse = 1.0 / np.diag(part)
        w = inverse / inverse.sum()
        return float(w @ part @ w)

    queue = [order]
    while queue:
        items = queue.pop()
        if len(items) < 2:
            continue
        left, right = items[: len(items) // 2], items[len(items) // 2 :]
        a, b = cluster_variance(left), cluster_variance(right)
        share = 1.0 - a / (a + b)
        weights[left] *= share
        weights[right] *= 1.0 - share
        queue += [left, right]
    return np.asarray(weights / weights.sum(), dtype=np.float64)


def risk_contributions(weights: FloatArray, covariance: Matrix) -> FloatArray:
    """Share of portfolio variance that each asset is responsible for."""
    total = float(weights @ covariance @ weights)
    if total <= 0:
        raise InsufficientDataError("The portfolio has no risk to divide.")
    return np.asarray(weights * (covariance @ weights) / total, dtype=np.float64)


METHODS = ("equal_weight", "inverse_volatility", "minimum_variance", "risk_parity", "hierarchical", "maximum_sharpe")


def allocate(
    returns: Matrix, names: Sequence[str], *, method: str = "risk_parity", ceiling: float = 1.0, periods: float = 252.0
) -> dict[str, Any]:
    """Weights for a set of return series, with the risk each one adds."""
    if method not in METHODS:
        raise InvalidRequestError(f"The method must be one of {', '.join(METHODS)}.")
    if returns.shape[1] != len(names) or len(names) < 2:
        raise InvalidRequestError("An allocation needs at least two assets with one name each.")
    covariance, shrinkage = shrunk_covariance(returns)
    if np.any(np.diag(covariance) <= 0):
        raise InsufficientDataError("One of the assets did not move, so its risk is unknown.")
    if method == "equal_weight":
        weights = equal_weights(len(names))
    elif method == "inverse_volatility":
        weights = inverse_volatility(covariance)
    elif method == "minimum_variance":
        weights = minimum_variance(covariance, ceiling=ceiling)
    elif method == "risk_parity":
        weights = risk_parity(covariance)
    elif method == "hierarchical":
        weights = hierarchical_risk_parity(covariance)
    else:
        weights = maximum_sharpe(returns.mean(axis=0), covariance, ceiling=ceiling)
    contributions = risk_contributions(weights, covariance)
    volatility = math.sqrt(float(weights @ covariance @ weights) * periods)
    alone = float(weights @ np.sqrt(np.diag(covariance))) * math.sqrt(periods)
    return {
        "method": method,
        "weights": {n: round(float(w), 6) for n, w in zip(names, weights, strict=True)},
        "risk_contributions": {n: round(float(c), 6) for n, c in zip(names, contributions, strict=True)},
        "annual_volatility": volatility,
        "diversification_ratio": alone / volatility if volatility > 0 else None,
        "effective_assets": float(1.0 / np.sum(weights**2)),
        "shrinkage": shrinkage,
        "observations": returns.shape[0],
        "caution": (
            "Expected returns come from the past sample and are very uncertain."
            if method == "maximum_sharpe"
            else "Weights assume that past volatility and correlation continue."
        ),
    }


# Sizing ---------------------------------------------------------------------------------------------------


def fixed_fractional_size(equity: float, risk_fraction: float, entry: float, stop: float, unit_value: float) -> float:
    """Quantity that loses ``risk_fraction`` of equity if the stop is hit. ``unit_value`` is money per price point."""
    distance = abs(entry - stop)
    if min(equity, risk_fraction, entry, unit_value) <= 0 or distance <= 0:
        raise InvalidRequestError("Sizing needs positive equity, risk, price, and a stop away from the entry.")
    return equity * risk_fraction / (distance * unit_value)


def volatility_target_size(
    equity: float, target_volatility: float, asset_volatility: float, price: float, unit_value: float
) -> float:
    """Quantity whose yearly swings are ``target_volatility`` of equity."""
    if min(equity, target_volatility, asset_volatility, price, unit_value) <= 0:
        raise InvalidRequestError("Volatility sizing needs positive inputs.")
    return equity * target_volatility / asset_volatility / (price * unit_value)


def kelly_fraction(win_rate: float, average_win: float, average_loss: float) -> float:
    """Growth-optimal share of equity to risk, zero when there is no edge. Traders use a small part of it."""
    if not 0 <= win_rate <= 1 or average_win <= 0 or average_loss <= 0:
        raise InvalidRequestError("Kelly needs a win rate and positive average win and loss.")
    ratio = average_win / average_loss
    return max(0.0, win_rate - (1.0 - win_rate) / ratio)


def round_down(quantity: float, step: float) -> float:
    """Largest tradable quantity that does not exceed ``quantity``."""
    if step <= 0:
        raise InvalidRequestError("The quantity step must be positive.")
    steps = math.floor(quantity / step + 1e-9)
    return round(steps * step, 10)
