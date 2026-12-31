"""The laboratory: experiments are stored, private, repeatable, and needed before a strategy moves on."""

from __future__ import annotations

import dataclasses
import zlib

import numpy as np
import pytest
from sqlalchemy import select

from core.contracts.vocabulary import DataClass
from core.exceptions import InsufficientDataError, InvalidRequestError, NoMarketDataError, NotFoundError
from infrastructure.database.models import DataSnapshotRecord, HoldoutLookRecord
from services.market_data.providers.base import ProviderError
from services.quantitative.regimes import Regime
from services.research.backtest import BacktestConfig
from services.research.lab import LabRequest, StrategyLab
from services.research.records import keep_prices, stored_prices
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
    assert changed["used_stored_prices"] and changed["same_result"], "the prices of the first run were kept"
    desk.provider.failure = ProviderError("The source is away.")
    desk.market.clear_cache()
    away = lab.repeat(USER, out["run_id"])
    assert away["same_result"] and away["same_data"] is None and "could not be asked" in away["reasons"][0]


def test_prices_are_kept_once_and_come_back_exactly(lab, desk):
    first = lab.run(USER, request(strategy="ema_crossover", tune=False))
    second = lab.run(USER, request(strategy="breakout_atr", tune=False))
    assert first["snapshots"] == second["snapshots"] == [first["data_fingerprint"]]
    with desk.db.session() as db:
        kept = db.execute(select(DataSnapshotRecord)).scalars().all()
        assert [k.fingerprint for k in kept] == first["snapshots"] and kept[0].bars == 1000
        series = stored_prices(db, first["data_fingerprint"])
        original = desk.market.get_candles(SYMBOL, "D1", 1000)
        assert series.candles == original.candles and series.provenance() == original.provenance()
        # Damaged prices are not used, because they no longer match their fingerprint.
        raw = bytearray(zlib.decompress(kept[0].content))
        raw[-8:] = np.float64(1.0).tobytes()
        kept[0].content = zlib.compress(bytes(raw))
        db.flush()
        assert stored_prices(db, first["data_fingerprint"]) is None
        assert stored_prices(db, "unknown") is None


def test_buyer_volume_is_kept_too(desk):
    prices = desk.market.get_candles(SYMBOL, "D1", 50)
    prices = dataclasses.replace(prices, taker_buy_volume=tuple(float(i) for i in range(50)))
    with desk.db.session() as db:
        mark = keep_prices(db, [prices, prices])[0]
        assert stored_prices(db, mark).taker_buy_volume == prices.taker_buy_volume


def test_every_other_setting_on_the_same_bars_is_counted_for_each_person(lab, desk):
    def before(user=USER, **changes) -> int:
        return lab.run(user, request(tune=False, **changes))["luck"]["same_unseen_data"]["other_settings_before"]

    assert before(params={"fast": 5, "slow": 20}) == 0
    assert before(params={"fast": 5, "slow": 20}) == 0, "the same test again is not another look"
    assert before(params={"fast": 6, "slow": 20}) == 1
    assert before(strategy="breakout_atr") == 2
    assert before(params={"fast": 6, "slow": 20}, bars=600) == 2, "a shorter test looks at some of the same bars"
    compared = lab.compare(USER, SYMBOL, bars=1000)
    assert compared["luck"]["settings_tried"] > len(compared["entries"])
    assert before(params={"fast": 7, "slow": 20}) >= 3 + len(compared["entries"]) - 2
    add_user(desk.db, "user_2")
    assert before("user_2", params={"fast": 6, "slow": 20}) == 0


def test_simulated_tests_do_not_use_up_real_data(desk):
    desk.provider.capabilities = dataclasses.replace(desk.provider.capabilities, data_class=DataClass.SIMULATED)
    lab = StrategyLab(desk.db, desk.market, clock=desk.clock)
    lab.run(USER, request(strategy="breakout_atr", tune=False))
    with desk.db.read_session() as db:
        assert db.execute(select(HoldoutLookRecord)).first() is None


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


def test_a_test_without_a_trade_says_why(lab, desk):
    future = "NIFTYFUT"
    desk.provider.set_closes(future, "D1", (25 * trend_closes()).tolist(), volume=1e7)

    def tried(**settings):
        out = lab.run(USER, request(instrument=future, config=BacktestConfig(**settings)))
        return out["out_of_sample"]["total_trades"], out["verdict"]["summary"]

    # One contract is worth more than 10 lakh. With more money, its stop is still a risk that has to be allowed.
    trades, says = tried(initial_capital=1_000_000)
    assert trades == 0 and "says nothing about the strategy" in says and "more than this starting money can buy" in says
    trades, says = tried(initial_capital=10_000_000, risk_per_trade=0.0001)
    assert trades == 0 and "would risk more than you allow for one trade" in says
    trades, says = tried(initial_capital=10_000_000)
    assert trades > 0 and "No trade" not in says

    everyone = lab.compare(USER, future, bars=1000, config=BacktestConfig(initial_capital=1_000_000))
    assert {row["oos_trades"] for row in everyone["entries"]} == {0}
    assert everyone["no_trade"].startswith("No strategy made a trade") and "Start with more" in everyone["no_trade"]
    assert lab.compare(USER, SYMBOL, bars=1000)["no_trade"] is None

    desk.provider.set_closes(future, "D1", (25 * trend_closes()).tolist(), volume=10)
    desk.market.clear_cache()
    trades, says = tried(initial_capital=10_000_000)
    assert trades == 0 and "too large a share of what is traded in a day" in says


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
