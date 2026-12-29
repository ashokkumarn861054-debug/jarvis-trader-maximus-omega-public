"""Simulated futures for risk questions. They show a range of outcomes under stated assumptions, not a forecast."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from core.contracts.market import FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError


@dataclass(frozen=True)
class PathSummary:
    method: str
    paths: int
    horizon: int
    percentiles: dict[str, float]
    probability_of_loss: float
    expected_return: float
    worst_drawdown_95: float
    assumptions: tuple[str, ...]
    fan: dict[str, list[float]]

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "assumptions": list(self.assumptions)}


def simulate_paths(
    returns: FloatArray,
    horizon: int,
    *,
    paths: int = 2_000,
    method: str = "block_bootstrap",
    block: int = 10,
    drift: float | None = None,
    seed: int = 7,
) -> FloatArray:
    """Matrix of cumulative growth factors, one row per path.

    ``block_bootstrap`` replays runs of real returns, so fat tails and short-term clustering are kept. ``normal`` draws
    independent normal returns. ``drift`` replaces the average growth of the price for each bar; with 0 the average
    outcome is the present price, so no position in it has an edge.
    """
    if len(returns) < 60:
        raise InsufficientDataError("A simulation needs at least 60 past returns.")
    if not 1 <= horizon <= 2_600 or not 100 <= paths <= 20_000:
        raise InvalidRequestError("The horizon must be 1 to 2,600 bars and the number of paths 100 to 20,000.")
    rng = np.random.default_rng(seed)
    # Growth and not the average log return: a price whose log return is zero still gains half its variance.
    growth = float(np.log(np.mean(np.exp(returns))))
    if method == "normal":
        average, spread = float(np.mean(returns)), float(np.std(returns, ddof=1))
        growth = average + spread**2 / 2
        drawn = rng.normal(average, spread, size=(paths, horizon))
    elif method == "block_bootstrap":
        size = min(block, len(returns) // 4)
        pieces = math.ceil(horizon / size)
        starts = rng.integers(0, len(returns) - size + 1, size=(paths, pieces))
        index = (starts[:, :, None] + np.arange(size)[None, None, :]).reshape(paths, -1)[:, :horizon]
        drawn = returns[index]
    else:
        raise InvalidRequestError("The method must be 'block_bootstrap' or 'normal'.")
    if drift is not None:
        drawn = drawn - growth + drift
    return np.asarray(np.exp(np.cumsum(drawn, axis=1)), dtype=np.float64)


def path_drawdowns(growth: FloatArray) -> FloatArray:
    """Deepest drawdown of each path, starting from 1."""
    start = np.ones((growth.shape[0], 1))
    full = np.concatenate([start, growth], axis=1)
    return np.asarray((1.0 - full / np.maximum.accumulate(full, axis=1)).max(axis=1), dtype=np.float64)


def simulate_summary(
    returns: FloatArray,
    horizon: int,
    *,
    paths: int = 2_000,
    method: str = "block_bootstrap",
    zero_drift: bool = True,
    seed: int = 7,
) -> PathSummary:
    """Range of outcomes after ``horizon`` bars.

    The average past return is removed by default. It is far too uncertain to project, and leaving it in makes any
    asset that went up look safe.
    """
    growth = simulate_paths(returns, horizon, paths=paths, method=method, drift=0.0 if zero_drift else None, seed=seed)
    final = growth[:, -1] - 1.0
    marks = np.unique(np.linspace(0, horizon - 1, min(horizon, 60)).astype(int))
    quantiles = {"5": 0.05, "25": 0.25, "50": 0.50, "75": 0.75, "95": 0.95}
    assumptions = [
        "Past returns are replayed in blocks."
        if method == "block_bootstrap"
        else "Returns are independent and normally distributed.",
        "The price has no trend: it is the same on average at the end."
        if zero_drift
        else "The average past return continues, which is a strong assumption.",
        "The future is drawn from the same conditions as the sample.",
    ]
    return PathSummary(
        method=method,
        paths=paths,
        horizon=horizon,
        percentiles={k: float(np.quantile(final, q)) for k, q in quantiles.items()},
        probability_of_loss=float(np.mean(final < 0)),
        expected_return=float(np.mean(final)),
        worst_drawdown_95=float(np.quantile(path_drawdowns(growth), 0.95)),
        assumptions=tuple(assumptions),
        fan={
            "bar": [int(m) + 1 for m in marks],
            **{k: [round(float(v), 6) for v in np.quantile(growth[:, marks], q, axis=0)] for k, q in quantiles.items()},
        },
    )


def resample_trades(
    results: Sequence[float], *, samples: int = 2_000, ruin_level: float = 0.5, seed: int = 7
) -> dict[str, Any]:
    """What a set of trade results (as fractions of equity) could have looked like in another order.

    Each sample draws the same number of trades with replacement and compounds them.
    """
    values = np.asarray(results, dtype=np.float64)
    if len(values) < 20:
        raise InsufficientDataError("Resampling needs at least 20 trades; fewer say almost nothing.")
    if np.any(values <= -1.0):
        raise InvalidRequestError("A trade cannot lose more than the whole account.")
    rng = np.random.default_rng(seed)
    drawn = values[rng.integers(0, len(values), size=(samples, len(values)))]
    growth = np.asarray(np.cumprod(1.0 + drawn, axis=1), dtype=np.float64)
    falls = path_drawdowns(growth)
    final = growth[:, -1] - 1.0
    return {
        "samples": samples,
        "trades": len(values),
        "return_percentiles": {k: float(np.quantile(final, q)) for k, q in (("5", 0.05), ("50", 0.5), ("95", 0.95))},
        "drawdown_percentiles": {k: float(np.quantile(falls, q)) for k, q in (("50", 0.5), ("95", 0.95), ("99", 0.99))},
        "probability_of_loss": float(np.mean(final < 0)),
        "ruin_level": ruin_level,
        "probability_of_ruin": float(np.mean(falls >= ruin_level)),
    }


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    #: Price change by market class, as a fraction.
    shocks: dict[str, float]


#: Round-number shocks for comparing portfolios. They are illustrations, not replays of dated events.
SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        "equity_crash",
        "Shares fall hard and money moves to gold and bonds.",
        {"stocks": -0.20, "indices": -0.20, "etfs": -0.18, "crypto": -0.35, "commodities": -0.05, "forex": -0.02},
    ),
    Scenario(
        "rate_shock",
        "Interest rates jump, hurting shares and long bonds.",
        {"stocks": -0.10, "indices": -0.10, "etfs": -0.09, "crypto": -0.20, "commodities": -0.04, "forex": 0.03},
    ),
    Scenario(
        "crypto_collapse",
        "A failure inside crypto with little spread to other markets.",
        {"stocks": -0.03, "indices": -0.03, "etfs": -0.02, "crypto": -0.50, "commodities": 0.0, "forex": 0.0},
    ),
    Scenario(
        "commodity_spike",
        "Energy and metals jump.",
        {"stocks": -0.06, "indices": -0.06, "etfs": -0.05, "crypto": -0.05, "commodities": 0.25, "forex": -0.02},
    ),
    Scenario(
        "relief_rally",
        "Everything risky rises. It hurts short positions.",
        {"stocks": 0.10, "indices": 0.10, "etfs": 0.09, "crypto": 0.25, "commodities": 0.05, "forex": 0.01},
    ),
)
