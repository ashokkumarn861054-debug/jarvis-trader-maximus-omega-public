"""What every agent declares beside its calculation: its kind, version, limits, and what happens when it fails."""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Callable
from enum import StrEnum
from typing import Any


class Kind(StrEnum):
    """How an agent works. None of them asks a language model: those sit in the council and only read results."""

    #: The same input gives the same result, by fixed rules.
    DETERMINISTIC = "deterministic"
    #: It estimates or tests something, so its result comes with an uncertainty.
    STATISTICAL = "statistical"
    #: It learns from past bars and is judged on bars that it did not see.
    MACHINE_LEARNING = "machine_learning"


_STATISTICAL = frozenset({
    "fixed_income", "forex_market", "intermarket_relationships", "technical_signal_validation", "volatility",
    "statistical_analysis", "probability_modeling", "bayesian_inference", "hypothesis_testing", "correlation",
    "cointegration", "regression", "time_series", "mean_reversion_research", "statistical_arbitrage",
    "pairs_trading_research", "factor_modeling", "monte_carlo", "scenario_modeling", "regime_detection",
    "forecast_evaluation", "trade_flow", "market_impact", "slippage_estimation", "spread_analysis", "liquidity_sweep",
    "feature_selection", "drift_detection", "probability_calibration", "trend_following_strategy",
    "momentum_strategy", "mean_reversion_strategy", "breakout_strategy", "scalping_strategy", "intraday_strategy",
    "swing_strategy", "position_strategy", "options_strategy", "pairs_trading_strategy", "portfolio_strategy",
    "portfolio_allocation", "volatility_adjusted_risk", "value_at_risk", "conditional_value_at_risk",
    "expected_shortfall", "correlation_risk", "tail_risk", "limit_order_logic", "overfitting_detection",
})  # fmt: skip
_LEARNING = frozenset({
    "model_training", "model_evaluation", "hyperparameter_optimization", "xgboost_model", "random_forest_model",
    "deep_learning_model", "sequence_model", "transformer_model", "anomaly_detection", "clustering", "explainability",
    "data_leakage_detection",
})  # fmt: skip

#: An agent whose calculation changed gets a higher number here. All others are at the first one.
FIRST_VERSION = "1.0.0"
VERSIONS: dict[str, str] = {
    # Official feeds and dates, quotations of headlines, and which items are in doubt.
    "news_and_events": "1.1.0",
    # Reads the index that was asked about. Before, every question about an index was answered with the Nifty 50.
    "index_market": "1.1.0",
    # Say that an order cannot be split, where before they planned one part.
    "vwap_execution": "1.1.0",
    "twap_execution": "1.1.0",
}

_NEVER = "It does not place, change, or cancel an order, and it cannot change a limit or a permission."
_NON_GOALS = {
    "A": "It describes how markets moved. It does not say where they go next.",
    "B": "It reads the chart. It does not know news, results, or your own situation.",
    "C": "It measures the past. A pattern that was found is not a promise that it repeats.",
    "D": "It judges how a market can be traded, not whether the trade is a good idea.",
    "E": "It shows whether a model learned anything. Its output is not a signal to trade.",
    "F": "It judges a rule on past prices. It does not start trading that rule.",
    "G": "It measures risk. It does not say that a risk is acceptable to you.",
    "H": "It prepares and reviews execution. The order itself takes your own confirmation.",
    "I": "It watches this application. It repairs nothing and changes no setting by itself.",
    "J": "It looks for faults in the work of others. Finding none is not proof that there are none.",
}
#: After this many crashes or timeouts in a row, an agent rests for this long and is then tried once.
PAUSE_AFTER, PAUSE_SECONDS = 3, 300.0


def kind_of(agent_id: str) -> Kind:
    if agent_id in _LEARNING:
        return Kind.MACHINE_LEARNING
    return Kind.STATISTICAL if agent_id in _STATISTICAL else Kind.DETERMINISTIC


def version_of(agent_id: str) -> str:
    return VERSIONS.get(agent_id, FIRST_VERSION)


def fingerprint(run: Callable[..., Any]) -> str:
    """Identifies the code of the agent's own function, so that a stored result says what calculated it."""
    text = "\n".join(line.rstrip() for line in inspect.getsource(run).splitlines())
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def declaration(agent_id: str, division: str, run: Callable[..., Any], seconds: float, heavy: bool) -> dict[str, Any]:
    return {
        "version": version_of(agent_id),
        "code": fingerprint(run),
        "kind": kind_of(agent_id).value,
        "non_goals": [_NON_GOALS[division], _NEVER],
        "budget": {"seconds": seconds, "queue": "heavy" if heavy else "quick", "paid_calls": 0},
        "on_failure": {
            "missing_data": "It says what is missing. Nothing is put in its place.",
            "timeout_or_crash": "The other agents go on. It is not repeated, because it would give the same result.",
            "pause_after_failures_in_a_row": PAUSE_AFTER,
            "pause_seconds": PAUSE_SECONDS,
        },
        "record": {
            "table": "agent_runs",
            "holds": "who asked, instrument, result, sources, warnings, status, duration, and this version",
            "metrics": ["agent_runs_total", "agent_duration_ms"],
        },
    }
