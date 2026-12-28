"""Tests that try to prove a back-test wrong: unseen data, other settings, higher costs, and plain luck."""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats

from core.contracts.market import CandleSeries, FloatArray
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.markets.calendars import TradingCalendar
from services.markets.instruments import Instrument
from services.quantitative.forecasting import walk_forward_folds
from services.quantitative.statistics import regress
from services.research.backtest import (
    BacktestConfig,
    BacktestResult,
    MarketContext,
    market_context,
    performance,
    run_backtest,
)
from services.research.strategies import Params, StrategyTemplate

_EULER = 0.5772156649015329


@dataclass(frozen=True)
class Search:
    """Settings tried on training data. ``best`` is the default when nothing traded often enough to be ranked."""

    best: dict[str, Any]
    best_sharpe: float | None
    tried: int
    sharpes: tuple[float, ...]
    #: One column of per-bar returns for each combination.
    returns: np.ndarray


class Trial:
    """One strategy on one series. Keeps the per-bar market facts so that repeated runs are quick."""

    def __init__(
        self,
        series: CandleSeries,
        instrument: Instrument,
        template: StrategyTemplate,
        config: BacktestConfig | None = None,
        context: MarketContext | None = None,
    ) -> None:
        self.series, self.instrument, self.template = series, instrument, template
        self.config = config or BacktestConfig()
        self.context = context or market_context(series, instrument.calendar)

    def run(
        self, params: Params | None, start: int, stop: int, *, config: BacktestConfig | None = None,
        capital: float | None = None,
    ) -> BacktestResult:  # fmt: skip
        return run_backtest(
            self.series, self.instrument, self.template, params, config or self.config,
            first_bar=start, last_bar=stop, context=self.context, capital=capital,
        )  # fmt: skip

    def search(
        self, start: int, stop: int, *, minimum_trades: int = 10, limit: int = 60, fixed: Params | None = None
    ) -> Search:
        """Try the listed settings on one stretch of history and keep the best yearly Sharpe ratio."""
        scores, columns, best, best_score = [], [], None, -math.inf
        for combination in self._grid(limit, fixed):
            result = self.run(combination, start, stop)
            returns = result.returns
            spread = float(np.std(returns, ddof=1))
            score = float(np.mean(returns)) / spread * math.sqrt(result.periods_per_year) if spread > 1e-12 else 0.0
            scores.append(score)
            columns.append(returns)
            if len(result.trades) >= minimum_trades and score > best_score:
                best, best_score = combination, score
        return Search(
            best or self.template.settings(fixed), best_score if best else None, len(scores), tuple(scores),
            np.column_stack(columns),
        )  # fmt: skip

    def _grid(self, limit: int, fixed: Params | None) -> list[dict[str, Any]]:
        if not self.template.text_settings:
            return self.template.grid(limit)
        # A custom rule has text that the grid does not know, so only its numbers are varied.
        base = self.template.settings(fixed)
        choices = [[(p.name, v) for v in p.choices] for p in self.template.parameters]
        return [{**base, **dict(combo)} for combo in itertools.product(*choices)][:limit]


# Unseen data ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class WalkForward:
    folds: tuple[dict[str, Any], ...]
    returns: FloatArray
    metrics: dict[str, Any]
    #: Out-of-sample Sharpe ratio as a share of the in-sample one. Well below 1 means the tuning did not carry over.
    efficiency: float | None
    profitable_folds: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "folds": list(self.folds),
            "metrics": self.metrics,
            "efficiency": self.efficiency,
            "profitable_folds": self.profitable_folds,
            "total_folds": len(self.folds),
        }


