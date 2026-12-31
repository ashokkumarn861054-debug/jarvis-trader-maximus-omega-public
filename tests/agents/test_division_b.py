"""One behaviour test per technical analysis agent, on price shapes built to order."""

from __future__ import annotations

import math

import numpy as np
import pytest

from core.contracts.vocabulary import Timeframe
from services.agents.framework import NotApplicable
from services.quantitative import indicators as ind
from tests.support.agents import FakeData, path, prices, ramp, run, walk


def leg(start: float, stop: float, count: int) -> np.ndarray:
    return np.linspace(start, stop, count + 1)[1:]


def test_trend_reads_direction_from_a_straight_climb_and_fall() -> None:
    up = run("trend", FakeData(ramp("RELIANCE.NS", 400, 0.004)))
    down = run("trend", FakeData(ramp("RELIANCE.NS", 400, -0.004)))
    assert up.data["trending"] is True
    assert (up.data["averages_in_order"], down.data["averages_in_order"]) == (1, -1)
    assert up.stance == pytest.approx(1.0)
    assert down.stance == pytest.approx(-1.0)


def test_support_and_resistance_sit_at_the_turning_points() -> None:
    closes = 105 + 5 * np.sin(2 * math.pi * np.arange(200) / 20)
    out = run("support_resistance", FakeData(prices("RELIANCE.NS", closes, wick=0.001)))
    assert out.data["support"]["price"] == pytest.approx(100, abs=0.5)
    assert out.data["resistance"]["price"] == pytest.approx(110, abs=0.5)
    assert out.data["support"]["touches"] >= 3


def test_market_structure_sees_higher_highs_and_lows() -> None:
    i = np.arange(200)
    out = run("market_structure", FakeData(prices("RELIANCE.NS", 100 + 0.3 * i + 3 * np.sin(2 * math.pi * i / 16))))
    assert out.data["trend"] == "uptrend"
    assert out.stance is not None
    assert out.stance > 0


def test_price_action_reads_a_narrow_inside_bar() -> None:
    closes = np.full(40, 100.0)
    highs, lows = closes + 1, closes - 1
    highs[-2], lows[-2] = 105, 95
    highs[-1], lows[-1], closes[-1] = 100.0, 99.0, 99.99
    out = run("price_action", FakeData(prices("RELIANCE.NS", closes, highs=highs, lows=lows)))
    assert out.data["bar_kind"] == "inside"
    assert out.data["narrowest_of_seven"] is True
    assert out.data["close_position"] == pytest.approx(0.99)


def test_candlestick_names_a_bullish_engulfing_after_a_fall() -> None:
    closes = np.concatenate([100 + np.sin(np.arange(130)), [100, 98, 96, 94, 92, 90, 88, 92]])
    opens = np.concatenate([[closes[0]], closes[:-1]])
    opens[-1] = 87.9
    out = run("candlestick", FakeData(prices("RELIANCE.NS", closes, opens=opens)))
    assert "bullish_engulfing" in [p["name"] for p in out.data["patterns"]]
    assert all(r["proven"] is False for r in out.data["track_record"] if r["cases"] < 20)


def test_multi_timeframe_agrees_when_all_climb_and_warns_when_one_is_missing() -> None:
    frames = [Timeframe.D1, Timeframe.W1, Timeframe.MN1]
    out = run("multi_timeframe", FakeData(*(ramp("RELIANCE.NS", 100, 0.01, timeframe=f) for f in frames)))
    assert out.data["agreement"] == 1.0
    assert out.stance == pytest.approx(1.0)
    partial = run("multi_timeframe", FakeData(*(ramp("RELIANCE.NS", 100, 0.01, timeframe=f) for f in frames[:2])))
    assert set(partial.data["directions"]) == {"D1", "W1"}
    assert any("MN1" in w for w in partial.warnings)


def test_momentum_reports_a_stretched_climb() -> None:
    out = run("momentum", FakeData(walk("RELIANCE.NS", 300, drift=0.01, volatility=0.005)))
    assert out.data["rsi"] > 70
    assert out.data["stretched"] is True
    assert out.stance is not None
    assert out.stance > 0.3


def test_volatility_ranks_a_wild_patch_above_the_calm_past() -> None:
    rng = np.random.default_rng(1)
    moves = np.concatenate([rng.normal(0, 0.003, 400), rng.normal(0, 0.03, 40)])
    out = run("volatility", FakeData(path("RELIANCE.NS", moves)))
    assert out.data["percentile"] > 0.85
    assert out.data["clustered"] is True
    calm = run("volatility", FakeData(path("RELIANCE.NS", moves[:400])))
    assert out.data["yearly"] > 3 * calm.data["yearly"]
    assert out.data["forecast"]["yearly"] > 3 * calm.data["forecast"]["yearly"]


