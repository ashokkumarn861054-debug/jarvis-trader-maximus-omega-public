"""One behaviour test per quantitative research agent, on samples whose statistics are known by construction."""

from __future__ import annotations

import math
from datetime import timedelta

import numpy as np
import pytest

from core.contracts.vocabulary import Timeframe
from core.exceptions import InsufficientDataError
from services.quantitative import montecarlo
from tests.support.agents import NOW, FakeData, path, prices, ramp, run, walk


def noise(seed: int, count: int, spread: float = 0.01) -> np.ndarray:
    return np.random.default_rng(seed).normal(0, spread, count)


def test_statistical_analysis_tells_memory_from_noise() -> None:
    shocks = noise(5, 600)
    echo = shocks.copy()
    for i in range(1, len(echo)):
        echo[i] += 0.5 * echo[i - 1]
    assert run("statistical_analysis", FakeData(path("RELIANCE.NS", echo))).data["has_memory"] is True
    assert run("statistical_analysis", FakeData(path("RELIANCE.NS", shocks))).data["has_memory"] is False


def test_probability_of_target_before_stop_follows_the_distances() -> None:
    data = FakeData(path("RELIANCE.NS", noise(6, 600)))
    even = run("probability_modeling", data, target=0.04, stop=0.04).data
    near = run("probability_modeling", data, target=0.02, stop=0.06).data
    assert 0.5 < even["break_even"] < 0.6, "half, and a little more for the costs"
    assert even["target_first"] == pytest.approx(even["stop_first"], abs=0.06)
    assert 0.75 < near["break_even"] < 0.85
    assert near["target_first"] > near["stop_first"]


def test_bayesian_updating_becomes_sure_of_a_rising_market() -> None:
    out = run("bayesian_inference", FakeData(path("RELIANCE.NS", noise(8, 500) + 0.004)))
    assert out.data["chance_above_half"] > 0.99
    assert out.data["chance_positive_average"] > 0.99
    assert 0 < out.data["believed_average"] < 0.004  # pulled towards "no edge" by the starting belief


def test_calendar_effects_keeps_only_the_weekday_that_is_really_weak() -> None:
    count = 700
    start = (NOW - timedelta(days=count + 1)).replace(hour=0, minute=0)
    monday = np.array([(start + timedelta(days=i)).weekday() == 0 for i in range(count)])
    out = run("hypothesis_testing", FakeData(path("RELIANCE.NS", noise(9, count, 0.005) - 0.02 * monday)))
    assert "Monday" in out.data["survivors"]
    worst = min(out.data["effects"], key=lambda r: r["difference"])
    assert (worst["claim"], worst["difference"] < -0.015) == ("Monday", True)
    quiet = run("hypothesis_testing", FakeData(path("RELIANCE.NS", noise(9, count, 0.005))))
    assert quiet.data["survivors"] == []


def test_correlation_ranks_peers() -> None:
    base = noise(10, 300)
    data = FakeData(
        path("RELIANCE.NS", base), path("HDFCBANK.NS", base + noise(11, 300, 0.002)),
        path("ICICIBANK.NS", noise(12, 300)),
    )  # fmt: skip
    out = run("correlation", data)
    assert out.data["peers"][0]["symbol"] == "HDFCBANK.NS"
    assert out.data["best_spread"] == "ICICIBANK.NS"


def test_cointegration_finds_the_share_tied_to_this_one() -> None:
    base = np.log(100) + np.cumsum(noise(13, 500))
    tied = prices("HDFCBANK.NS", np.exp(base + noise(14, 500, 0.008)))
    data = FakeData(prices("RELIANCE.NS", np.exp(base)), tied, walk("ICICIBANK.NS", 500))
    out = run("cointegration", data, bars=500)
    assert out.data["partner"]["symbol"] == "HDFCBANK.NS"
    assert out.data["partner"]["hedge_ratio"] == pytest.approx(1.0, abs=0.1)
    assert out.data["partner"]["hedge_ratio_recent"] == pytest.approx(1.0, abs=0.15)
    assert "drifted" not in out.summary


def test_market_regression_recovers_beta() -> None:
    market = noise(15, 400)
    data = FakeData(path("NIFTY50", market), path("RELIANCE.NS", 1.5 * market + noise(16, 400, 0.003)))
    out = run("regression", data)
    assert out.data["beta"] == pytest.approx(1.5, abs=0.05)
    assert out.data["explained"] > 0.9
    assert out.stance == 0.0  # no extra return was built in


def test_time_series_claims_no_edge_on_a_random_walk() -> None:
    series = walk("RELIANCE.NS", 700)
    out = run("time_series", FakeData(series), bars=700, bars_ahead=5)
    low, high = out.data["forecast"]["range_80"]
    assert low < series.closes[-1] < high
    assert out.data["has_edge"] is False
    assert out.stance == 0.0


def test_mean_reversion_is_recognised_only_where_the_price_returns() -> None:
    shocks = noise(17, 800)
    level = np.zeros(800)
    for i in range(1, 800):
        level[i] = 0.8 * level[i - 1] + shocks[i]
    back = run("mean_reversion_research", FakeData(prices("RELIANCE.NS", 100 * np.exp(level))), bars=800)
    wander = run("mean_reversion_research", FakeData(walk("RELIANCE.NS", 800)), bars=800)
    assert back.data["returns_to_average"] == "yes"
    assert back.data["half_life_bars"] == pytest.approx(3.1, abs=1.5)
    assert wander.data["returns_to_average"] != "yes"