def walk_forward(trial: Trial, *, folds: int = 4, limit: int = 40, fixed: Params | None = None) -> WalkForward:
    """Tune on the past, trade the next stretch with those settings, move forward, and repeat.

    Every bar in the joined result was unseen when its settings were chosen.
    """
    series, warmup = trial.series, trial.template.warmup
    minimum = max(warmup + 120, int(len(series) * 0.4))
    splits = walk_forward_folds(len(series), folds=folds, minimum_train=minimum)
    capital = trial.config.initial_capital
    curve, rows, trades = [np.array([capital])], [], []
    trained: list[float] = []
    for split in splits:
        found = trial.search(warmup, split.train[1], limit=limit, fixed=fixed)
        result = trial.run(found.best, split.test[0], split.test[1], capital=float(curve[-1][-1]))
        measured = result.metrics()
        curve.append(result.equity[1:])
        trades += [t.net for t in result.trades]
        trained.append(found.best_sharpe if found.best_sharpe is not None else 0.0)
        candles = series.candles
        rows.append(
            {
                "trained_until": candles[split.train[1] - 1].timestamp.isoformat(),
                "test_start": candles[split.test[0]].timestamp.isoformat(),
                "test_end": candles[split.test[1] - 1].timestamp.isoformat(),
                "settings": found.best,
                "training_sharpe": round(trained[-1], 3),
                "test_sharpe": measured["sharpe_ratio"],
                "test_return_pct": measured["return_pct"],
                "test_max_drawdown_pct": measured["max_drawdown_pct"],
                "test_trades": measured["total_trades"],
            }
        )
    equity = np.concatenate(curve)
    summary = performance(equity, trades, trial.instrument.calendar.periods_per_year(series.timeframe))
    average = float(np.mean(trained))
    efficiency = round(float(np.mean([r["test_sharpe"] for r in rows])) / average, 3) if average > 0.05 else None
    return WalkForward(
        tuple(rows), np.diff(equity) / equity[:-1], summary, efficiency, sum(r["test_return_pct"] > 0 for r in rows)
    )


# Luck -----------------------------------------------------------------------------------------------------


def probabilistic_sharpe(returns: FloatArray, benchmark: float = 0.0) -> float:
    """Chance that the true per-bar Sharpe ratio is above ``benchmark``, allowing for skew and fat tails."""
    count, spread = len(returns), float(np.std(returns, ddof=1)) if len(returns) > 2 else 0.0
    if count < 30 or spread <= 1e-12:
        return 0.5
    shape = float(stats.skew(returns)), float(stats.kurtosis(returns, fisher=False))
    return sharpe_probability(float(np.mean(returns)) / spread, benchmark, count, *shape)


def sharpe_probability(ratio: float, benchmark: float, count: int, skew: float, kurtosis: float) -> float:
    variance = 1.0 - skew * ratio + (kurtosis - 1.0) / 4.0 * ratio**2
    if variance <= 0:
        return 0.5
    return float(stats.norm.cdf((ratio - benchmark) * math.sqrt(count - 1) / math.sqrt(variance)))


def luckiest_sharpe(spread: float, tried: int) -> float:
    """The Sharpe ratio to expect from the best of ``tried`` worthless settings whose ratios vary by ``spread``."""
    common, rare = stats.norm.ppf(1.0 - 1.0 / tried), stats.norm.ppf(1.0 - 1.0 / (tried * math.e))
    return spread * float((1.0 - _EULER) * common + _EULER * rare)


def deflated_sharpe(returns: FloatArray, trial_sharpes: Sequence[float], periods_per_year: float) -> dict[str, Any]:
    """The same chance after allowing for how many settings were tried.

    The best of many worthless settings looks good by luck. The benchmark is raised to the Sharpe ratio that luck alone
    would be expected to give the best of them (Bailey and Lopez de Prado, 2014). ``trial_sharpes`` are yearly.
    """
    tried = max(1, len(trial_sharpes))
    per_bar = np.asarray(trial_sharpes, dtype=np.float64) / math.sqrt(periods_per_year)
    expected = luckiest_sharpe(float(np.std(per_bar, ddof=1)), tried) if tried > 1 else 0.0
    return {
        "settings_tried": tried,
        "sharpe_expected_from_luck": round(expected * math.sqrt(periods_per_year), 3),
        "probability_of_skill": round(probabilistic_sharpe(returns, expected), 4),
    }