def test_volatility_forecast_uses_garch_only_when_it_wins_on_unseen_bars() -> None:
    rng = np.random.default_rng(7)
    moves, variance = np.empty(900), 1e-4
    for i in range(900):
        moves[i] = rng.normal(0, math.sqrt(variance))
        variance = 1e-5 + 0.1 * moves[i] ** 2 + 0.8 * variance
    found = run("volatility", FakeData(path("RELIANCE.NS", moves)), bars=900).data["forecast"]
    assert found["method"] == ("garch" if found["garch_loss"] < found["weighted_average_loss"] else "weighted_average")
    assert found["method"] == "garch", "the series was made by a GARCH process"
    assert found["tested_bars"] > 200
    assert run("volatility", FakeData(path("RELIANCE.NS", moves[:200]))).data["forecast"] is None


def test_volume_confirms_a_climb_bought_in_size() -> None:
    moves = np.random.default_rng(2).normal(0.004, 0.01, 200)
    volumes = np.where(moves > 0, 3e6, 1e6)
    out = run("volume", FakeData(path("RELIANCE.NS", moves, volumes=volumes)))
    assert out.data["rising_share"] > 0.6
    assert out.data["confirms"] is True
    with pytest.raises(NotApplicable):
        run("volume", FakeData(path("RELIANCE.NS", moves, volumes=np.zeros(200))))


def test_vwap_is_anchored_on_daily_bars_and_per_session_inside_the_day() -> None:
    daily = run("vwap", FakeData(ramp("RELIANCE.NS", 100, 0.003)))
    assert (daily.data["kind"], daily.data["above"]) == ("anchored", True)
    minutes = FakeData(ramp("RELIANCE.NS", 200, 0.0005, timeframe=Timeframe.M15))
    assert run("vwap", minutes, timeframe=Timeframe.M15).data["kind"] == "session"


def test_volume_profile_finds_the_price_where_shares_changed_hands() -> None:
    closes = np.concatenate([np.full(100, 105.0), leg(105, 120, 50)])
    volumes = np.concatenate([np.full(100, 5e6), np.full(50, 1e4)])
    out = run("volume_profile", FakeData(prices("RELIANCE.NS", closes, volumes=volumes)))
    assert out.data["busiest_price"] == pytest.approx(105, abs=0.5)
    assert out.data["position"] == "above"


def test_market_profile_finds_the_price_where_time_was_spent() -> None:
    closes = np.concatenate([np.full(120, 100.0), leg(100, 115, 20)])
    out = run("market_profile", FakeData(prices("RELIANCE.NS", closes)))
    assert out.data["fairest_price"] == pytest.approx(100, abs=0.6)
    assert out.data["first_hour"] is None


def test_breakout_detection_sees_a_close_beyond_the_range_on_volume() -> None:
    closes = np.concatenate([np.tile([99.5, 100.5], 40), [106.0]])
    volumes = np.concatenate([np.full(80, 1e6), [4e6]])
    out = run("breakout_detection", FakeData(prices("RELIANCE.NS", closes, volumes=volumes)))
    assert out.data["breakout"]["direction"] == 1
    assert out.data["convincing"] is True
    assert out.data["range_high"] < 101


def test_reversal_detection_counts_a_stretched_price() -> None:
    closes = np.concatenate([np.tile([99.8, 100.2], 100), [103.0, 106.0, 110.0]])
    out = run("reversal_detection", FakeData(prices("RELIANCE.NS", closes)))
    assert any("deviations from its average" in sign for sign in out.data["signs_down"])
    assert out.data["signs_up"] == []


def test_chart_pattern_finds_a_confirmed_double_bottom() -> None:
    closes = np.concatenate(
        [np.full(40, 110.0), leg(110, 90, 20), leg(90, 100, 12), leg(100, 90, 12), leg(90, 104, 14)]
    )
    out = run("chart_pattern", FakeData(prices("RELIANCE.NS", closes, wick=0.001)))
    assert out.data["active"]["name"] == "double_bottom"
    assert out.data["active"]["confirmed"] is True
    assert out.stance is not None
    assert out.stance > 0


def test_indicator_confluence_does_not_count_the_same_evidence_twice() -> None:
    out = run("indicator_confluence", FakeData(walk("RELIANCE.NS", 300, drift=0.01, volatility=0.004)))
    assert out.data["agreement"] == 1.0
    assert 1 <= out.data["independent_votes"] < len(out.data["votes"])


def test_signal_check_finds_a_signal_that_really_was_followed_by_rises() -> None:
    cycle = np.concatenate([np.full(15, -0.01), np.full(15, 0.01)])
    moves = np.tile(cycle, 50) + np.random.default_rng(4).normal(0, 0.001, 1500)
    series = path("RELIANCE.NS", moves)
    out = run("technical_signal_validation", FakeData(series), signal="rsi_below_30", bars=1500)
    rsi = ind.rsi(series.closes)
    onsets = sum(bool(rsi[i] < 30 and not rsi[i - 1] < 30) for i in range(200, 1500 - 10))
    assert out.data["cases"] == pytest.approx(onsets, abs=1)
    assert out.data["average_after"] > out.data["usual"]
    assert out.data["useful"] is True
