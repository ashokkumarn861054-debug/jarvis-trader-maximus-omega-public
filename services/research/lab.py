"""The strategy laboratory: runs a full evaluation, says plainly what it shows, and keeps a repeatable record."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import func, select

from core.configuration.settings import APP_VERSION
from core.contracts.market import CandleSeries, Timeframe
from core.exceptions import ApexError, InsufficientDataError, InvalidRequestError, NotFoundError
from infrastructure.database.models import ExperimentRecord, StrategyVersionRecord
from infrastructure.database.session import DatabaseManager
from services.execution.costs import holding_rates
from services.market_data.service import MarketDataService
from services.markets.instruments import Instrument
from services.quantitative.montecarlo import resample_trades
from services.quantitative.regimes import Regime
from services.research.backtest import (
    MINIMUM_TRADES,
    BacktestConfig,
    BacktestResult,
    buy_and_hold,
    by_regime,
)
from services.research.portfolio_lab import backtest_pair, backtest_portfolio
from services.research.records import (
    data_fingerprint,
    earlier_looks,
    fingerprint,
    keep_prices,
    note_look,
    settings_mark,
    stored_prices,
)
from services.research.strategies import TEMPLATES, StrategyTemplate, get_template
from services.research.trials import StrategyTrials, supports
from services.research.validation import (
    Trial,
    audit_strategy,
    compare_with_market,
    cost_sensitivity,
    deflated_sharpe,
    probabilistic_sharpe,
    probability_of_overfitting,
    random_timing_test,
    sensitivity,
    settings_map,
    walk_forward,
)

DISCLAIMER = (
    "A back-test shows what a set of rules would have done on past prices under the assumptions listed here. "
    "It does not predict future results."
)
_ENGINE_FILES = (
    "backtest.py", "validation.py", "portfolio_lab.py", "../execution/fills.py", "../execution/costs.py",
)  # fmt: skip
#: The way of a strategy. Nobody can set "ready": a passed paper trial does.
STAGES = ("draft", "tested", "paper", "ready", "retired")
#: After this many different settings were judged on the same bars, those bars are not unseen any more.
FRESH_TESTS = 5


@dataclass(frozen=True)
class Look:
    """One set of settings that was judged on unseen bars."""

    strategy: str
    settings: Mapping[str, Any]
    first_bar: int
    sharpe: float


@dataclass(frozen=True)
class LabRequest:
    instrument: str
    timeframe: str = "D1"
    strategy: str = "ema_crossover"
    params: Mapping[str, Any] | None = None
    bars: int = 1500
    tune: bool = True
    in_sample_ratio: float = 0.7
    folds: int = 4
    seed: int = 7
    simulated: bool = False
    config: BacktestConfig = field(default_factory=BacktestConfig)

    def __post_init__(self) -> None:
        if not 200 <= self.bars <= 10_000:
            raise InvalidRequestError("Use between 200 and 10,000 bars.")
        if not 0.5 <= self.in_sample_ratio <= 0.9 or not 2 <= self.folds <= 10:
            raise InvalidRequestError("Keep 10% to 50% of the data unseen and use 2 to 10 walk-forward periods.")


def engine_fingerprint() -> str:
    """Changes when the simulation code changes."""
    here = Path(__file__).parent
    digest = hashlib.sha256()
    for name in _ENGINE_FILES:
        digest.update((here / name).read_bytes())
    return digest.hexdigest()[:16]


def _attempt(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run an optional check. If the data is not enough for it, say so instead of failing the whole report."""
    try:
        return call()
    except ApexError as exc:
        return {"not_available": str(exc)}


def _thin(result: BacktestResult, series: CandleSeries, points: int = 400) -> list[dict[str, Any]]:
    """The account curve with at most ``points`` values, for a chart. The lowest and last values are always kept."""
    equity = result.equity[1:]
    keep = set(np.linspace(0, len(equity) - 1, min(points, len(equity))).astype(int).tolist())
    keep.add(int(np.argmin(equity)))
    offset = result.first_bar
    return [
        {"time": series.candles[offset + i].timestamp.isoformat(), "equity": round(float(equity[i]), 2)}
        for i in sorted(keep)
    ]


# Evaluation -----------------------------------------------------------------------------------------------


def unseen_from(count: int, warmup: int, in_sample_ratio: float) -> int:
    """The first bar that is kept away from every search for settings."""
    return max(warmup + 60, int(count * in_sample_ratio))


