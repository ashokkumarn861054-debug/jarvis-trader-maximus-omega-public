"""The laboratory: experiments are stored, private, repeatable, and needed before a strategy moves on."""

from __future__ import annotations

import numpy as np
import pytest

from core.exceptions import InsufficientDataError, InvalidRequestError, NoMarketDataError, NotFoundError
from services.quantitative.regimes import Regime
from services.research.backtest import BacktestConfig
from services.research.lab import LabRequest, StrategyLab
from tests.support.database import add_user
from tests.support.series import random_walk
from tests.support.trading import USER, make_desk

SYMBOL = "RELIANCE.NS"


def trend_closes(count=1200, seed=3):
    rng = np.random.default_rng(seed)
    drift, moves = 0.0, np.empty(count)
    for i in range(count):
        drift = 0.97 * drift + rng.normal(0, 0.0012)
        moves[i] = 0.5 * drift + rng.normal(0, 0.006)
    return 1000 * np.exp(np.cumsum(moves))


@pytest.fixture
def desk():
    desk = make_desk()
    desk.provider.set_closes(SYMBOL, "D1", trend_closes().tolist(), volume=1e7)
    return desk


@pytest.fixture
def lab(desk):
    return StrategyLab(desk.db, desk.market, clock=desk.clock)


def request(**changes):
    return LabRequest(**{"instrument": SYMBOL, "bars": 1000, "folds": 2, **changes})


def test_an_experiment_is_stored_and_can_be_read_back(lab, desk):
    out = lab.run(USER, request(strategy="breakout_atr"))
    assert out["run_id"].startswith("exp_") and out["is_real_data"] and out["request"]["bars"] == 1000
    assert lab.experiment(USER, out["run_id"])["out_of_sample"] == out["out_of_sample"]
    row = lab.experiments(USER)[0]
    assert row["run_id"] == out["run_id"] and row["evidence"] in ("none", "weak", "some") and "trades" not in row
    add_user(desk.db, "user_2")
    assert lab.experiments("user_2") == []
    with pytest.raises(NotFoundError):
        lab.experiment("user_2", out["run_id"])


def test_repeating_gives_the_same_numbers_and_notices_changed_data(lab, desk):
    out = lab.run(USER, request(strategy="ema_crossover", tune=False))
    again = lab.repeat(USER, out["run_id"])
    assert again["same_result"] and again["same_data"] and again["same_code"] and again["reasons"] == []
    closes = trend_closes()
    closes[600:] *= 1.05
    desk.provider.set_closes(SYMBOL, "D1", closes.tolist(), volume=1e7)
    desk.market.clear_cache()
    changed = lab.repeat(USER, out["run_id"])
    assert not changed["same_data"] and "history" in changed["reasons"][0]


def test_a_custom_rule_is_tested_like_any_other_strategy(lab):
    rules = {"entry_rule": "close > sma(close, 50)", "exit_rule": "close < sma(close, 50)"}
    out = lab.run(USER, request(strategy="custom_rule", params=rules))
    assert out["settings"]["entry_rule"] == rules["entry_rule"] and out["out_of_sample"]["total_trades"] > 0
    assert out["look_ahead"]["passed"] and out["walk_forward"]["total_folds"] == 2
    with pytest.raises(InvalidRequestError):
        lab.run(USER, request(strategy="custom_rule", params={**rules, "exit_rule": "__import__('os')"}))


def test_no_result_is_made_up_when_there_are_no_prices(lab):
    with pytest.raises(NoMarketDataError):
        lab.run(USER, request(instrument="TCS.NS"))
    with pytest.raises((InsufficientDataError, NoMarketDataError)):
        lab.run(USER, request(strategy="position_trend", bars=250))
    assert lab.experiments(USER) == []


def test_comparison_allows_for_the_number_of_strategies(lab):
    out = lab.compare(USER, SYMBOL, bars=1000)
    assert out["luck"]["settings_tried"] == len(out["entries"]) >= 9
    assert out["entries"][0]["strategy_id"] == out["best_risk_adjusted_strategy"]
    assert "scalping_reversion" in out["skipped"] and "bar sizes" in out["skipped"]["scalping_reversion"]


