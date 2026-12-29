"""Turns a question into a kind of task and a list of agents. Fixed rules, so one question gives one plan."""

from __future__ import annotations

import re
from dataclasses import dataclass

from core.contracts.vocabulary import Timeframe
from services.markets.instruments import Instrument, MarketCategory, get_instrument


@dataclass(frozen=True)
class TaskKind:
    id: str
    title: str
    needs_instrument: bool
    agents: tuple[str, ...]
    #: Words that point to this kind of task. Checked in the order of the tasks below.
    words: tuple[str, ...]
    #: A form of words that points to it, for questions that no single word gives away.
    form: re.Pattern[str] | None = None


#: A length of time: "10 days", "a week", "next month", "30-day". What lies in the past is not one.
_COUNTS = {"a": 1, "an": 1, "one": 1, "two": 2, "couple of": 2, "three": 3, "few": 3, "four": 4, "five": 5, "six": 6,
           "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12}  # fmt: skip
_UNIT = r"(hour|day|session|week|month|quarter|year)"
_SPAN = re.compile(
    rf"\b(?:(\d{{1,4}}|{'|'.join(_COUNTS)})[\s-]+)?(?:trading )?{_UNIT}s?\b"
    r"|\b(hour|dai|week|month|quarter|year)ly\b|\b(today|tonight|tomorrow)\b"
)
_PAST = re.compile(rf"\b(?:last|past|previous)(?: (?:\d+|{'|'.join(_COUNTS)}))? (?:trading )?{_UNIT}s?\b")
_MOVE = r"(?:move|fall|drop|rise|climb|swing|crash|go|gain|jump|sink|lose|increase|decrease|change)"
_COULD = r"(?:can|could|may|might|will|would|should)"
#: "How far could Reliance move in a month?", "expected range of Nifty", "Where will Bitcoin be next week?"
_HOW_FAR = re.compile(
    rf"\bhow (?:far|much|low|high|deep)\b(?!.*\b(?:i|we|my|our)\b).*\b{_COULD}\b.*\b{_MOVE}\b"
    r"|\b(?:price|trading|expected|likely|possible|probable|normal|daily|weekly|monthly|yearly) "
    r"(?:price )?(?:range|move|band)s?\b"
    r"|\brange of (?:possible )?prices\b|\bprice (?:target|prediction|forecast)s?\b|\btarget price\b"
    rf"|\b(?:where|what)\b.*\b{_COULD}\b.*\b(?:be|trade|cost|reach)\b.*(?:{_SPAN.pattern})"
    rf"|\b(?:predict|forecast)\b.*(?:\bprices?\b|{_SPAN.pattern})"
)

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
        "price_range",
        "Show how far a price could move",
        True,
        (
            "monte_carlo",
            "volatility",
            "tail_risk",
            "support_resistance",
            "time_series",
            "statistical_analysis",
            "technical_signal_validation",
            "news_and_events",
        ),
        (),
        _HOW_FAR,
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


# "How much bitcoin can I buy?" asks for a size, and the plan for an order works one out.
_HOW_MUCH = re.compile(
    r"\bhow (?:much|many)\b.*\b(?:(?:can|could|should|may|must|do) i|to)\b.*\b(?:buy|sell|afford|order|invest)\b"
    r"|\bposition size\b|\bwhat (?:size|quantity)\b"
)


def classify(question: str) -> str:
    """The first kind of task whose words or form the question has, or else a look at the market."""
    text = f" {' '.join(question.lower().split())} "
    if _HOW_MUCH.search(text):
        return "execution"
    for item in TASKS:
        if any(re.search(rf"(?<![a-z]){re.escape(w.strip())}", text) for w in item.words):
            return item.id
        if item.form is not None and item.form.search(_PAST.sub("", text)):
            return item.id
    return "market_analysis"


def horizon(question: str, item: Instrument, chosen: Timeframe) -> tuple[Timeframe, int]:
    """The bars, and how many of them, that a question looks ahead. Without a time in it, 21 bars of the chosen length.

    A week is 5 days on an exchange and 7 for a coin. The longest is 260 bars.
    """
    found = _SPAN.search(_PAST.sub("", " ".join(question.lower().split())))
    if found is None:
        return chosen, 21
    count = _COUNTS.get(found[1] or "one") or int(found[1])
    unit = "day" if found[4] else (found[2] or found[3]).replace("dai", "day").replace("session", "day")
    if unit == "hour":
        return Timeframe.H1, min(260, max(1, count))
    year = item.calendar.periods_per_year(Timeframe.D1)
    week = 7.0 if item.calendar.kind == "continuous" else 5.0
    days = {"day": 1.0, "week": week, "month": year / 12, "quarter": year / 4, "year": year}[unit]
    return Timeframe.D1, min(260, max(1, round(count * days)))


def side_in(question: str) -> str:
    """Whether a question about an order means selling. Everything else is taken as buying."""
    first = re.search(r"\b(?:(buy|enter|add)|(sell|exit|close|short|get out|reduce))\b", question.lower())
    return "sell" if first is not None and first.group(2) else "buy"


def agents_for(kind: str, instrument: str | None) -> list[str]:
    """The agents that answer this kind of task, with the ones that know this kind of market first."""
    chosen = task(kind)
    special: tuple[str, ...] = ()
    if instrument is not None and kind in ("market_analysis", "trade_idea"):
        special = MARKET_AGENTS.get(get_instrument(instrument).category, ())
    return list(dict.fromkeys([*special, *chosen.agents]))
