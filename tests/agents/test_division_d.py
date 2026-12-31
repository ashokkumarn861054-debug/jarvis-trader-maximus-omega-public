"""One behaviour test per market microstructure agent. Order books and trades are built by hand."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pytest

from core.contracts.market import OrderBookSnapshot, TradePrint
from core.contracts.vocabulary import Timeframe
from core.exceptions import InsufficientDataError, NoMarketDataError
from services.agents.framework import NotApplicable
from tests.support.agents import NOW, FakeData, populate, prices, run, walk


def book(bids: list[tuple[float, float]], asks: list[tuple[float, float]], seconds: int = 0) -> OrderBookSnapshot:
    return OrderBookSnapshot("BTCUSD", tuple(bids), tuple(asks), "test source", NOW + timedelta(seconds=seconds))


def test_order_book_reads_the_heavier_side_and_the_wall() -> None:
    data = FakeData()
    data.books["BTCUSD"] = [book([(99, 40), (98, 2), (97, 2)], [(101, 2), (102, 2), (103, 2)])]
    out = run("order_book", data, "BTCUSD")
    assert out.data["book"]["imbalance"] == pytest.approx((44 - 6) / 50)
    assert out.data["walls"] == [{"side": "buyers", "price": 99, "quantity": 40}]
    with pytest.raises(NoMarketDataError):
        run("order_book", FakeData(), "BTCUSD")


def test_liquidity_notices_that_trading_has_become_harder() -> None:
    series = walk("RELIANCE.NS", 260, volatility=0.01)
    thinner = np.where(np.arange(260) >= 239, series.volumes / 5, series.volumes)
    out = run("liquidity", FakeData(prices("RELIANCE.NS", series.closes, volumes=thinner)))
    assert out.data["against_past"] > 2
    assert out.data["one_percent_of_day"] == pytest.approx(out.data["daily_value"] * 0.01)


def test_order_flow_imbalance_adds_up_growing_bids() -> None:
    data = FakeData()
    data.books["BTCUSD"] = [book([(99, 1 + i)], [(101, 3)], seconds=i) for i in range(4)]
    out = run("order_flow_imbalance", data, "BTCUSD")
    assert out.data["imbalance"] == pytest.approx(3.0)  # one unit of new bids between each pair of books
    assert (out.data["samples"], out.data["seconds"]) == (4, 3.0)
    data.books["BTCUSD"] = data.books["BTCUSD"][:1]
    with pytest.raises(InsufficientDataError):
        run("order_flow_imbalance", data, "BTCUSD")


def test_volume_delta_says_when_it_is_only_an_estimate() -> None:
    closes = np.linspace(100, 130, 100)
    out = run("cumulative_volume_delta", FakeData(prices("RELIANCE.NS", closes, highs=closes, lows=closes - 1)))
    assert out.data["measured"] is False
    assert out.data["last_20"] == pytest.approx(1.0)  # every bar closed at its high


def test_trade_flow_separates_buyers_from_sellers() -> None:
    data = FakeData()
    data.prints["BTCUSD"] = [
        TradePrint(str(i), 100.0, 3.0 if i % 4 else 1.0, NOW + timedelta(seconds=i), bool(i % 4)) for i in range(40)
    ]
    out = run("trade_flow", data, "BTCUSD")
    assert out.data["flow"]["bought"] == 90
    assert out.data["flow"]["sold"] == 10
    assert out.data["per_minute"] == pytest.approx(40 / (39 / 60))


def test_market_impact_follows_the_square_root_law() -> None:
    out = run("market_impact", FakeData(walk("RELIANCE.NS", 120)), quantity=10_000)
    curve = out.data["curve"]
    assert curve["2x"] / curve["0.5x"] == pytest.approx(2.0)
    assert out.data["impact"] == curve["1x"]


def test_slippage_walks_the_real_book_and_otherwise_uses_a_model() -> None:
    data = FakeData(walk("BTCUSD", 120)).set_quote("BTCUSD", 99.0, 101.0)
    modelled = run("slippage_estimation", data, "BTCUSD", quantity=2)
    assert modelled.data["method"] == "model"
    assert modelled.data["enough_depth"] is None
    data.books["BTCUSD"] = [book([(99, 5)], [(101, 1), (103, 1)])]
    walked = run("slippage_estimation", data, "BTCUSD", quantity=2)
    assert walked.data["method"] == "order_book"
    assert walked.data["per_unit"] == pytest.approx(102 - 100)


def test_spread_analysis_prefers_the_quoted_spread() -> None:
    data = FakeData(walk("RELIANCE.NS", 120))
    assumed = run("spread_analysis", data)
    assert assumed.data["best_source"] == "assumed"
    assert any("no quote" in w for w in assumed.warnings)
    quoted = run("spread_analysis", data.set_quote("RELIANCE.NS", 99.9, 100.1))
    assert (quoted.data["best_source"], quoted.data["best"]) == ("quoted", pytest.approx(0.002))


def test_opening_gaps_are_counted_with_how_often_they_fill() -> None:
    closes = np.full(200, 100.0)
    opens = np.where(np.arange(200) % 10 == 9, 103.0, 100.0)
    highs, lows = np.maximum(opens, 100.5), np.full(200, 99.5)
    opens[-1], highs[-1] = 103.0, 103.0
    out = run("auction_dynamics", FakeData(prices("RELIANCE.NS", closes, opens=opens, highs=highs, lows=lows)))
    assert out.data["last_gap"] == pytest.approx(0.03)
    assert out.data["fill_rate"] == 1.0  # every earlier gap traded back to the close before it
    assert out.data["edges"] is None
    with pytest.raises(NotApplicable):
        run("auction_dynamics", FakeData(walk("BTCUSD", 200)), "BTCUSD")


def test_liquidity_sweep_reports_a_low_that_was_only_pierced() -> None:
    closes = np.tile(np.concatenate([np.linspace(110, 100, 10), np.linspace(101, 109, 9)]), 10)
    closes = np.concatenate([closes, [104, 101, 101]])
    lows = closes - 0.2
    lows[-2] = 97.0  # crosses the old lows and closes back above them
    out = run("liquidity_sweep", FakeData(prices("RELIANCE.NS", closes, lows=lows)))
    assert out.data["last_sweep"]["direction"] == 1
    assert out.stance is not None
    assert out.stance > 0


def test_execution_quality_measures_cost_against_the_price_asked() -> None:
    data = populate(FakeData(walk("RELIANCE.NS", 100)))
    out = run("execution_quality", data, None, timeframe=Timeframe.D1)
    assert out.data["orders"] == 2
    assert out.data["average_shortfall"] == pytest.approx((0.0005 + 0.0004) / 2)
    assert out.data["by_type"] == {"MARKET": pytest.approx(0.00045)}