def test_portfolio_and_pair_experiments(lab, desk):
    for i, name in enumerate(("TCS.NS", "INFY.NS", "HDFCBANK.NS")):
        desk.provider.set_closes(name, "D1", (20 * random_walk(900, seed=70 + i)).tolist(), volume=1e6)
    out = lab.portfolio(USER, ["TCS.NS", "INFY.NS", "HDFCBANK.NS"], bars=800)
    assert out["kind"] == "portfolio" and "failed companies" in out["survivorship_control"]
    pair = lab.pair(USER, "TCS.NS", "INFY.NS", bars=800)
    assert pair["kind"] == "pair" and pair["cointegration"] and pair["tradable"] is False
    assert {e["kind"] for e in lab.experiments(USER)} == {"portfolio", "pair"}
    with pytest.raises(InvalidRequestError):
        lab.portfolio(USER, ["TCS.NS"])
    with pytest.raises(InvalidRequestError):
        lab.repeat(USER, pair["run_id"])


def test_versions_count_up_and_keep_their_settings(lab):
    first = lab.save_version(USER, " My  trend ", "ema_crossover", {"fast": 5})
    second = lab.save_version(USER, "My trend", "ema_crossover", {"fast": 8})
    assert (first["name"], first["version"], second["version"]) == ("My trend", 1, 2)
    assert first["fingerprint"] != second["fingerprint"]
    assert [v["version"] for v in lab.versions(USER)] == [2, 1]
    with pytest.raises(InvalidRequestError):
        lab.save_version(USER, "  ", "ema_crossover")


def test_a_strategy_needs_evidence_to_move_on(lab, desk):
    saved = lab.save_version(USER, "Trend", "ema_crossover", {"fast": 10, "slow": 25})
    with pytest.raises(InvalidRequestError, match="experiment"):
        lab.set_stage(USER, saved["id"], "paper")
    other = lab.run(USER, request(strategy="breakout_atr", tune=False))
    with pytest.raises(InvalidRequestError, match="different"):
        lab.set_stage(USER, saved["id"], "tested", other["run_id"])
    proof = lab.run(USER, request(strategy="ema_crossover", params={"fast": 10, "slow": 25}, tune=False))
    assert proof["verdict"]["evidence"] != "none"
    assert lab.set_stage(USER, saved["id"], "tested", proof["run_id"])["stage"] == "tested"
    moved = lab.set_stage(USER, saved["id"], "paper", proof["run_id"])
    assert moved["stage"] == "paper" and proof["run_id"] in moved["notes"]
    add_user(desk.db, "user_2")
    with pytest.raises(NotFoundError):
        lab.set_stage("user_2", saved["id"], "retired")


def test_losing_or_simulated_tests_do_not_count(desk):
    desk.provider.set_closes(SYMBOL, "D1", (10 * random_walk(1200, seed=2)).tolist(), volume=1e7)
    lab = StrategyLab(desk.db, desk.market, clock=desk.clock)
    saved = lab.save_version(USER, "Band", "bollinger_reversion")
    dear = BacktestConfig(spread=300.0)
    proof = lab.run(USER, request(strategy="bollinger_reversion", tune=False, config=dear))
    assert proof["verdict"]["evidence"] == "none"
    with pytest.raises(InvalidRequestError, match="does not support"):
        lab.set_stage(USER, saved["id"], "paper", proof["run_id"])
    assert lab.candidates_for(USER, SYMBOL, "D1", Regime.RANGING) == []


def test_strategies_are_offered_only_where_their_trades_worked(lab):
    out = lab.run(USER, request(strategy="ema_crossover", params={"fast": 3, "slow": 10}, tune=False))
    for regime in Regime:
        offered = lab.candidates_for(USER, SYMBOL, "D1", regime)
        here = out["regimes"].get(regime.value, {})
        assert bool(offered) == (here.get("trades", 0) >= 10 and here["average_r"] > 0)
    assert any(lab.candidates_for(USER, SYMBOL, "D1", r) for r in Regime)


@pytest.mark.parametrize("bad", [{"bars": 10}, {"bars": 10**6}, {"in_sample_ratio": 0.99}, {"folds": 1}])
def test_request_limits(bad):
    with pytest.raises(InvalidRequestError):
        request(**bad)


def test_costs_can_be_changed_and_are_recorded(lab):
    config = BacktestConfig(spread=5.0, initial_capital=500_000.0)
    out = lab.run(USER, request(strategy="ema_crossover", tune=False, config=config))
    assert out["request"]["config"]["spread"] == 5.0 and "a spread of 5" in out["disclosure"]["costs"]
