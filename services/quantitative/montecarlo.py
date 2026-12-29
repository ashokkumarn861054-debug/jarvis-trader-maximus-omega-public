"""Simulated futures for risk questions. They show a range of outcomes under stated assumptions, not a forecast."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.stats import binom

from core.contracts.market import FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative.volatility import ewma_next_variance, ewma_variance

#: For moves sized for today's swings: the weight of the newest squared move in the estimate of the swings, and how much
#: of an unusual level is left one bar later. Measured on ten instruments, 0.90 to 0.97 give nearly the same ranges.
NEWEST, KEPT = 0.06, 0.95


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
    method: str = "filtered_bootstrap",
    block: int = 10,
    drift: float | None = None,
    seed: int = 7,
) -> FloatArray:
    """Matrix of cumulative growth factors, one row per path.

    ``filtered_bootstrap`` replays real returns sized for how much the price swings now. ``block_bootstrap`` replays
    runs of real returns as they were, whatever the market is like today. ``normal`` draws independent normal returns.
    ``drift`` replaces the average growth of the price for each bar; with 0 the average outcome is the present price, so
    no position in it has an edge.
    """
    if len(returns) < 60:
        raise InsufficientDataError("A simulation needs at least 60 past returns.")
    if not 1 <= horizon <= 2_600 or not 100 <= paths <= 20_000:
        raise InvalidRequestError("The horizon must be 1 to 2,600 bars and the number of paths 100 to 20,000.")
    rng = np.random.default_rng(seed)
    # Growth and not the average log return: a price whose log return is zero still gains half its variance.
    growth = float(np.log(np.mean(np.exp(returns))))
    if method == "filtered_bootstrap":
        return _sized_for_today(returns, horizon, paths, growth if drift is None else drift, rng)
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
        raise InvalidRequestError("The method must be 'filtered_bootstrap', 'block_bootstrap' or 'normal'.")
    if drift is not None:
        drawn = drawn - growth + drift
    return np.asarray(np.exp(np.cumsum(drawn, axis=1)), dtype=np.float64)


def _sized_for_today(
    returns: FloatArray, horizon: int, paths: int, drift: float, rng: np.random.Generator
) -> FloatArray:
    """Filtered historical simulation: past moves, each measured in the swings of its own day.

    A path starts with today's swings. A large move makes the next ones larger, and the swings drift back to normal.
    """
    moves = returns - np.mean(returns)
    usual = float(np.mean(moves**2))
    if usual <= 0:
        raise InsufficientDataError("The price did not move, so there is nothing to replay.")
    # A price that stood still for weeks must not turn its next ordinary move into a giant one.
    floor = usual * 0.05
    known = np.maximum(ewma_variance(moves, 1.0 - NEWEST), floor)
    # The first estimates rest on a handful of moves, so they are left out.
    units = (moves / np.sqrt(known))[min(30, len(moves) // 4) :]
    # Moves are a little larger than the estimate made before them. Without this the ranges would be too narrow.
    size = float(np.mean(units**2))
    variance = np.full(paths, max(ewma_next_variance(moves, 1.0 - NEWEST), floor))
    drawn = units[rng.integers(0, len(units), size=(paths, horizon))]
    for bar in range(horizon):
        drawn[:, bar] *= np.sqrt(variance)
        variance = (1.0 - KEPT) * usual / size + (KEPT - NEWEST) * variance + NEWEST / size * drawn[:, bar] ** 2
    growth = np.exp(np.cumsum(drawn, axis=1))
    # The average price is set exactly at every bar, because it depends on the swings along the paths.
    return np.asarray(growth / growth.mean(axis=0) * np.exp(drift * np.arange(1, horizon + 1)), dtype=np.float64)


def range_record(
    returns: FloatArray, horizon: int, *, method: str = "filtered_bootstrap", most: int = 250, seed: int = 7
) -> dict[str, Any]:
    """How often the range for 9 of 10 cases held on this price's own past.

    Each test uses only what was known at that time, and the tested periods do not overlap.
    """
    earliest, count = 250, len(returns)
    step = max(horizon, math.ceil((count - earliest) / most))
    # With a step of 7 days every test of Bitcoin would fall on the same weekday, and with 24 hours on the same hour.
    while math.gcd(step, 2 * 3 * 5 * 7) != 1:
        step += 1
    held = tests = 0
    for now in range(count - horizon, earliest - 1, -step):
        ends = simulate_paths(
            returns[max(0, now - 1_000) : now], horizon, paths=1_000, method=method, drift=0.0, seed=seed + now
        )[:, -1]
        low, high = np.quantile(ends, [0.05, 0.95])
        held += bool(low <= math.exp(float(np.sum(returns[now : now + horizon]))) <= high)
        tests += 1
    if tests < 20:
        verdict = "too_few"
    elif binom.cdf(held, tests, 0.9) < 0.05:
        verdict = "too_narrow"
    elif binom.sf(held - 1, tests, 0.9) < 0.05:
        verdict = "too_wide"
    else:
        verdict = "held"
    return {
        "promised": 0.9,
        "periods": tests,
        "held": held,
        "share": round(held / tests, 4) if tests else None,
        "verdict": verdict,
    }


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
    method: str = "filtered_bootstrap",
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
        {
            "filtered_bootstrap": "Past moves are replayed, sized for how much the price swings now. The swings drift "
            "back to their usual level.",
            "block_bootstrap": "Past returns are replayed in blocks, however calm or nervous the market is now.",
            "normal": "Returns are independent and normally distributed.",
        }[method],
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
