"""The checks on a back-test: they accept a real effect, reject noise, and catch cheating."""

from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest

from core.contracts.vocabulary import DataClass
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.markets.instruments import get_instrument
from services.quantitative import indicators
from services.research.backtest import BacktestConfig
from services.research.lab import evaluate_strategy
from services.research.strategies import Signals, StrategyTemplate, get_template
from services.research.validation import (
    Trial,
    audit_look_ahead,
    audit_strategy,
    compare_with_market,
    cost_sensitivity,
    deflated_sharpe,
    luckiest_sharpe,
    probabilistic_sharpe,
    probability_of_overfitting,
    random_timing_test,
    sensitivity,
    sharpe_probability,
    walk_forward,
)
from tests.support.series import from_closes, walk_series

AAPL = get_instrument("AAPL")
CALENDAR = AAPL.calendar


def real(series):
    """Mark a series as coming from a file of real prices, so that the verdict does not stop at "simulated"."""
    return dataclasses.replace(series, data_class=DataClass.HISTORICAL_FILE, symbol="AAPL")


def trending(count=2500, *, seed=3, strength=0.4):
    """Prices whose moves really do continue, which a trend strategy should be able to use."""
    rng = np.random.default_rng(seed)
    moves, drift = np.empty(count), 0.0
    for i in range(count):
        drift = 0.97 * drift + rng.normal(0, 0.0012)
        moves[i] = drift * strength + rng.normal(0, 0.006)
    return real(from_closes(100 * np.exp(np.cumsum(moves)), volumes=np.full(count, 1e8), spread=0.004))


# Luck -----------------------------------------------------------------------------------------------------


def test_deflated_sharpe_matches_the_papers_example():
    """Bailey and Lopez de Prado (2014): 100 trials, 5 years of days, Sharpe 2.5, skew -3, kurtosis 10."""
    luck = luckiest_sharpe(math.sqrt(0.5 / 250), 100)
    assert luck == pytest.approx(0.1132, abs=1e-4)
    assert sharpe_probability(2.5 / math.sqrt(250), luck, 1250, -3.0, 10.0) == pytest.approx(0.9004, abs=1e-4)


def test_probability_of_skill_moves_the_right_way():
    rng = np.random.default_rng(2)
    noise = rng.normal(0, 0.01, 2000)
    noise -= noise.mean()
    assert probabilistic_sharpe(noise) == pytest.approx(0.5, abs=0.01)
    assert probabilistic_sharpe(noise + 0.001) > 0.99 > 0.01 > probabilistic_sharpe(noise - 0.001)
    assert probabilistic_sharpe(np.zeros(100)) == 0.5
    good = noise + 0.0006
    few = deflated_sharpe(good, [0.5, 0.9], 252)["probability_of_skill"]
    many = deflated_sharpe(good, list(rng.normal(0, 0.8, 200)), 252)["probability_of_skill"]
    assert few > many


def test_overfitting_is_near_one_half_for_noise_and_near_zero_for_a_real_effect():
    rng = np.random.default_rng(4)
    noise = [
        probability_of_overfitting(rng.normal(0, 0.01, (1000, 20)))["probability_of_overfitting"] for _ in range(12)
    ]
    assert 0.35 < float(np.mean(noise)) < 0.65
    skilled = rng.normal(0, 0.01, (1000, 20))
    skilled[:, 7] += 0.003
    assert probability_of_overfitting(skilled)["probability_of_overfitting"] < 0.02
    with pytest.raises(InvalidRequestError):
        probability_of_overfitting(noise[0] * np.ones((1000, 1)))
    with pytest.raises(InsufficientDataError):
        probability_of_overfitting(np.ones((50, 3)))


