"""One behaviour test per reviewing agent: each must notice what it is there to notice."""

from __future__ import annotations

from typing import Any

import pytest

from services.agents.framework import NotApplicable
from services.risk.policy import RiskPolicy
from tests.support.agents import FakeData, populate, run, walk


def experiment(**changes: Any) -> dict[str, Any]:
    """A saved strategy test that passed everything, to be spoilt by each test as needed."""
    return {
        "run_id": "exp_1", "kind": "strategy", "strategy": "ema_crossover", "instrument": "RELIANCE.NS",
        "is_real_data": True, "evidence": "some", "tuned": True, "split_at": "2025-01-01",
        "checks": [{"check": "real_data", "passed": True, "detail": "Real prices."}],
        "verdict": {"evidence": "some"}, "look_ahead": {"passed": True},
        "in_sample": {"sharpe_ratio": 1.2}, "out_of_sample": {
            "sharpe_ratio": 1.0, "return_pct": 12.0, "total_trades": 40, "max_drawdown_pct": 10.0,
        },
        "disclosure": {"costs": "Charges and spread.", "execution_model": "Filled at the next bar's open."},
        "luck": {"tuning": {"settings_tried": 9, "probability_of_skill": 0.97},
                 "overfitting": {"probability_of_overfitting": 0.2}},
        **changes,
    }  # fmt: skip


def saved(*rows: dict[str, Any]) -> FakeData:
    data = FakeData()
    data.experiment_rows = list(rows)
    data.repeated = {"same_result": True, "reasons": []}
    return data


def test_strategy_review_rejects_what_ran_on_simulated_prices() -> None:
    assert run("strategy_review", saved(experiment()), None).data["decision"] == "usable on paper"
    assert run("strategy_review", saved(experiment(is_real_data=False)), None).data["decision"] == "reject"
    few = experiment(out_of_sample={"sharpe_ratio": 1, "return_pct": 1, "total_trades": 5, "max_drawdown_pct": 40})
    out = run("strategy_review", saved(few), None)
    assert (out.data["decision"], len(out.data["reasons"])) == ("not proven", 2)
    with pytest.raises(NotApplicable):
        run("strategy_review", saved(), None)


def test_backtest_integrity_requires_the_same_numbers_again() -> None:
    assert run("backtest_integrity", saved(experiment()), None).data["passed"] is True
    data = saved(experiment())
    data.repeated = {"same_result": False, "reasons": ["The price history returned by the source has changed."]}
    out = run("backtest_integrity", data, None)
    assert (out.data["passed"], out.data["repeatable"]) == (False, False)
    assert out.warnings


def test_data_leakage_finds_no_skill_where_there_can_be_none() -> None:
    out = run("data_leakage_detection", FakeData(walk("RELIANCE.NS", 900)))
    assert out.data["leak_suspected"] is False
    assert out.data["gap_bars"] == 5
    assert 0.3 < out.data["skill_on_shuffled"] < 0.7


def test_overfitting_is_suspected_when_tuning_probably_picked_noise() -> None:
    clean = run("overfitting_detection", saved(experiment()), None)
    assert clean.data["overfitted"] is False
    spoiled = experiment(
        luck={"tuning": {"settings_tried": 50, "probability_of_skill": 0.4},
              "overfitting": {"probability_of_overfitting": 0.7}},
        out_of_sample={"sharpe_ratio": 0.1, "return_pct": 0, "total_trades": 40},
    )  # fmt: skip
    out = run("overfitting_detection", saved(spoiled), None)
    assert out.data["overfitted"] is True
    assert out.summary.count(";") == 2  # three separate signs


def test_survivorship_risk_depends_on_the_market_and_on_how_often_you_tried() -> None:
    data = saved(*(experiment(run_id=f"e{i}", instrument=f"S{i}") for i in range(12)))
    data.add(walk("BTCUSD", 100))
    out = run("survivorship_bias", data, "BTCUSD")
    assert (out.data["risk"], out.data["instruments_tested"], out.data["selection_warning"]) == ("high", 12, True)
    assert out.data["share_with_evidence"] == 1.0


def test_look_ahead_check_clears_every_built_in_strategy() -> None:
    out = run("look_ahead_bias", FakeData(walk("RELIANCE.NS", 700)))
    assert out.data["failed"] == []
    assert out.data["audited"] >= 8


def test_risk_policy_review_calls_a_very_loose_limit_dangerous() -> None:
    data = populate(FakeData())
    assert run("risk_policy_review", data, None).data["verdict"] == "sensible"
    data.account.policy = RiskPolicy(max_risk_per_trade_pct=0.1, max_daily_loss_pct=0.01)
    out = run("risk_policy_review", data, None)
    assert out.data["verdict"] == "dangerous"
    assert out.data["tighter_than_default"] == ["max_daily_loss_pct"]


def test_model_performance_needs_enough_forecasts_before_praising() -> None:
    data = populate(FakeData())
    row = {"probability_up": 0.8, "reference_price": 100.0, "outcome_price": 110.0}
    data.forecast_rows = [row] * 10
    assert run("model_performance_review", data, None).data["better_than_coin"] is None
    data.forecast_rows = [row] * 40
    out = run("model_performance_review", data, None)
    assert (out.data["better_than_coin"], out.data["hit_rate"]) == (True, 1.0)
    assert "No AI model is set up" in out.summary


def test_trading_permissions_flag_a_key_that_can_trade_forever() -> None:
    data = populate(FakeData())
    data.parts["keys"] = [
        {"name": "bot", "scopes": "read,demo", "revoked": False, "expires_at": None},
        {"name": "old", "scopes": "read,demo", "revoked": True, "expires_at": None},
    ]
    out = run("trading_permission_review", data, None)
    assert [k["name"] for k in out.data["keys_that_can_trade"]] == ["bot"]
    assert (out.data["agents_can_place_orders"], out.data["real_money_locked"]) == (False, True)
    assert out.warnings == ["An API key that can trade never expires."]


def test_independent_verification_agrees_and_catches_a_wrong_balance() -> None:
    data = populate(FakeData(walk("RELIANCE.NS", 400)))
    out = run("independent_verification", data)
    assert out.data["all_agree"] is True
    assert len(out.data["checks"]) == 5
    data.account.portfolio_data["balance"] = 1.0
    assert run("independent_verification", data).data["all_agree"] is False
