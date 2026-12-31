"""Turns a question into a kind of task and a list of agents. Fixed rules, so one question gives one plan."""

from __future__ import annotations

import re
from dataclasses import dataclass

from core.contracts.vocabulary import Timeframe
from services.agents.glossary import how_to, is_priced, meaning_in
from services.agents.market_facts import asks_hours
from services.markets.instruments import Instrument, MarketCategory, get_instrument
from services.markets.names import instrument_in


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

#: "What can you do?"
_HELP = re.compile(
    r"^ (?:please )?help(?: me)?(?: please)?[ ?!.]*$|\bwhat (?:all |else )?(?:can|could|do) you do\b"
    r"|\bwhat (?:can|could|should|may) i ask\b|\b(?:who|what) are you\b|\bwho (?:made|built|created) (?:you|this)\b"
    r"|\bhow (?:do|can|should) i (?:use|start) (?:this|you|it)\b|\bhow (?:do|does) (?:this|you|it|the app) work\b"
)
#: "How much have I made?", "How is my TCS position doing?", "What do I own?"
_OWN = re.compile(
    r"\bhow much (?:money |cash |profit )?(?:have|did|do|am) i\b"
    r"|\bwhat (?:do|am|did) i (?:own|hold|holding|have|make|earn)\b"
    r"|\bhow (?:is|are|was|were) my\b.*\b(?:doing|going|performing)\b|\bam i (?:in|up|down|making|losing|winning)\b"
    r"|\bmy (?:\w+ )?(?:orders?|win(?:ning)? rate|results?|performance|money)\b|\bpaper account\b"
)
#: "Is it a good time to buy gold?", "Best stock to buy today", "Give me an intraday tip"
_ADVICE = re.compile(
    r"^ (?:buy|sell)\b.*\?"
    r"|\b(?:good|right|best|bad) (?:time|moment|day|price|level) to (?:buy|sell|invest|enter|exit)\b"
    r"|\b(?:good|bad|safe|worth) (?:a )?(?:buy|buying|investment)\b"
    r"|\b(?:shares?|stocks?|coins?|funds?|crypto) to (?:buy|sell)\b"
    r"|\b(?:best|top|safest|hottest) (?:\w+ )?(?:shares?|stocks?|coins?|crypto|funds?)\b"
    r"|\b(?:tips?|multibaggers?)\b|\bshould i (?:hold|keep|wait|book)\b"
)
#: "Top gainers today", "Which stocks are going up?", "What happened today?"
_TODAY = re.compile(
    r"\b(?:top|biggest|best|worst|todays?|today's) (?:gainers?|losers?|movers?|performers?)\b"
    r"|\b(?:gainers|losers|movers)\b"
    r"|\b(?:which|what) (?:\w+ )?(?:shares?|stocks?|coins?)\b.*"
    r"\b(?:up|down|rising|falling|gain\w*|los(?:t|ing)|moving)\b"
    r"|\bwhat(?: is|'s|s)? (?:happen(?:ed|ing|s)|going on|new|up) ?(?:today|now|in the world|right now)?(?: \?)? $"
)
#: "Why is TCS up today?" What was reported is all that can be said about it.
_REPORTED = re.compile(
    r"\bwhy (?:is|are|was|were|has|have|did|does|do)\b.*\b(?:up|down|high|low|higher|lower|red|green|ris\w+|rose|"
    r"fall\w*|fell|drop\w*|crash\w*|jump\w*|gain\w*|los(?:e|t|ing)|mov\w+|surg\w+|plung\w+|climb\w*|sink\w*|sank)\b"
    r"|\b(?:rbi|sebi|fomc|fed(?! up)|federal reserve|reserve bank|ecb|european central bank|bank of england)\b"
    r"|\b(?:events?|(?:economic|news|event) calendar|important dates?)\b"
)

_ANALYSIS = (
    "trend", "market_structure", "support_resistance", "momentum", "volatility", "volume", "multi_timeframe",
    "regime_detection", "indicator_confluence", "technical_signal_validation", "intermarket_relationships",
    "statistical_analysis", "anomaly_detection", "news_and_events",
)  # fmt: skip