def test_random_timing_recognises_foresight_and_noise():
    series = walk_series(800, seed=12)
    moves = np.sign(np.append(np.diff(series.closes), 0.0))

    def foresight(s, _p, _c):
        return Signals(moves[: len(s)].astype(np.int8), np.full(len(s), 50.0))

    seer = StrategyTemplate("seer", "Seer", "test", "", "", foresight, warmup=1)
    result = Trial(series, AAPL, seer).run(None, 1, 800)
    assert random_timing_test(result, series)["p_value"] < 0.001
    values = []
    for seed in range(40):
        other = walk_series(800, seed=100 + seed)
        ran = Trial(other, AAPL, get_template("bollinger_reversion")).run(None, 60, 800)
        values.append(random_timing_test(ran, other)["p_value"])
    # On prices without a pattern the p-values should be spread evenly, so they average one half.
    assert 0.38 < float(np.mean(values)) < 0.62


# Unseen data ----------------------------------------------------------------------------------------------


def test_walk_forward_chooses_settings_before_seeing_the_test_period():
    """The old walk-forward never fitted anything. This one must not be influenced by what comes later."""
    series = walk_series(1400, seed=8, volatility=0.015)
    template = get_template("breakout_atr")
    first = walk_forward(Trial(series, AAPL, template), folds=3)
    split = int(np.searchsorted(series.epochs, int(np.datetime64(first.folds[1]["test_start"][:19], "s").astype(int))))
    changed = from_closes(
        np.concatenate([series.closes[:split], series.closes[split] * np.linspace(1, 3, 1400 - split)]),
        volumes=series.volumes, spread=0.006, seed=8,
    )  # fmt: skip
    mixed = dataclasses.replace(series, candles=series.candles[:split] + changed.candles[split:])
    second = walk_forward(Trial(mixed, AAPL, template), folds=3)
    assert [f["settings"] for f in first.folds[:2]] == [f["settings"] for f in second.folds[:2]]
    assert first.folds[0] == second.folds[0] and first.folds[1] != second.folds[1]
    assert len(first.returns) == sum(1 for _ in range(split, 1400)) + (split - _start(series, first))


def _start(series, result):
    stamp = int(np.datetime64(result.folds[0]["test_start"][:19], "s").astype(int))
    return int(np.searchsorted(series.epochs, stamp))


def test_costs_only_ever_hurt():
    trial = Trial(walk_series(900, seed=3), AAPL, get_template("ema_crossover"))
    params = trial.template.settings()
    rows = cost_sensitivity(trial, params, 110, 900)["runs"]
    returns = [r["return_pct"] for r in rows]
    assert returns == sorted(returns, reverse=True) and returns[0] > returns[-1]


def test_break_even_cost_is_between_the_runs_around_it():
    trial = Trial(trending(), AAPL, get_template("ema_crossover"), BacktestConfig(spread=0.4))
    out = cost_sensitivity(trial, trial.template.settings(), 110, 2500, (0.0, 1.0, 2.0, 4.0, 8.0))
    limit = out["break_even_cost_multiple"]
    before = max(r["cost_multiple"] for r in out["runs"] if r["return_pct"] > 0)
    assert limit is not None and before <= limit <= min(r["cost_multiple"] for r in out["runs"] if r["return_pct"] <= 0)


def test_sensitivity_varies_one_setting_at_a_time():
    trial = Trial(walk_series(700, seed=3), AAPL, get_template("ema_crossover"))
    params = trial.template.settings()
    rows = sensitivity(trial, params, 110, 700)["variations"]
    assert {r["setting"] for r in rows} == {"fast", "slow", "stop_atr"}
    assert all(r["value"] != params[r["setting"]] for r in rows)


def test_alpha_is_what_is_left_after_the_market():
    series = trending()
    result = Trial(series, AAPL, get_template("position_trend"), BacktestConfig()).run(None, 210, 2500)
    fit = compare_with_market(result)
    assert 0 < fit["beta"] < 1 and 0 <= fit["alpha_p_value"] <= 1