def test_statistical_arbitrage_sees_a_share_that_ran_ahead_of_its_peers() -> None:
    common = noise(18, 250)
    peers = ["HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "AXISBANK.NS", "KOTAKBANK.NS", "BAJFINANCE.NS"]
    own = common + noise(19, 250, 0.002)
    own[-3:] += 0.05
    data = FakeData(
        path("RELIANCE.NS", own), *(path(s, common + noise(20 + i, 250, 0.004)) for i, s in enumerate(peers))
    )
    out = run("statistical_arbitrage", data)
    assert out.data["score"] > 1.5  # positive: the share is dear against its peers
    assert out.data["factors"] >= 1
    assert out.data["explained"] > 0.5


def test_pair_search_keeps_the_pair_that_stayed_together() -> None:
    level = 100 * np.exp(np.cumsum(noise(30, 300)))
    twin = prices("HDFCBANK.NS", level * np.exp(noise(31, 300, 0.003)))
    data = FakeData(prices("RELIANCE.NS", level), twin, walk("ICICIBANK.NS", 300), walk("SBIN.NS", 300))
    out = run("pairs_trading_research", data)
    assert out.data["tested"] == 6
    assert "RELIANCE.NS and HDFCBANK.NS" in out.data["stable"]


def test_factor_model_explains_a_share_that_is_its_group() -> None:
    peers = ["HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "AXISBANK.NS", "KOTAKBANK.NS", "BAJFINANCE.NS", "TCS.NS"]
    common = noise(40, 260)
    moves = [common + noise(41 + i, 260, 0.003) for i in range(len(peers))]
    own = np.mean(moves, axis=0) + noise(60, 260, 0.001)
    data = FakeData(path("RELIANCE.NS", own), *(path(s, m) for s, m in zip(peers, moves, strict=True)))
    out = run("factor_modeling", data)
    assert out.data["group_size"] == 7
    assert out.data["explained"] > 0.95
    assert out.data["loadings"]["market"]["loading"] == pytest.approx(1.0, abs=0.05)


def test_monte_carlo_keeps_the_fat_tail_that_a_bell_curve_loses() -> None:
    rng = np.random.default_rng(50)
    moves = np.where(rng.random(1000) < 0.02, -0.08, rng.normal(0, 0.005, 1000))
    out = run("monte_carlo", FakeData(path("RELIANCE.NS", moves)), bars=1000, bars_ahead=5)
    assert out.data["difference"] < -0.01


def test_monte_carlo_follows_todays_swings_and_shows_its_record(monkeypatch: pytest.MonkeyPatch) -> None:
    moves = np.concatenate([noise(53, 900, 0.005), noise(54, 100, 0.03)])
    data = FakeData(path("RELIANCE.NS", moves))
    out = run("monte_carlo", data, bars=1000, bars_ahead=5)
    assert out.data["today"]["percentiles"]["5"] < 1.5 * out.data["replayed"]["percentiles"]["5"] < 0
    assert f"{abs(out.data['today']['percentiles']['5']):.1%}" in out.summary
    assert out.data["track_record"]["periods"] > 50
    record = {"promised": 0.9, "periods": 100, "held": 70, "share": 0.7, "verdict": "too_narrow"}
    monkeypatch.setattr(montecarlo, "range_record", lambda *_: record)
    warned = run("monte_carlo", data, bars=1000, bars_ahead=5)
    assert "only 70%" in warned.summary and "too narrow" in warned.warnings[0]


def test_what_if_scenario_scales_with_beta() -> None:
    market = noise(51, 400)
    data = FakeData(path("NIFTY50", market), path("RELIANCE.NS", 2 * market + noise(52, 400, 0.002)))
    out = run("scenario_modeling", data, market_move=-0.1)
    assert out.data["expected"] == pytest.approx(math.expm1(2 * math.log1p(-0.1)), abs=0.01)
    low, high = out.data["range_90"]
    assert low < out.data["expected"] < high


def test_regime_detection_names_a_trend() -> None:
    out = run("regime_detection", FakeData(ramp("RELIANCE.NS", 500, 0.005)))
    assert out.data["regime"]["primary"] == "trending"
    assert out.stance == pytest.approx(0.4)


def test_forecast_evaluation_scores_only_real_outcomes() -> None:
    row = {
        "model": "drift", "data_class": "end_of_day", "probability_up": 0.9, "reference_price": 100.0,
        "outcome_price": 105.0, "interval_low": 95.0, "interval_high": 110.0,
    }  # fmt: skip
    data = FakeData()
    data.forecast_rows = [
        row, {**row, "probability_up": 0.1, "outcome_price": 90.0}, {**row, "outcome_price": None},
        {**row, "data_class": "simulated", "outcome_price": 1.0},
    ]  # fmt: skip
    out = run("forecast_evaluation", data, None, timeframe=Timeframe.D1)
    assert (out.data["scored"], out.data["waiting"]) == (2, 2)
    assert out.data["brier"] == pytest.approx(0.01)
    assert out.data["inside_range"] == 0.5
    data.forecast_rows = [{**row, "outcome_price": None}]
    with pytest.raises(InsufficientDataError):
        run("forecast_evaluation", data, None)