TASKS: tuple[TaskKind, ...] = (
    TaskKind("help", "Say what you can ask", False, (), (), _HELP),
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
        "account",
        "Show how the paper account is doing",
        False,
        ("exposure_monitoring", "drawdown_monitoring", "concentration_risk", "execution_quality"),
        (
            "my profit",
            "my loss",
            "my gain",
            "my p&l",
            "my pnl",
            "p&l",
            "pnl",
            "profit and loss",
            "my balance",
            "my holding",
            "my orders",
            "my trades",
        ),
        _OWN,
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
            "how do i buy",
            "how do i sell",
            "how can i buy",
            "how can i sell",
            "how to buy",
            "how to sell",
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
        _ADVICE,
    ),  # fmt: skip
    TaskKind(
        "news",
        "Show what was reported",
        False,
        ("news_and_events", "anomaly_detection"),
        ("news", "headline", "announce", "press release"),
        _REPORTED,
    ),
    # Chosen when a question is about "the market" and names no instrument.
    TaskKind("market_overview", "Show the markets of today", False, ("global_market_monitoring",), (), _TODAY),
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


#: "Please buy 10 TCS", "Close all my positions", "Alert me at 3,500": a deed is asked for, not an answer.
_POLITE = re.compile(
    r"^(?:(?:ok|okay|now|just|jarvis|hey|hi|please|pls|kindly|can you|could you|will you|would you|i want you to|"
    r"i want to|i would like to|i'd like to|go ahead and|let us|let's)[ ,]+)+"
)
_DEEDS = (
    ("alert", re.compile(
        r"(?:alert|notify|remind|warn|inform) me\b|(?:tell me|let me know) (?:when|if|once|as soon as)\b"
        r"|(?:set|create|make|add|put) (?:an? |the |up an? )?(?:price )?(?:alert|alarm|reminder|notification)\b")),
    ("position", re.compile(
        r"(?:close|exit)(?! (?:price|strateg|plan|to|at|of|or|and|time)\w*\b)\b|square[ -]?off\b|liquidate\b"
        r"|cancel\b|(?:modify|move|change|raise|lower|set|put|add|remove) (?:an? |the |my )*(?:stop|target|order|limit)"
        r"\b")),
    ("order", re.compile(
        r"(?:buy|sell|short|purchase)(?![ -](?:or|and|signal|price|pressure|zone|side|term|position)\w*\b)\b"
        r"|(?:place|book|make|send|submit|execute|put in) (?:an? |the |my )*(?:\w+ )?(?:order|trade)\b")),
)  # fmt: skip


def deed_in(question: str) -> str | None:
    """What a request wants done: "order", "position", or "alert". Nothing here can do any of it.

    "Buy TCS?" with a question mark asks for advice. "Can you buy TCS?" asks for the deed.
    """
    text = " ".join(question.lower().split())
    polite = _POLITE.match(text)
    rest = text[polite.end() :] if polite else text
    if text.endswith("?") and polite is None:
        return None
    return next((name for name, form in _DEEDS if form.match(rest)), None)


_OF_A_DEED = {"order": "execution", "position": "account", "alert": "help"}


def classify(question: str, instrument: str | None = None) -> str:
    """The first kind of task whose words or form the question has, or else a look at the market."""
    text = f" {' '.join(re.sub('[?!.,]+(?= |$)', ' ', question.lower()).split())}{' ?' if '?' in question else ''} "
    deed = deed_in(question)
    if deed is None and (
        (meaning_in(question) and not is_priced(question)) or (how_to(question) and not _names(question))
    ):
        return "help"
    if deed is None and asks_hours(question):
        return "market_overview"
    kind = _OF_A_DEED.get(deed or "") or _kind_of(text)
    if instrument is None and task(kind).needs_instrument and re.search(r"\bmarkets?\b", text) and not _names(question):
        return "market_overview"
    return kind


def _names(question: str) -> bool:
    return instrument_in(question) is not None


def _kind_of(text: str) -> str:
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
    if kind == "news" and instrument is None:
        return []  # the headlines alone are the answer
    special: tuple[str, ...] = ()
    if instrument is not None and kind in ("market_analysis", "trade_idea", "news"):
        special = MARKET_AGENTS.get(get_instrument(instrument).category, ())
    return list(dict.fromkeys([*special, *chosen.agents]))