# Looking ahead --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["ema_crossover", "supertrend_follow", "bollinger_reversion", "breakout_atr", "swing_pullback"]
)
def test_the_templates_do_not_look_ahead(name):
    template = get_template(name)
    assert audit_strategy(template, template.settings(), walk_series(500, seed=6), CALENDAR)["passed"]


@pytest.mark.parametrize(
    "cheat",
    [
        lambda x: np.append(np.diff(x), 0.0),  # tomorrow's move
        lambda x: x - x.mean(),  # the average of the whole history
        lambda x: (x - x.min()) / (x.max() - x.min()),  # scaled with future extremes
        lambda x: np.convolve(x, np.ones(5) / 5, mode="same"),  # an average centred on the bar
        lambda x: indicators.sma(x[::-1], 10)[::-1],  # computed backwards
    ],
)
def test_common_ways_to_leak_the_future_are_caught(cheat):
    out = audit_look_ahead(lambda s: {"value": cheat(s.closes)}, walk_series(400, seed=6))
    assert not out["passed"] and out["problems"][0]["problem"] == "changed later"


def test_a_cheating_strategy_gets_no_credit():
    def signals(s, _p, _c):
        return Signals(np.sign(np.append(np.diff(s.closes), 0.0)).astype(np.int8), np.full(len(s), 5.0))

    template = StrategyTemplate("cheat", "Cheat", "test", "", "", signals, warmup=20)
    report = evaluate_strategy(real(walk_series(900, seed=1)), AAPL, template, tune=False)
    assert report["out_of_sample"]["sharpe_ratio"] > 5, "it looks wonderful"
    assert report["verdict"]["evidence"] == "none" and "future" in report["verdict"]["summary"]


# The verdict ----------------------------------------------------------------------------------------------


def test_random_prices_are_never_called_an_edge():
    """Forty honest evaluations on prices without any pattern. None may reach the level that supports paper trading."""
    levels = []
    for seed in range(20):
        series = real(walk_series(900, seed=1000 + seed))
        for name in ("breakout_atr", "bollinger_reversion"):
            levels.append(evaluate_strategy(series, AAPL, get_template(name), folds=2)["verdict"]["evidence"])
    assert "some" not in levels and levels.count("none") > len(levels) / 2


def test_a_real_effect_is_recognised():
    report = evaluate_strategy(trending(), AAPL, get_template("ema_crossover"), folds=3)
    outcome = {c["check"]: c["passed"] for c in report["checks"]}
    assert report["verdict"]["evidence"] in ("weak", "some")
    assert outcome["profit_on_unseen_data"] and outcome["walk_forward"] and outcome["unlikely_to_be_luck"]


def test_simulated_prices_prove_nothing():
    series = dataclasses.replace(trending(), data_class=DataClass.SIMULATED)
    verdict = evaluate_strategy(series, AAPL, get_template("ema_crossover"), tune=False)["verdict"]
    assert verdict["evidence"] == "none" and "simulated" in verdict["summary"]


def test_the_report_discloses_what_the_brief_requires():
    report = evaluate_strategy(real(walk_series(900, seed=1)), AAPL, get_template("breakout_atr"), folds=2)
    facts = report["disclosure"]
    for name in (
        "test_period", "instrument_universe", "data", "timeframe", "costs", "market_impact", "execution_model",
        "survivorship_control", "look_ahead_control", "limitations", "currency", "position_sizing", "short_selling",
    ):  # fmt: skip
        assert facts[name], name
    for name in (
        "return_pct", "annual_return_pct", "max_drawdown_pct", "sharpe_ratio", "sortino_ratio", "profit_factor",
        "win_rate", "average_win", "average_loss", "yearly_turnover", "exposure_pct", "value_at_risk_95_pct",
        "expected_shortfall_95_pct",
    ):  # fmt: skip
        assert name in report["out_of_sample"], name
    assert report["regimes"] and report["benchmark"] and report["costs"]["runs"] and report["trades"]
    assert len(report["equity_curve"]) <= 401