def evaluate_strategy(
    series: CandleSeries,
    instrument: Instrument,
    template: StrategyTemplate,
    params: Mapping[str, Any] | None = None,
    config: BacktestConfig | None = None,
    *,
    tune: bool = True,
    in_sample_ratio: float = 0.7,
    folds: int = 4,
    seed: int = 7,
    earlier: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Search on the oldest part, confirm on the next, judge on the rest, and try to break the result in several ways.

    ``earlier`` holds the settings that were already judged on the same unseen bars, with the Sharpe ratio each showed.
    """
    settings = config or BacktestConfig()
    count, warmup = len(series), template.warmup
    split = unseen_from(count, warmup, in_sample_ratio)
    if count - split < 40:
        raise InsufficientDataError(
            f"{template.name} needs at least {warmup + 100} bars here so that some can be kept unseen; "
            f"{count} are available."
        )
    trial = Trial(series, instrument, template, settings)
    choice = trial.choose(warmup, split, fixed=params) if tune else None
    search = choice.search if choice is not None else None
    chosen = choice.settings if choice is not None else template.settings(params)
    cut = choice.validation_from if choice is not None else None
    before, after = trial.run(chosen, warmup, split), trial.run(chosen, split, count)
    trained = trial.run(chosen, warmup, cut) if cut is not None else before
    everything = trial.run(chosen, warmup, count)
    mark = settings_mark(template.id, chosen)
    unseen = after.metrics()
    results = [t.return_on_equity for t in everything.trades]
    filtered = BacktestConfig(**{**settings.as_dict(), "regime_filter": True})
    report: dict[str, Any] = {
        "settings": chosen,
        "tuned": search is not None and search.best_sharpe is not None,
        "parts": _parts(series, warmup, cut, split, tuned=tune),
        "training": trained.metrics() if cut is not None else None,
        "validation": trial.run(chosen, cut, split).metrics() if cut is not None else None,
        "finalists": list(choice.finalists) if choice is not None else [],
        "in_sample": before.metrics(),
        "out_of_sample": unseen,
        "walk_forward": _attempt(lambda: walk_forward(trial, folds=folds, fixed=params).as_dict()) if tune else None,
        "benchmark": buy_and_hold(after, instrument, settings),
        "market_comparison": _attempt(lambda: compare_with_market(after)),
        "regimes": by_regime(everything),
        "regime_filter": _attempt(lambda: _filter_effect(trial, chosen, split, count, filtered, unseen))
        if template.regimes else None,
        "sensitivity": _attempt(lambda: sensitivity(trial, chosen, warmup, count)),
        "settings_map": _attempt(lambda: settings_map(trial, chosen, warmup, split)),
        "costs": _attempt(lambda: cost_sensitivity(trial, chosen, split, count)),
        "luck": {
            "probability_of_skill_unseen": round(probabilistic_sharpe(after.returns), 4),
            "same_unseen_data": _reuse(after, unseen["sharpe_ratio"], mark, earlier or {}),
            "tuning": deflated_sharpe(trained.returns, search.sharpes, trained.periods_per_year) if search else None,
            "overfitting": _attempt(lambda: probability_of_overfitting(search.returns)) if search else None,
            "timing": _attempt(lambda: random_timing_test(after, series, seed=seed)),
        },
        "trade_order": _attempt(lambda: resample_trades(results, seed=seed)),
        "look_ahead": _attempt(lambda: audit_strategy(template, chosen, series, instrument.calendar)),
        "equity_curve": _thin(everything, series),
        "split_at": series.candles[split].timestamp.isoformat(),
        "trades": [t.as_dict() for t in everything.trades[-300:]],
        "skipped_entries": everything.skipped,
        "bars_with_stop_and_target": everything.ambiguous_bars,
    }  # fmt: skip
    report["checks"], report["verdict"] = _judge(series, report, None if after.trades else _no_trade(instrument, after))
    report["disclosure"] = _disclose(series, instrument, template, settings, trial, everything, split)
    return report


def _no_trade(instrument: Instrument, *results: BacktestResult) -> str:
    """Why nothing was traded. For a future it is often the size of one contract."""
    says = "No trade was made on the unseen data, so this says nothing about the strategy."
    if len(results) > 1:
        says = "No strategy made a trade on the unseen data, so this says nothing about them."
    skipped: Counter[str] = sum((Counter(r.skipped) for r in results), Counter())
    limits: Counter[str] = sum((Counter(r.too_small_for) for r in results), Counter())
    if limits:
        least = float(results[0].closes[-1]) * instrument.contract_size * instrument.min_quantity
        reasons = {
            "money": "more than this starting money can buy. Start with more.",
            "risk": "and its stop would risk more than you allow for one trade. Allow more, or start with more.",
            "volume": "too large a share of what is traded in a day.",
        }
        reason = reasons[limits.most_common(1)[0][0]]
        return f"{says} The smallest order is worth about {least:,.0f} {instrument.quote_currency}, {reason}"
    if skipped["short_not_allowed"]:
        return f"{says} The signals were short sales, which are not possible here."
    if skipped["unsuitable_regime"]:
        return f"{says} The signals came in market states that it stays out of."
    return f"{says} There was no signal in this time."


def _parts(series: CandleSeries, warmup: int, cut: int | None, split: int, *, tuned: bool) -> list[dict[str, Any]]:
    """Which bars were used for what. No bar is in two parts."""
    if not tuned:
        ends = [("earlier", warmup, split), ("unseen", split, len(series))]
    elif cut is None:
        ends = [("training", warmup, split), ("unseen", split, len(series))]
    else:
        ends = [("training", warmup, cut), ("validation", cut, split), ("unseen", split, len(series))]
    return [
        {
            "part": name, "bars": stop - start, "from": series.candles[start].timestamp.isoformat(),
            "to": series.candles[stop - 1].timestamp.isoformat(),
        }
        for name, start, stop in ends
    ]  # fmt: skip


def _reuse(after: BacktestResult, sharpe: float, mark: str, earlier: Mapping[str, float]) -> dict[str, Any]:
    """The chance of skill after allowing for every other setting that was judged on these bars before."""
    others = [value for key, value in earlier.items() if key != mark]
    luck = deflated_sharpe(after.returns, [*others, sharpe], after.periods_per_year)
    return {
        "other_settings_before": len(others),
        "sharpe_expected_from_luck": luck["sharpe_expected_from_luck"],
        "probability_of_skill": luck["probability_of_skill"],
        "still_unseen": len(others) < FRESH_TESTS,
    }


def _filter_effect(
    trial: Trial, params: Mapping[str, Any], split: int, count: int, filtered: BacktestConfig, plain: dict[str, Any]
) -> dict[str, Any]:
    """Whether staying out of unsuitable market conditions helped on data that was not used for tuning."""
    with_filter = trial.run(params, split, count, config=filtered).metrics()
    return {
        "suitable_regimes": sorted(r.value for r in trial.template.regimes),
        "sharpe_without_filter": plain["sharpe_ratio"],
        "sharpe_with_filter": with_filter["sharpe_ratio"],
        "return_with_filter_pct": with_filter["return_pct"],
        "trades_with_filter": with_filter["total_trades"],
        "helped": with_filter["total_trades"] >= 10 and with_filter["sharpe_ratio"] > plain["sharpe_ratio"],
    }


def _judge(
    series: CandleSeries, report: dict[str, Any], no_trade: str | None
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Turn the numbers into a list of passed and failed checks and one plain sentence."""
    unseen, luck = report["out_of_sample"], report["luck"]
    forward, costs = report["walk_forward"] or {}, report["costs"]
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool | None, detail: str) -> None:
        checks.append({"check": name, "passed": passed, "detail": detail})

    check("real_data", series.is_real, "Prices came from a real source." if series.is_real else "Prices are simulated.")
    audit = report["look_ahead"].get("passed")
    check(
        "no_look_ahead", audit, "Signals did not change when later bars were removed." if audit else "See look_ahead."
    )
    check(
        "profit_on_unseen_data", unseen["return_pct"] > 0,
        f"{unseen['return_pct']:+.2f}% after costs on data that was not used for tuning.",
    )  # fmt: skip
    check(
        "enough_trades",
        unseen["enough_trades"],
        f"{unseen['total_trades']} unseen trades; {MINIMUM_TRADES} are needed.",
    )
    reuse = luck["same_unseen_data"]
    skill, others = reuse["probability_of_skill"], reuse["other_settings_before"]
    allowing = f", allowing for {others} other settings judged on the same bars" if others else ""
    check(
        "unlikely_to_be_luck", skill >= 0.95,
        f"{skill:.0%} probability that the unseen result is better than {'luck' if others else 'zero'}{allowing}.",
    )  # fmt: skip
    check(
        "unseen_data_is_fresh", reuse["still_unseen"],
        "Nothing else was judged on these bars before." if not others
        else f"{others} other settings were judged on these bars before."
        + ("" if reuse["still_unseen"] else " They are not unseen any more. Only new prices can judge it now."),
    )  # fmt: skip
    if report["validation"] is not None:
        confirmed = report["validation"]
        check(
            "validation_agrees", confirmed["return_pct"] > 0,
            f"{confirmed['return_pct']:+.2f}% on the part between the search and the unseen data.",
        )  # fmt: skip
    if "metrics" in forward:
        share = forward["profitable_folds"] / forward["total_folds"]
        good = share > 0.5 and forward["metrics"]["return_pct"] > 0
        check(
            "walk_forward", good, f"{forward['profitable_folds']} of {forward['total_folds']} later periods made money."
        )
    overfit = (luck["overfitting"] or {}).get("probability_of_overfitting")
    if overfit is not None:
        check("tuning_carries_over", overfit < 0.5, f"{overfit:.0%} probability that the tuning picked noise.")
    if "p_value" in luck["timing"]:
        value = luck["timing"]["p_value"]
        check("better_than_random_timing", value < 0.05, f"Random entries did as well {value:.0%} of the time.")
    if "runs" in costs:
        double = costs["profitable_at_double_cost"]
        check(
            "survives_double_costs",
            double,
            "Still profitable with twice the costs." if double else "Loses at twice the costs.",
        )
    if report["sensitivity"].get("profitable_share") is not None:
        share = report["sensitivity"]["profitable_share"]
        check("other_settings_work", report["sensitivity"]["stable"], f"{share:.0%} of nearby settings made money.")
    market = report["benchmark"]["sharpe_ratio"]
    check(
        "better_than_holding", unseen["sharpe_ratio"] > market,
        f"Return for its risk was {unseen['sharpe_ratio']:.2f}, against {market:.2f} for buying and holding.",
    )  # fmt: skip

    outcome = {c["check"]: c["passed"] for c in checks}
    failed = [c["check"] for c in checks if c["passed"] is False]
    if not outcome["real_data"]:
        return checks, {
            "evidence": "none",
            "summary": "This ran on simulated prices, so it says nothing about any market.",
        }
    if outcome["no_look_ahead"] is False:
        return checks, {"evidence": "none", "summary": "The strategy used future prices, so its results are not valid."}
    if no_trade:
        return checks, {"evidence": "none", "summary": no_trade}
    if not outcome["profit_on_unseen_data"]:
        return checks, {
            "evidence": "none",
            "summary": f"No evidence of an edge. It returned {unseen['return_pct']:+.1f}% on unseen data after costs.",
        }
    if not failed:
        return checks, {
            "evidence": "some",
            "summary": "It passed every check here. That justifies a paper trial, not confidence in future profit.",
        }
    return checks, {
        "evidence": "weak",
        "summary": f"It made money on unseen data but failed {len(failed)} of {len(checks)} checks, "
        "so luck is a likely reason.",
    }