def probability_of_overfitting(returns: np.ndarray, blocks: int = 10) -> dict[str, Any]:
    """How often the best settings on one half of history end up below the middle of the pack on the other half.

    Combinatorially symmetric cross-validation (Bailey and others, 2017). ``returns`` has one column per setting. A
    value near 0.5 means that choosing settings by past results is no better than drawing them at random.
    """
    rows, count = returns.shape
    if count < 2:
        raise InvalidRequestError("Overfitting can only be measured when at least two settings were tried.")
    if blocks % 2 or rows < blocks * 10:
        raise InsufficientDataError(f"Splitting into {blocks} blocks needs at least {blocks * 10} bars.")
    size = rows // blocks
    pieces = returns[: size * blocks].reshape(blocks, size, count)
    sums, squares = pieces.sum(axis=1), (pieces**2).sum(axis=1)

    def ratio(chosen: np.ndarray) -> FloatArray:
        n = size * len(chosen)
        mean = sums[chosen].sum(axis=0) / n
        variance = np.maximum(squares[chosen].sum(axis=0) / n - mean**2, 0.0)
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(variance > 1e-18, mean / np.sqrt(variance), 0.0)

    below, lost, every = 0, 0, 0
    everything = np.arange(blocks)
    for half in itertools.combinations(range(blocks), blocks // 2):
        inside = np.array(half)
        outside = np.setdiff1d(everything, inside)
        best = int(np.argmax(ratio(inside)))
        later = ratio(outside)
        rank = float(np.sum(later < later[best]) + 0.5 * (np.sum(later == later[best]) + 1)) / (count + 1)
        below += int(rank <= 0.5)
        lost += int(later[best] < 0)
        every += 1
    return {
        "probability_of_overfitting": round(below / every, 4),
        "chance_best_setting_later_loses": round(lost / every, 4),
        "splits": every,
        "settings": count,
    }


def random_timing_test(
    result: BacktestResult, series: CandleSeries, *, samples: int = 2_000, seed: int = 7
) -> dict[str, Any]:
    """Whether the entry moments beat random moments with the same directions and holding times.

    Costs, stops, and position sizes are left out, so this looks at the timing alone.
    """
    if len(result.trades) < 10:
        raise InsufficientDataError("Comparing with random timing needs at least 10 trades.")
    # One more "open" lets a trade that ended inside the last bar be measured to that bar's close.
    opens = np.append(series.opens, series.closes[-1])
    entries = np.array([t.entry_bar for t in result.trades])
    # A trade that was stopped inside a bar is measured to the next open. Stopping at its own open would leave out the
    # very move that ended it and make every strategy look clever.
    ends = np.array([t.exit_bar + (0 if t.left_at_open else 1) for t in result.trades])
    lengths = np.maximum(1, ends - entries)
    sides = np.array([t.side for t in result.trades], dtype=np.float64)
    actual = float(np.mean(sides * (opens[entries + lengths] / opens[entries] - 1.0)))
    rng = np.random.default_rng(seed)
    room = result.last_bar - result.first_bar - lengths
    if np.any(room < 2):
        raise InsufficientDataError("The trades are too long for the period to be compared with random timing.")
    starts = result.first_bar + np.floor(rng.random((samples, len(entries))) * room).astype(np.int64)
    random = np.mean(sides * (opens[starts + lengths] / opens[starts] - 1.0), axis=1)
    return {
        "average_move_pct": round(100.0 * actual, 4),
        "random_average_move_pct": round(100.0 * float(np.mean(random)), 4),
        "p_value": round((1 + int(np.sum(random >= actual))) / (samples + 1), 4),
        "samples": samples,
    }


def compare_with_market(result: BacktestResult) -> dict[str, Any]:
    """Return left after allowing for the market's own moves, with errors that tolerate autocorrelation."""
    closes = result.closes
    market = np.diff(closes) / closes[:-1]
    mine = result.returns
    if len(mine) < 60 or float(np.std(mine)) <= 1e-12 or float(np.std(market)) <= 1e-12:
        raise InsufficientDataError("Comparing with the market needs at least 60 bars with trades in them.")
    fit = regress(mine, market[:, None], robust_lags=5)
    return {
        "yearly_alpha_pct": round(100.0 * fit.coefficients[0] * result.periods_per_year, 3),
        "alpha_p_value": round(fit.p_values[0], 4),
        "beta": round(fit.coefficients[1], 4),
        "r_squared": round(fit.r_squared, 4),
    }


# Other settings and costs ---------------------------------------------------------------------------------


def sensitivity(trial: Trial, params: Params, start: int, stop: int) -> dict[str, Any]:
    """Change one setting at a time. A real effect should survive small changes."""
    rows = []
    for parameter in trial.template.parameters:
        for value in parameter.choices:
            if parameter.check(value) == params.get(parameter.name):
                continue
            changed = {**params, parameter.name: value}
            if "fast" in changed and "slow" in changed and changed["fast"] >= changed["slow"]:
                continue
            measured = trial.run(changed, start, stop).metrics()
            rows.append(
                {
                    "setting": parameter.name,
                    "value": value,
                    "return_pct": measured["return_pct"],
                    "sharpe_ratio": measured["sharpe_ratio"],
                    "trades": measured["total_trades"],
                }
            )
    profitable = sum(r["return_pct"] > 0 for r in rows)
    return {
        "variations": rows,
        "profitable_share": round(profitable / len(rows), 3) if rows else None,
        "stable": bool(rows) and profitable / len(rows) >= 0.6,
    }


def cost_sensitivity(
    trial: Trial, params: Params, start: int, stop: int, multiples: Sequence[float] = (0.0, 1.0, 2.0, 3.0)
) -> dict[str, Any]:
    """The same trades with cheaper and dearer execution, and the cost at which the profit is gone."""
    rows = []
    for multiple in multiples:
        config = BacktestConfig(**{**trial.config.as_dict(), "cost_multiple": multiple})
        measured = trial.run(params, start, stop, config=config).metrics()
        rows.append(
            {
                "cost_multiple": multiple,
                "return_pct": measured["return_pct"],
                "sharpe_ratio": measured["sharpe_ratio"],
                "max_drawdown_pct": measured["max_drawdown_pct"],
            }
        )
    limit: float | None = None
    for before, after in itertools.pairwise(rows):
        if before["return_pct"] > 0 >= after["return_pct"]:
            share = before["return_pct"] / (before["return_pct"] - after["return_pct"])
            limit = before["cost_multiple"] + share * (after["cost_multiple"] - before["cost_multiple"])
            break
    return {
        "runs": rows,
        "break_even_cost_multiple": round(limit, 2) if limit is not None else None,
        "profitable_at_double_cost": next((r["return_pct"] > 0 for r in rows if r["cost_multiple"] == 2.0), None),
    }


# Looking ahead --------------------------------------------------------------------------------------------


def audit_look_ahead(
    compute: Callable[[CandleSeries], Mapping[str, np.ndarray]],
    series: CandleSeries,
    *,
    cuts: int = 6,
    earliest: int = 80,
) -> dict[str, Any]:
    """Recompute with the future removed. Any value that changes was using information from later bars.

    ``compute`` returns named arrays aligned with the bars. This works on any strategy, indicator, or feature.
    """
    if len(series) < earliest + cuts:
        raise InsufficientDataError(f"The look-ahead check needs at least {earliest + cuts} bars.")
    full = compute(series)
    problems: list[dict[str, Any]] = []
    points = np.unique(np.linspace(earliest, len(series) - 1, cuts).astype(int))
    for cut in points:
        partial = compute(series.head(int(cut)))
        for name, values in partial.items():
            wanted = np.asarray(full[name][:cut])
            seen = np.asarray(values)
            if len(seen) != cut:
                problems.append({"value": name, "bars_known": int(cut), "problem": "length differs"})
                continue
            if wanted.dtype.kind == "f":
                same = np.isclose(wanted, seen, rtol=1e-9, atol=1e-12, equal_nan=True)
            else:
                same = wanted == seen
            if not np.all(same):
                first = int(np.flatnonzero(~same)[0])
                problems.append(
                    {"value": name, "bars_known": int(cut), "problem": "changed later", "first_changed_bar": first}
                )
    return {"passed": not problems, "cut_points": [int(p) for p in points], "problems": problems}


def audit_strategy(
    template: StrategyTemplate, params: Params, series: CandleSeries, calendar: TradingCalendar, *, cuts: int = 6
) -> dict[str, Any]:
    """The look-ahead check for a strategy's direction, stop, and target."""

    def compute(part: CandleSeries) -> dict[str, np.ndarray]:
        signals = template.run(part, params, calendar)
        # A bar without a position has no meaningful stop.
        wanted = signals.direction != 0
        out = {"direction": signals.direction, "stop": np.where(wanted, signals.stop_distance, np.nan)}
        if signals.target_distance is not None:
            out["target"] = np.where(wanted, signals.target_distance, np.nan)
        return out

    return audit_look_ahead(
        compute, series, cuts=cuts, earliest=min(template.warmup + 20, max(30, len(series) - cuts - 1))
    )
