"""The strategy lab: back-tests, comparisons, portfolios, pairs, simulations, and saved strategies."""

from __future__ import annotations

from typing import Annotated, Any

import numpy as np
from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from apps.api.body import Body
from apps.api.deps import Requires, get_container
from core.contracts.vocabulary import Timeframe
from services.accounts.permissions import ANALYZE, READ, Principal
from services.quantitative.montecarlo import range_record, resample_trades, simulate_summary
from services.quantitative.portfolio import METHODS, allocate
from services.research.backtest import BacktestConfig
from services.research.fundamentals import CurrencyMacroSnapshot, evaluate_fx_fundamentals
from services.research.lab import LabRequest
from services.research.rules import language_reference
from services.research.strategies import TEMPLATES
from services.risk.analytics import align_returns

router = APIRouter(prefix="/api/v1", tags=["Research"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Analyst = Annotated[Principal, Depends(Requires(ANALYZE))]


class TradingAssumptions(Body):
    """How a back-test trades. Anything left out uses the realistic default for the instrument."""

    initial_capital: float = Field(default=1_000_000.0, ge=1_000.0, le=1e10)
    risk_per_trade: float = Field(default=0.01, gt=0.0, le=0.1)
    max_leverage: float = Field(default=1.0, gt=0.0, le=20.0)
    allow_short: bool | None = None
    spread: float | None = Field(default=None, ge=0.0)
    extra_commission: float = Field(default=0.0, ge=0.0, le=0.05)
    fixed_commission: float | None = Field(default=None, ge=0.0)
    participation_limit: float = Field(default=0.05, gt=0.0, le=1.0)
    impact_coefficient: float = Field(default=1.0, ge=0.0, le=5.0)
    cost_multiple: float = Field(default=1.0, ge=0.0, le=10.0)
    #: Yearly rate for borrowed money, short positions, and currency pairs, such as 0.146 for 14.6%.
    holding_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    regime_filter: bool = False

    def build(self) -> BacktestConfig:
        return BacktestConfig(**self.model_dump())


class BacktestBody(Body):
    instrument: str = Field(max_length=40)
    timeframe: str = "D1"
    strategy: str = Field(default="ema_crossover", max_length=60)
    params: dict[str, Any] | None = None
    bars: int = Field(default=1_500, ge=200, le=20_000)
    tune: bool = True
    in_sample_ratio: float = Field(default=0.7, ge=0.4, le=0.9)
    folds: int = Field(default=4, ge=2, le=10)
    seed: int = Field(default=7, ge=0, le=2**31 - 1)
    #: Use made-up prices, clearly labelled. Works only where the operator has turned simulation on.
    simulated: bool = False
    assumptions: TradingAssumptions = Field(default_factory=TradingAssumptions)

    def build(self) -> LabRequest:
        return LabRequest(
            instrument=self.instrument, timeframe=self.timeframe, strategy=self.strategy, params=self.params,
            bars=self.bars, tune=self.tune, in_sample_ratio=self.in_sample_ratio, folds=self.folds, seed=self.seed,
            simulated=self.simulated, config=self.assumptions.build(),
        )  # fmt: skip


class CompareBody(Body):
    instrument: str = Field(max_length=40)
    timeframe: str = "D1"
    bars: int = Field(default=1_500, ge=200, le=20_000)
    simulated: bool = False
    assumptions: TradingAssumptions = Field(default_factory=TradingAssumptions)


class PortfolioBody(Body):
    instruments: list[str] = Field(min_length=2, max_length=25)
    timeframe: str = "D1"
    method: str = "risk_parity"
    bars: int = Field(default=1_000, ge=200, le=5_000)
    lookback: int = Field(default=120, ge=20, le=1_000)
    rebalance_every: int = Field(default=21, ge=1, le=260)
    capital: float = Field(default=1_000_000.0, ge=1_000.0, le=1e10)
    simulated: bool = False


class PairBody(Body):
    first: str = Field(max_length=40)
    second: str = Field(max_length=40)
    timeframe: str = "D1"
    bars: int = Field(default=1_000, ge=200, le=5_000)
    enter: float = Field(default=2.0, gt=0.0, le=10.0)
    leave: float = Field(default=0.5, ge=0.0, le=5.0)
    give_up: float = Field(default=4.0, gt=0.0, le=20.0)
    simulated: bool = False


class TradeResultsBody(Body):
    trade_returns_pct: list[float] = Field(min_length=20, max_length=5_000)
    initial_capital: float = Field(default=100_000.0, ge=100.0)
    simulations: int = Field(default=2_000, ge=100, le=20_000)
    seed: int = Field(default=7, ge=0, le=2**31 - 1)


class PriceRangeBody(Body):
    instrument: str = Field(max_length=40)
    timeframe: str = "D1"
    horizon: int = Field(default=21, ge=1, le=260)
    paths: int = Field(default=2_000, ge=100, le=10_000)
    method: str = "filtered_bootstrap"
    seed: int = Field(default=7, ge=0, le=2**31 - 1)


class AllocationBody(Body):
    instruments: list[str] = Field(min_length=2, max_length=25)
    timeframe: str = "D1"
    method: str = "risk_parity"
    ceiling: float = Field(default=1.0, gt=0.0, le=1.0)
    bars: int = Field(default=400, ge=80, le=2_000)


class FundamentalsBody(Body):
    instrument: str = Field(max_length=40)
    base_macro: CurrencyMacroSnapshot
    quote_macro: CurrencyMacroSnapshot


class VersionBody(Body):
    name: str = Field(min_length=1, max_length=120)
    strategy: str = Field(max_length=60)
    params: dict[str, Any] = Field(default_factory=dict)
    notes: str = Field(default="", max_length=4_000)


class StageBody(Body):
    stage: str = Field(max_length=24)
    experiment_id: str | None = None


class TrialBody(Body):
    #: The saved back-test with the same settings. The trial uses its instrument, bar size, and assumptions.
    experiment_id: str = Field(max_length=64)


@router.get("/strategies")
def strategies(caller: Reader) -> list[dict[str, Any]]:
    """Every strategy template with its settings, purpose, and known weaknesses."""
    return [t.as_dict() for t in TEMPLATES.values()]


@router.get("/strategies/rule-language")
def rule_language(caller: Reader) -> list[dict[str, Any]]:
    """What a custom rule may contain. Rules are read by a small parser and never run as Python."""
    return language_reference()


@router.post("/strategies/compare")
def compare_strategies(body: CompareBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Back-test every strategy on the same bars and costs."""
    container = get_container(request)
    with container.heavy_work():
        return container.lab.compare(
            caller.user_id, body.instrument, body.timeframe, bars=body.bars, simulated=body.simulated,
            config=body.assumptions.build(),
        )  # fmt: skip


@router.post("/research/backtest")
def backtest(body: BacktestBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Tune on the older data, test on the newer data, and check the result for luck, costs, and leaks."""
    container = get_container(request)
    with container.heavy_work():
        return container.lab.run(caller.user_id, body.build())


@router.post("/research/robustness")
def robustness(body: BacktestBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Only the checks of a back-test: walk-forward, luck, costs, and leaks."""
    container = get_container(request)
    with container.heavy_work():
        full = container.lab.run(caller.user_id, body.build())
    keep = ("run_id", "instrument", "timeframe", "strategy", "walk_forward", "checks", "verdict", "disclosure", "data")
    return {k: full[k] for k in keep if k in full}


@router.post("/research/portfolio-backtest")
def portfolio_backtest(body: PortfolioBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Back-test a weighting method over several instruments."""
    container = get_container(request)
    with container.heavy_work():
        return container.lab.portfolio(
            caller.user_id, body.instruments, timeframe=body.timeframe, method=body.method, bars=body.bars,
            lookback=body.lookback, rebalance_every=body.rebalance_every, simulated=body.simulated,
            capital=body.capital,
        )  # fmt: skip


@router.post("/research/pair-backtest")
def pair_backtest(body: PairBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Back-test trading the spread between two instruments."""
    container = get_container(request)
    with container.heavy_work():
        return container.lab.pair(
            caller.user_id, body.first, body.second, timeframe=body.timeframe, bars=body.bars,
            simulated=body.simulated, enter=body.enter, leave=body.leave, give_up=body.give_up,
        )  # fmt: skip


@router.post("/research/monte-carlo")
def monte_carlo(body: TradeResultsBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """What your trade results could have looked like in another order."""
    with get_container(request).heavy_work():
        result = resample_trades([r / 100.0 for r in body.trade_returns_pct], samples=body.simulations, seed=body.seed)
    finals = {k: round(body.initial_capital * (1.0 + v), 2) for k, v in result["return_percentiles"].items()}
    return {**result, "initial_capital": body.initial_capital, "final_balance_percentiles": finals}


@router.post("/research/price-range")
def price_range(body: PriceRangeBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """The range of prices past moves would produce, and how often it held before. It assumes no direction."""
    container = get_container(request)
    series = container.market_data.get_candles(body.instrument, Timeframe.parse(body.timeframe), 2_000)
    returns = np.asarray(np.diff(np.log(series.closes)), dtype=np.float64)
    with container.heavy_work():
        summary = simulate_summary(returns[-1_000:], body.horizon, paths=body.paths, method=body.method, seed=body.seed)
        record = range_record(returns, body.horizon, method=body.method, seed=body.seed)
    return {
        "instrument": series.symbol,
        "last_price": float(series.closes[-1]),
        **summary.as_dict(),
        "track_record": record,
        "data": series.provenance(),
    }


@router.post("/research/portfolio-optimize")
def portfolio_optimize(body: AllocationBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Weights for several instruments, with the risk each one adds."""
    container = get_container(request)
    timeframe = Timeframe.parse(body.timeframe)
    returns, sources, periods = {}, {}, 252.0
    for symbol in dict.fromkeys(body.instruments):
        series = container.market_data.get_candles(symbol, timeframe, body.bars)
        returns[series.symbol] = np.asarray(np.diff(np.log(series.closes)), dtype=np.float64)
        sources[series.symbol] = series.provenance()
        periods = container.market_data.resolve(symbol).calendar.periods_per_year(timeframe)
    names = list(returns)
    with container.heavy_work():
        result = allocate(
            align_returns(returns, names), names, method=body.method, ceiling=body.ceiling, periods=periods
        )
    return {**result, "available_methods": list(METHODS), "data": sources}


@router.post("/research/fundamentals")
def fundamentals(body: FundamentalsBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Compare two currencies from interest rate, inflation, and growth figures you enter."""
    container = get_container(request)
    item = container.market_data.resolve(body.instrument)
    return evaluate_fx_fundamentals(item, body.base_macro, body.quote_macro, today=container.clock().date())


# Experiments and saved strategies -----------------------------------------------------------------------------


@router.get("/research/experiments")
def experiments(
    request: Request, caller: Reader, kind: str | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[dict[str, Any]]:
    """Your saved back-tests and studies."""
    return get_container(request).lab.experiments(caller.user_id, limit=limit, kind=kind)


@router.get("/research/experiments/{experiment_id}")
def experiment(experiment_id: str, request: Request, caller: Reader) -> dict[str, Any]:
    """One saved back-test or study."""
    return get_container(request).lab.experiment(caller.user_id, experiment_id)


@router.post("/research/experiments/{experiment_id}/repeat")
def repeat_experiment(experiment_id: str, request: Request, caller: Analyst) -> dict[str, Any]:
    """Run an experiment again with the same settings and say whether the result is the same."""
    container = get_container(request)
    with container.heavy_work():
        return container.lab.repeat(caller.user_id, experiment_id)


@router.get("/strategies/versions")
def strategy_versions(request: Request, caller: Reader) -> list[dict[str, Any]]:
    """Your saved strategy versions and their stage."""
    return get_container(request).lab.versions(caller.user_id)


@router.post("/strategies/versions")
def save_strategy(body: VersionBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Save a strategy's settings. A change makes a new version, and old ones never change."""
    return get_container(request).lab.save_version(
        caller.user_id, body.name, body.strategy, body.params, notes=body.notes
    )


@router.put("/strategies/versions/{version_id}/stage")
def set_strategy_stage(version_id: str, body: StageBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Move a strategy version to another stage, with a note of the evidence."""
    return get_container(request).lab.set_stage(caller.user_id, version_id, body.stage, body.experiment_id)


# Paper trials -------------------------------------------------------------------------------------------------


@router.get("/strategies/trials")
def strategy_trials(request: Request, caller: Reader) -> list[dict[str, Any]]:
    """Your paper trials: saved strategies that are followed on prices from after the trial began."""
    return get_container(request).trials.all(caller.user_id)


@router.get("/strategies/trials/{trial_id}")
def strategy_trial(trial_id: str, request: Request, caller: Reader) -> dict[str, Any]:
    """One paper trial with its account curve, its trades, and what is still missing."""
    return get_container(request).trials.one(caller.user_id, trial_id)


@router.post("/strategies/versions/{version_id}/trial")
def start_strategy_trial(version_id: str, body: TrialBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Start a paper trial of a saved strategy. No order is sent, and the settings cannot change until it ends."""
    return get_container(request).trials.start(caller.user_id, version_id, body.experiment_id)


@router.post("/strategies/trials/{trial_id}/follow")
def follow_strategy_trial(trial_id: str, request: Request, caller: Analyst) -> dict[str, Any]:
    """Add the bars that have closed since the last look. This also happens by itself every hour."""
    container = get_container(request)
    with container.heavy_work():
        return container.trials.follow(caller.user_id, trial_id)


@router.post("/strategies/trials/{trial_id}/stop")
def stop_strategy_trial(trial_id: str, request: Request, caller: Analyst) -> dict[str, Any]:
    """End a paper trial before it is decided. A new one starts from zero."""
    return get_container(request).trials.stop(caller.user_id, trial_id)