def _disclose(
    series: CandleSeries, instrument: Instrument, template: StrategyTemplate, config: BacktestConfig, trial: Trial,
    result: BacktestResult, split: int,
) -> dict[str, Any]:  # fmt: skip
    """The facts a reader needs before believing any number above."""
    candles = series.candles
    short = instrument.short_selling_allowed if config.allow_short is None else config.allow_short
    spread = "the instrument's usual spread" if config.spread is None else f"a spread of {config.spread:g}"
    costs = (
        f"a fixed {config.fixed_commission:g} per unit on each side"
        if config.fixed_commission is not None
        else f"the '{instrument.cost_model}' charges"
    )
    volume, shorted = series.has_volume, any(t.side < 0 for t in result.trades)
    paid = sum(t.holding for t in result.trades)
    overnight = holding_rates(instrument, config.holding_rate).basis
    return {
        "test_period": {
            "start": candles[template.warmup].timestamp.isoformat(),
            "unseen_from": candles[split].timestamp.isoformat(),
            "end": candles[-1].timestamp.isoformat(),
        },
        "separation": "Settings are searched on the oldest part, the best few are compared on the next part, and only "
        "the winner is judged on the unseen part. Walk-forward repeats this over time.",
        "instrument_universe": [series.symbol],
        "data": series.provenance(),
        "timeframe": series.timeframe.value,
        "costs": f"{costs[0].upper()}{costs[1:]}, {spread}, and a quarter of the spread as slippage on every fill, "
        f"multiplied by {config.cost_multiple:g}.",
        "overnight_costs": f"{overnight[0].upper()}{overnight[1:]}. In this test they came to {paid:,.2f} "
        f"{instrument.quote_currency}.",
        "market_impact": (
            "Square-root impact from order size and usual daily volume. Orders are limited to "
            f"{config.participation_limit:.0%} of that volume."
            if volume
            else "Not included, because this series has no traded volume."
        ),
        "execution_model": "Decided at a bar's close and filled at the next bar's open. Stops and targets are checked "
        "inside each bar from the entry bar on. A gap through a stop fills at the open. If both levels are in one bar, "
        "the stop is assumed to have been first.",
        "position_sizing": f"{config.risk_per_trade:.2%} of the account at risk to the stop, at most "
        f"{config.max_leverage:g} times the account, in whole lots.",
        "short_selling": "Not allowed, so short signals were ignored."
        if result.skipped.get("short_not_allowed") else "Allowed." if short or shorted else "Not used.",
        "survivorship_control": "One instrument that still trades today was tested. Delisted ones are not in the data, "
        "so results for a group chosen today would look better than they should.",
        "look_ahead_control": "Only closed bars are used, and the signals were recomputed with later bars removed.",
        "currency": f"All money is in {instrument.quote_currency}. Currency changes for a foreign investor are not "
        "included.",
        "limitations": [
            *template.limitations,
            "Dividends are not included.",
            "The source adjusts older prices for splits and bonus issues, but not for dividends." if series.adjusted
            else "The source does not say that prices are adjusted for splits. A split would look like a price move.",
            "Bars do not show the order of prices inside them.",
            *([f"{result.ambiguous_bars} bars held both the stop and the target."] if result.ambiguous_bars else []),
        ],
        "disclaimer": DISCLAIMER,
    }  # fmt: skip


