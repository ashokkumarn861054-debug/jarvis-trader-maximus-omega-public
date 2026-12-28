"""Turns a question into a kind of task and a list of agents. Fixed rules, so one question gives one plan."""

from __future__ import annotations

import re
from dataclasses import dataclass

from services.markets.instruments import MarketCategory, all_instruments, get_instrument


@dataclass(frozen=True)
class TaskKind:
    id: str
    title: str
    needs_instrument: bool
    agents: tuple[str, ...]
    #: Words that point to this kind of task. Checked in the order of the tasks below.
    words: tuple[str, ...]


_ANALYSIS = (
    "trend", "market_structure", "support_resistance", "momentum", "volatility", "volume", "multi_timeframe",
    "regime_detection", "indicator_confluence", "technical_signal_validation", "intermarket_relationships",
    "statistical_analysis", "anomaly_detection", "news_and_events",
)  # fmt: skip

TASKS: tuple[TaskKind, ...] = (
    TaskKind(
        "system_check",
        "Check the application itself",
        False,
        (
            "system_health",
            "failure_detection",
            "recovery_coordination",
            "configuration_validation",
            "resource_monitoring",
            "audit_monitoring",
            "notification_management",
            "agent_orchestration",
        ),
        (
            "system",
            "health",
            "error",
            "broken",
            "not working",
            "server",
            "worker",
            "audit log",
            "configuration",
            "settings",
            "disk",
            "memory",
            "notification",
        ),
    ),  # fmt: skip
    TaskKind(
        "review",
        "Check the work of the strategies, models, and permissions",
        False,
        (
            "strategy_review",
            "backtest_integrity",
            "data_leakage_detection",
            "overfitting_detection",
            "survivorship_bias",
            "look_ahead_bias",
            "risk_policy_review",
            "model_performance_review",
            "trading_permission_review",
            "independent_verification",
        ),
        (
            "review",
            "verify",
            "audit my",
            "leakage",
            "overfit",
            "look-ahead",
            "lookahead",
            "survivorship",
            "double-check",
            "second opinion",
            "can the ai trade",
            "permission",
        ),
    ),  # fmt: skip
    TaskKind(
        "portfolio_risk",
        "Measure the risk of the paper account",
        False,
        (
            "exposure_monitoring",
            "value_at_risk",
            "conditional_value_at_risk",
            "expected_shortfall",
            "drawdown_monitoring",
            "stress_testing",
            "liquidity_risk",
            "concentration_risk",
            "correlation_risk",
            "risk_limit_enforcement",
            "circuit_breaker_monitoring",
            "slippage_monitoring",
            "broker_reconciliation",
        ),
        (
            "portfolio",
            "my risk",
            "exposure",
            "drawdown",
            "my positions",
            "my account",
            "value at risk",
            "var ",
            "stress",
            "concentrat",
            "how much can i lose",
            "am i safe",
        ),
    ),  # fmt: skip
    TaskKind(
        "execution",
        "Plan how to place an order",
        True,
        (
            "execution_planning",
            "limit_order_logic",
            "market_order_safeguards",
            "vwap_execution",
            "twap_execution",
            "slippage_estimation",
            "spread_analysis",
            "order_routing",
            "position_sizing",
        ),
        (
            "how should i buy",
            "how should i sell",
            "execute",
            "vwap",
            "twap",
            "slice",
            "limit price",
            "slippage",
            "place an order",
            "order size",
        ),
    ),  # fmt: skip
    TaskKind(
        "strategy_research",
        "Study which strategies have worked on this market",
        True,
        (
            "regime_detection",
            "trend_following_strategy",
            "momentum_strategy",
            "mean_reversion_strategy",
            "breakout_strategy",
            "swing_strategy",
            "position_strategy",
            "pairs_trading_research",
            "factor_modeling",
            "strategy_review",
            "overfitting_detection",
            "look_ahead_bias",
        ),
        ("strategy", "strategies", "backtest", "back-test", "edge", "system that works", "research"),
    ),  # fmt: skip
    TaskKind(
        "trade_idea",
        "Weigh the evidence for and against a trade",
        True,
        (
            *_ANALYSIS,
            "trend_following_strategy",
            "momentum_strategy",
            "mean_reversion_strategy",
            "breakout_strategy",
            "swing_strategy",
            "tail_risk",
            "liquidity",
            "position_sizing",
            "market_order_safeguards",
        ),
        ("should i buy", "should i sell", "buy or sell", "trade", "entry", "enter", "go long", "go short", "invest"),
    ),  # fmt: skip
    TaskKind(
        "market_analysis",
        "Describe what a market is doing",
        True,
        _ANALYSIS,
        (
            "analyse",
            "analyze",
            "analysis",
            "outlook",
            "trend",
            "what is happening",
            "how is",
            "look at",
            "chart",
            "price",
            "forecast",
            "predict",
        ),
    ),  # fmt: skip
)

MARKET_AGENTS = {
    MarketCategory.INDIAN_EQUITIES: ("equity_market", "sector_analysis"),
    MarketCategory.GLOBAL_EQUITIES: ("equity_market", "sector_analysis"),
    MarketCategory.INTERNATIONAL_EQUITIES: ("equity_market", "sector_analysis"),
    MarketCategory.FOREIGN_EXCHANGE: ("forex_market",),
    MarketCategory.CRYPTOCURRENCIES: ("cryptocurrency_market",),
    MarketCategory.COMMODITIES: ("commodity_market",),
    MarketCategory.INDICES: ("index_market", "global_market_monitoring"),
    MarketCategory.FIXED_INCOME: ("fixed_income",),
    MarketCategory.FUTURES: ("derivatives_market",),
    MarketCategory.OPTIONS: ("derivatives_market",),
    MarketCategory.ENERGY: ("energy_market",),
}

_DEFAULT = TASKS[-1]


def task(kind: str) -> TaskKind:
    return next(t for t in TASKS if t.id == kind)


def classify(question: str, *, has_instrument: bool = False) -> str:
    """The first kind of task whose words appear in the question."""
    text = f" {' '.join(question.lower().split())} "
    for item in TASKS:
        if any(re.search(rf"(?<![a-z]){re.escape(w.strip())}", text) for w in item.words):
            return item.id
    return "market_analysis" if has_instrument else "portfolio_risk"


def find_instrument(question: str) -> str | None:
    """A symbol or name of a known instrument in the question."""
    text = question.lower()
    words = set(re.findall(r"[a-z0-9&.\-]+", text))
    for item in all_instruments():
        symbol = item.symbol.lower()
        if symbol in words or symbol.split(".")[0] in words:
            return item.symbol
    for item in all_instruments():
        first = item.name.lower().split(" (")[0]
        for suffix in (" limited", " ltd.", " ltd", " inc.", " inc", " corporation", " corp."):
            first = first.removesuffix(suffix)
        if len(first) >= 4 and re.search(rf"(?<![a-z]){re.escape(first)}(?![a-z])", text):
            return item.symbol
    return None


def agents_for(kind: str, instrument: str | None) -> list[str]:
    """The agents that answer this kind of task, with the ones that know this kind of market first."""
    chosen = task(kind)
    special: tuple[str, ...] = ()
    if instrument is not None and kind in ("market_analysis", "trade_idea"):
        special = MARKET_AGENTS.get(get_instrument(instrument).category, ())
    return list(dict.fromkeys([*special, *chosen.agents]))
