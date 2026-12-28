"""One behaviour test per strategy research agent. Back-tests run for real on prices built to order."""

from __future__ import annotations

import math
from datetime import timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from core.contracts.vocabulary import Timeframe
from services.agents.framework import NeedsInput, NotApplicable
from tests.support.agents import NOW, FakeData, path, prices, run, walk


def trends(seed: int, count: int = 1500, block: int = 120) -> np.ndarray:
    """Long climbs and falls, which is what trend rules are made for."""
    way = np.where((np.arange(count) // block) % 2 == 0, 0.004, -0.004)
    return way + np.random.default_rng(seed).normal(0, 0.008, count)


def back_and_forth(seed: int, count: int = 1500) -> np.ndarray:
    """A price that keeps returning to 100, which is what dip buying is made for."""
    rng = np.random.default_rng(seed)
    level = np.zeros(count)
    for i in range(1, count):
        level[i] = 0.85 * level[i - 1] + rng.normal(0, 0.015)
    return 100 * np.exp(level)


def test_trend_following_wins_more_per_trade_than_it_loses() -> None:
    out = run("trend_following_strategy", FakeData(path("RELIANCE.NS", trends(80))))
    assert out.data["win_to_loss"] > 1
    assert out.data["needed_win_rate"] == pytest.approx(1 / (1 + out.data["win_to_loss"]))
    assert out.data["evidence"] in {"some", "weak", "none"}


def test_momentum_places_the_strongest_share_first_in_its_group() -> None:
    names = ["HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "AXISBANK.NS", "KOTAKBANK.NS", "BAJFINANCE.NS", "TCS.NS"]
    others = [walk(n, 1000, volatility=0.008) for n in names]
    strong = path("RELIANCE.NS", np.random.default_rng(81).normal(0.004, 0.008, 1000))
    out = run("momentum_strategy", FakeData(strong, *others))
    assert (out.data["rank_now"], out.data["group_size"]) == (1, 8)


def test_mean_reversion_earns_on_a_price_that_returns() -> None:
    out = run("mean_reversion_strategy", FakeData(prices("RELIANCE.NS", back_and_forth(82))))
    assert out.data["unseen"]["return_pct"] > 0
    assert out.data["average_bars_held"] > 0
    assert out.data["by_condition"]


def test_breakout_counts_the_breakouts_that_failed() -> None:
    out = run("breakout_strategy", FakeData(prices("RELIANCE.NS", back_and_forth(83))))
    assert out.data["breakouts"] > 10
    assert out.data["false_share"] > 0.7  # in a range, most new highs come back


def test_scalping_is_refused_when_costs_eat_the_usual_move() -> None:
    quiet = run("scalping_strategy", FakeData(walk("RELIANCE.NS", 400, volatility=0.0002, timeframe=Timeframe.M5)))
    wild = run("scalping_strategy", FakeData(walk("RELIANCE.NS", 700, volatility=0.01, timeframe=Timeframe.M5)))
    assert (quiet.data["possible"], quiet.data["test"]) == (False, None)
    assert wild.data["possible"] is True
    assert wild.data["break_even_win_rate"] < quiet.data["break_even_win_rate"]


def test_intraday_finds_the_busiest_time_of_day() -> None:
    count, india = 1500, ZoneInfo("Asia/Kolkata")
    start = NOW - timedelta(minutes=15) * (count + 1)
    busy = np.array([(start + timedelta(minutes=15 * i)).astimezone(india).strftime("%H:%M") == "11:00"
                     for i in range(count)])  # fmt: skip
    rng = np.random.default_rng(84)
    moves = np.where(busy, rng.choice([-0.02, 0.02], count), rng.normal(0, 0.001, count))
    out = run("intraday_strategy", FakeData(path("RELIANCE.NS", moves, timeframe=Timeframe.M15)))
    assert out.data["busiest"] == "11:00"
    with pytest.raises(NotApplicable):
        run("intraday_strategy", FakeData(), "BTCUSD")


def test_swing_measures_how_much_happens_overnight() -> None:
    closes = back_and_forth(85)
    gaps = np.random.default_rng(86).normal(0, 0.03, len(closes))
    opens = np.concatenate([[closes[0]], closes[:-1]]) * np.exp(gaps)
    out = run("swing_strategy", FakeData(prices("RELIANCE.NS", closes, opens=opens)))
    assert out.data["overnight_share"] > 0.3
    assert out.data["best_holding"] in {1, 3, 5, 10, 15, None}


def test_position_trading_avoids_part_of_a_long_fall() -> None:
    rng = np.random.default_rng(87)
    moves = np.concatenate([rng.normal(0.002, 0.008, 1100), rng.normal(-0.003, 0.012, 400)])
    out = run("position_strategy", FakeData(path("RELIANCE.NS", moves)))
    assert out.data["fall_avoided"] > 5
    assert out.data["above_200_day"] is False


def test_option_strategies_price_the_positions_and_their_largest_loss() -> None:
    out = run("options_strategy", FakeData(walk("RELIANCE.NS", 500)), implied_volatility=0.3, days=30)
    assert out.data["volatility_used"] == {"value": 0.3, "source": "entered by you"}
    straddle = next(p for p in out.data["positions"] if p["position"] == "straddle")
    assert straddle["largest_loss"] == pytest.approx(straddle["net_premium"], rel=0.02)
    assert len(straddle["break_even"]) == 2


def test_futures_shows_what_one_contract_controls() -> None:
    series = walk("NIFTY50", 500)
    out = run("futures_strategy", FakeData(series), "NIFTY50", capital=10_000, days=30)
    value = float(series.closes[-1]) * 65
    assert out.data["contract"] == {"symbol": "NIFTYFUT", "units": 65}
    assert out.data["contract_value"] == pytest.approx(value)
    assert out.data["leverage"] == pytest.approx(value / 10_000)
    assert out.data["fair_price"] == pytest.approx(series.closes[-1] * math.exp((0.065 - 0.012) * 30 / 365), rel=1e-3)
    with pytest.raises(NotApplicable):
        run("futures_strategy", FakeData(), "RELIANCE.NS")


def test_pairs_trading_picks_the_tied_partner_and_refuses_the_same_share() -> None:
    base = 100 * np.exp(np.cumsum(np.random.default_rng(88).normal(0, 0.01, 1000)))
    tied = base * np.exp(np.random.default_rng(89).normal(0, 0.012, 1000))
    data = FakeData(
        prices("RELIANCE.NS", base), prices("HDFCBANK.NS", tied), walk("ICICIBANK.NS", 1000), walk("SBIN.NS", 1000)
    )
    out = run("pairs_trading_strategy", data)
    assert out.data["partner"] == "HDFCBANK.NS"
    assert out.data["related"] is True
    assert out.data["result"]["total_trades"] > 0
    assert out.data["tradable"] is False
    with pytest.raises(NeedsInput):
        run("pairs_trading_strategy", data, partner="RELIANCE.NS")


def test_portfolio_strategies_hold_the_group_in_four_ways() -> None:
    spreads = {"RELIANCE.NS": 0.03, "HDFCBANK.NS": 0.005, "ICICIBANK.NS": 0.02, "SBIN.NS": 0.025}
    data = FakeData(*(walk(n, 750, volatility=v) for n, v in spreads.items()))
    out = run("portfolio_strategy", data)
    by_name = {m["method"]: m for m in out.data["methods"]}
    assert set(by_name) == {"equal_weight", "inverse_volatility", "risk_parity", "minimum_variance"}
    assert by_name["minimum_variance"]["annual_volatility_pct"] < by_name["equal_weight"]["annual_volatility_pct"]