# Laboratory -----------------------------------------------------------------------------------------------


class StrategyLab:
    """Fetches data, runs evaluations, and stores each one with what is needed to repeat it."""

    def __init__(
        self, db: DatabaseManager, market_data: MarketDataService, *, clock: Callable[[], datetime] | None = None,
        trials: StrategyTrials | None = None,
    ) -> None:  # fmt: skip
        self._db, self._md = db, market_data
        self._clock = clock or (lambda: datetime.now(UTC))
        self.trials = trials or StrategyTrials(db, market_data, self._clock)

    def _load(
        self, symbol: str, timeframe: str, bars: int, simulated: bool, end: datetime | None = None
    ) -> CandleSeries:
        return self._md.get_candles(symbol, Timeframe.parse(timeframe), bars, end=end, simulated_only=simulated)

    def run(self, user_id: str, request: LabRequest) -> dict[str, Any]:
        """Evaluate one strategy and store the result as an experiment."""
        template, instrument = get_template(request.strategy), self._md.resolve(request.instrument)
        series = self._load(request.instrument, request.timeframe, request.bars, request.simulated)
        split = unseen_from(len(series), template.warmup, request.in_sample_ratio)
        report = evaluate_strategy(
            series, instrument, template, request.params, request.config, tune=request.tune,
            in_sample_ratio=request.in_sample_ratio, folds=request.folds, seed=request.seed,
            earlier=self._looks_before(user_id, series, split),
        )  # fmt: skip
        settings = {
            "instrument": instrument.symbol, "timeframe": series.timeframe.value, "strategy": template.id,
            "params": dict(request.params or {}), "bars": len(series), "tune": request.tune,
            "in_sample_ratio": request.in_sample_ratio, "folds": request.folds, "seed": request.seed,
            "simulated": request.simulated, "config": request.config.as_dict(),
            "end": series.candles[-1].timestamp.isoformat(),
        }  # fmt: skip
        looks = [Look(template.id, report["settings"], split, report["out_of_sample"]["sharpe_ratio"])]
        return self._store(
            user_id, "strategy", template.id, [series], settings, report, request.seed, template.code_fingerprint, looks
        )

    def _looks_before(self, user_id: str, series: CandleSeries, split: int) -> dict[str, float]:
        if not series.is_real or split >= len(series):
            return {}
        with self._db.read_session() as db:
            return earlier_looks(db, user_id, series, split)

    def compare(
        self, user_id: str, instrument: str, timeframe: str = "D1", *, bars: int = 1500, simulated: bool = False,
        config: BacktestConfig | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """Every suitable template with its default settings on the same unseen data.

        The best of many looks good by luck, so its probability of skill allows for how many were compared.
        """
        item = self._md.resolve(instrument)
        series = self._load(instrument, timeframe, bars, simulated)
        settings, rows, returns, skipped = config or BacktestConfig(), [], {}, {}
        looks: list[Look] = []
        context = None
        for template in TEMPLATES.values():
            if template.text_settings:
                continue
            try:
                split = max(template.warmup + 60, int(len(series) * 0.6))
                trial = Trial(series, item, template, settings, context)
                context = trial.context
                result = trial.run(None, split, len(series))
            except ApexError as exc:
                skipped[template.id] = str(exc)
                continue
            measured = result.metrics()
            returns[template.id] = result
            looks.append(Look(template.id, template.settings(None), split, measured["sharpe_ratio"]))
            rows.append(
                {
                    "strategy_id": template.id, "name": template.name, "category": template.category,
                    "oos_return_pct": measured["return_pct"], "oos_sharpe": measured["sharpe_ratio"],
                    "oos_max_drawdown_pct": measured["max_drawdown_pct"], "oos_win_rate": measured["win_rate"],
                    "oos_profit_factor": measured["profit_factor"], "oos_trades": measured["total_trades"],
                }
            )  # fmt: skip
        if not rows:
            raise InsufficientDataError("No strategy could be tested on this data.")
        rows.sort(key=lambda r: (r["oos_trades"] > 0, r["oos_sharpe"]), reverse=True)
        best = returns[rows[0]["strategy_id"]]
        # The best is judged against everything that was tried on these bars, today and before.
        tried = {settings_mark(look.strategy, look.settings): look.sharpe for look in looks}
        known = {**self._looks_before(user_id, series, best.first_bar), **tried}
        luck = deflated_sharpe(best.returns, list(known.values()), best.periods_per_year)
        report = {
            "instrument": item.symbol,
            "timeframe": series.timeframe.value,
            "best_risk_adjusted_strategy": rows[0]["strategy_id"],
            "best_is_convincing": luck["probability_of_skill"] >= 0.95 and series.is_real,
            "no_trade": None if best.trades else _no_trade(item, *returns.values()),
            "luck": luck,
            "entries": rows,
            "skipped": skipped,
            "benchmark": buy_and_hold(best, item, settings),
            "data": series.provenance(),
            "disclaimer": DISCLAIMER,
        }
        request = {
            "instrument": item.symbol, "timeframe": series.timeframe.value, "bars": len(series),
            "simulated": simulated, "config": settings.as_dict(), "end": series.candles[-1].timestamp.isoformat(),
        }  # fmt: skip
        return self._store(user_id, "comparison", "all", [series], request, report, 0, "", looks)

    def portfolio(
        self, user_id: str, instruments: Sequence[str], *, timeframe: str = "D1", method: str = "risk_parity",
        bars: int = 1000, lookback: int = 120, rebalance_every: int = 21, simulated: bool = False,
        capital: float = 1_000_000.0,
    ) -> dict[str, Any]:  # fmt: skip
        """Back-test a rebalanced portfolio of several instruments."""
        items, series = self._several(instruments, timeframe, bars, simulated)
        result = backtest_portfolio(
            series, items, method=method, lookback=lookback, rebalance_every=rebalance_every, capital=capital
        )
        keep = np.linspace(0, len(result.equity) - 1, min(400, len(result.equity))).astype(int).tolist()
        curve = [{"time": result.stamps[i].isoformat(), "equity": round(float(result.equity[i]), 2)} for i in keep]
        report = {
            **result.as_dict(),
            "equity_curve": curve,
            "data": {n: s.provenance() for n, s in series.items()},
            "survivorship_control": "The instruments were chosen today, so failed companies are missing and the result "
            "is better than a real investor could have had.",
            "disclaimer": DISCLAIMER,
        }  # fmt: skip
        request = {
            "instruments": list(series), "timeframe": timeframe, "method": method, "bars": bars, "lookback": lookback,
            "rebalance_every": rebalance_every, "simulated": simulated, "capital": capital,
        }  # fmt: skip
        return self._store(user_id, "portfolio", method, list(series.values()), request, report, 0, "")

    def pair(
        self, user_id: str, first: str, second: str, *, timeframe: str = "D1", bars: int = 1000,
        simulated: bool = False, enter: float = 2.0, leave: float = 0.5, give_up: float = 4.0,
        capital: float = 1_000_000.0,
    ) -> dict[str, Any]:  # fmt: skip
        """Back-test trading the spread between two instruments."""
        items, series = self._several([first, second], timeframe, bars, simulated)
        a, b = series.values()
        report = backtest_pair(
            a, b, (items[a.symbol], items[b.symbol]), enter=enter, leave=leave, give_up=give_up, capital=capital
        )
        curve = report.pop("equity")
        keep = np.linspace(0, len(curve) - 1, min(400, len(curve))).astype(int)
        report["equity_curve"] = [curve[int(i)] for i in keep]
        report["data"] = {n: s.provenance() for n, s in series.items()}
        report["disclaimer"] = DISCLAIMER
        request = {
            "instruments": list(series), "timeframe": timeframe, "bars": bars, "simulated": simulated,
            "enter": enter, "leave": leave, "give_up": give_up, "capital": capital,
        }  # fmt: skip
        return self._store(user_id, "pair", "pairs", [a, b], request, report, 0, "")

    def _several(
        self, symbols: Sequence[str], timeframe: str, bars: int, simulated: bool
    ) -> tuple[dict[str, Instrument], dict[str, CandleSeries]]:
        items = {i.symbol: i for i in (self._md.resolve(s) for s in symbols)}
        if not 2 <= len(items) <= 25:
            raise InvalidRequestError("Choose between 2 and 25 different instruments.")
        return items, {name: self._load(name, timeframe, bars, simulated) for name in items}

    # Records --------------------------------------------------------------------------------------------

    def _store(
        self, user_id: str, kind: str, strategy: str, series: Sequence[CandleSeries], request: dict[str, Any],
        report: dict[str, Any], seed: int, strategy_code: str, looks: Sequence[Look] = (),
    ) -> dict[str, Any]:  # fmt: skip
        code = f"{APP_VERSION}+{engine_fingerprint()}{'.' + strategy_code if strategy_code else ''}"
        record = ExperimentRecord(
            id=f"exp_{uuid.uuid4().hex[:16]}",
            user_id=user_id,
            kind=kind,
            strategy=strategy,
            instrument=",".join(s.symbol for s in series)[:255],
            timeframe=series[0].timeframe.value,
            data_fingerprint=data_fingerprint(series),
            config_fingerprint=fingerprint(request),
            code_version=code,
            seed=seed,
            config_json=request,
            result_json=report,
            is_real_data=all(s.is_real for s in series),
            created_at=self._clock(),
        )
        with self._db.session() as db:
            record.result_json = {**report, "snapshots": keep_prices(db, series)}
            db.add(record)
            for look in looks if record.is_real_data else ():
                note_look(
                    db, user_id, series[0], look.first_bar, strategy=look.strategy, settings=look.settings,
                    sharpe=look.sharpe, experiment_id=record.id, now=record.created_at,
                )  # fmt: skip
            db.flush()
            return _describe(record, full=True)

    def experiments(self, user_id: str, *, limit: int = 50, kind: str | None = None) -> list[dict[str, Any]]:
        query = select(ExperimentRecord).where(ExperimentRecord.user_id == user_id)
        if kind:
            query = query.where(ExperimentRecord.kind == kind)
        with self._db.read_session() as db:
            rows = db.execute(query.order_by(ExperimentRecord.created_at.desc()).limit(limit)).scalars().all()
        return [_describe(r) for r in rows]

    def _experiment(self, user_id: str, experiment_id: str) -> ExperimentRecord:
        with self._db.read_session() as db:
            row = db.get(ExperimentRecord, experiment_id)
        if row is None or row.user_id != user_id:
            raise NotFoundError("There is no experiment with that id.")
        return row

    def experiment(self, user_id: str, experiment_id: str) -> dict[str, Any]:
        return _describe(self._experiment(user_id, experiment_id), full=True)

    def repeat(self, user_id: str, experiment_id: str) -> dict[str, Any]:
        """Run a strategy experiment again and say whether it gave the same numbers, and if not, why."""
        old = self._experiment(user_id, experiment_id)
        if old.kind != "strategy":
            raise InvalidRequestError("Only strategy experiments can be repeated automatically.")
        saved = dict(old.config_json)
        template, instrument = get_template(saved["strategy"]), self._md.resolve(saved["instrument"])
        with self._db.read_session() as db:
            kept = stored_prices(db, old.data_fingerprint)
        series, same_source, reasons = self._prices_again(saved, kept, old.data_fingerprint)
        report = evaluate_strategy(
            series, instrument, template, saved["params"], BacktestConfig(**saved["config"]), tune=saved["tune"],
            in_sample_ratio=saved["in_sample_ratio"], folds=saved["folds"], seed=saved["seed"],
        )  # fmt: skip
        same_code = old.code_version == f"{APP_VERSION}+{engine_fingerprint()}.{template.code_fingerprint}"
        fresh, stored = (json.loads(json.dumps(r["out_of_sample"])) for r in (report, old.result_json))
        if not same_code:
            reasons.append("The strategy or the simulation code has changed since.")
        return {
            "experiment_id": old.id,
            "same_result": fresh == stored,
            "used_stored_prices": kept is not None,
            "same_data": same_source,
            "same_code": same_code,
            "reasons": reasons,
            "before": stored,
            "now": fresh,
        }

    def _prices_again(
        self, saved: Mapping[str, Any], kept: CandleSeries | None, mark: str
    ) -> tuple[CandleSeries, bool | None, list[str]]:
        """The prices to repeat with, the stored ones if there are any, and whether the source still says the same."""
        end = datetime.fromisoformat(saved["end"])
        try:
            fetched = self._load(saved["instrument"], saved["timeframe"], saved["bars"], saved["simulated"], end)
        except ApexError as exc:
            if kept is None:
                raise
            return kept, None, [f"The source could not be asked again, so the stored prices were used. {exc}"]
        same = data_fingerprint([fetched]) == mark
        if kept is None:
            return fetched, same, [] if same else ["The price history returned by the source has changed."]
        changed = "The source has changed this price history since. The stored prices were used here."
        return kept, same, [] if same else [changed]

    # Strategy versions ----------------------------------------------------------------------------------

    def save_version(
        self, user_id: str, name: str, strategy: str, params: Mapping[str, Any] | None = None, notes: str = ""
    ) -> dict[str, Any]:
        """Save settings under a name. Saving again under the same name makes the next version."""
        title = " ".join(name.split())
        if not 1 <= len(title) <= 120:
            raise InvalidRequestError("Give the strategy a name of up to 120 characters.")
        template = get_template(strategy)
        settings = template.settings(params)
        mark = fingerprint({"strategy": template.id, "settings": settings, "code": template.code_fingerprint})
        with self._db.session() as db:
            latest = db.execute(
                select(func.max(StrategyVersionRecord.version)).where(
                    StrategyVersionRecord.user_id == user_id, StrategyVersionRecord.name == title
                )
            ).scalar()
            record = StrategyVersionRecord(
                id=f"stv_{uuid.uuid4().hex[:16]}", user_id=user_id, name=title, version=(latest or 0) + 1,
                template_id=template.id, params_json=settings, fingerprint=mark, stage="draft", notes=notes[:2000],
                created_at=self._clock(),
            )  # fmt: skip
            db.add(record)
            db.flush()
            return _version(record)

    def versions(self, user_id: str) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            rows = db.execute(
                select(StrategyVersionRecord)
                .where(StrategyVersionRecord.user_id == user_id)
                .order_by(StrategyVersionRecord.name, StrategyVersionRecord.version.desc())
            ).scalars().all()  # fmt: skip
        return [_version(r) for r in rows]

    def set_stage(self, user_id: str, version_id: str, stage: str, experiment_id: str | None = None) -> dict[str, Any]:
        """Move a version along. "tested" and "paper" need a stored experiment on real data with the same settings.

        "paper" starts a paper trial. Nobody can set "ready", because only a passed trial does that.
        """
        if stage not in STAGES:
            raise InvalidRequestError(f"The stage must be one of: {', '.join(STAGES)}.")
        if stage == "ready":
            raise InvalidRequestError("Only a passed paper trial makes a strategy ready. Start a trial.")
        if stage in ("tested", "paper"):
            if experiment_id is None:
                raise InvalidRequestError("Name the experiment that supports this step.")
            proof = self._experiment(user_id, experiment_id)
        if stage == "paper":
            self.trials.start(user_id, version_id, proof.id)
        with self._db.session() as db:
            row = db.get(StrategyVersionRecord, version_id)
            if row is None or row.user_id != user_id:
                raise NotFoundError("There is no saved strategy with that id.")
            if stage == "tested":
                supports(proof, row, trial=False)
                row.notes = f"{row.notes}\ntested: {proof.id}".strip()[:4000]
            if stage != "paper":
                self.trials.stop_all(db, row, "The strategy was moved to another stage.")
                row.stage = stage
            db.flush()
            return _version(row)

    # Choosing by regime ---------------------------------------------------------------------------------

    def candidates_for(self, user_id: str, instrument: str, timeframe: str, regime: Regime) -> list[dict[str, Any]]:
        """Strategies whose stored tests on this market hold up in the present conditions, best first.

        A strategy is listed only when it was tested on real data, made money on unseen data, and its trades that began
        in this regime made money on average. If none qualifies the list is empty, and that is a normal answer.
        """
        symbol, frame = self._md.resolve(instrument).symbol, Timeframe.parse(timeframe).value
        with self._db.read_session() as db:
            rows = db.execute(
                select(ExperimentRecord)
                .where(
                    ExperimentRecord.user_id == user_id, ExperimentRecord.kind == "strategy",
                    ExperimentRecord.instrument == symbol, ExperimentRecord.timeframe == frame,
                    ExperimentRecord.is_real_data.is_(True),
                )
                .order_by(ExperimentRecord.created_at.desc())
                .limit(200)
            ).scalars().all()  # fmt: skip
        out, seen = [], set()
        for row in rows:
            if row.strategy in seen:
                continue
            seen.add(row.strategy)
            result = row.result_json
            here = result.get("regimes", {}).get(regime.value, {})
            if (
                result["verdict"]["evidence"] == "none"
                or here.get("trades", 0) < 10
                or (here.get("average_r") or 0) <= 0
            ):
                continue
            out.append(
                {
                    "strategy_id": row.strategy, "experiment_id": row.id, "evidence": result["verdict"]["evidence"],
                    "average_r_in_regime": here["average_r"], "trades_in_regime": here["trades"],
                    "unseen_sharpe": result["out_of_sample"]["sharpe_ratio"], "settings": result["settings"],
                }
            )  # fmt: skip
        return sorted(out, key=lambda r: (r["evidence"] == "some", r["average_r_in_regime"]), reverse=True)


def _describe(row: ExperimentRecord, *, full: bool = False) -> dict[str, Any]:
    result = row.result_json
    head = {
        "run_id": row.id,
        "kind": row.kind,
        "strategy": row.strategy,
        "instrument": row.instrument,
        "timeframe": row.timeframe,
        "is_real_data": row.is_real_data,
        "code_version": row.code_version,
        "data_fingerprint": row.data_fingerprint,
        "config_fingerprint": row.config_fingerprint,
        "seed": row.seed,
        "created_at": row.created_at.isoformat(),
    }
    if full:
        return {**result, **head, "request": row.config_json}
    unseen = result.get("out_of_sample") or result.get("metrics") or {}
    return {
        **head,
        "return_pct": unseen.get("return_pct"),
        "sharpe_ratio": unseen.get("sharpe_ratio"),
        "evidence": (result.get("verdict") or {}).get("evidence"),
    }


def _version(row: StrategyVersionRecord) -> dict[str, Any]:
    named = re.findall(r"^(?:tested|paper): (exp_\w+)", row.notes, flags=re.MULTILINE)
    return {
        "experiment_id": named[-1] if named else None,
        "id": row.id, "name": row.name, "version": row.version, "strategy_id": row.template_id,
        "settings": row.params_json, "fingerprint": row.fingerprint, "stage": row.stage, "notes": row.notes,
        "created_at": row.created_at.isoformat(),
    }  # fmt: skip
