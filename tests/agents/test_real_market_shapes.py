"""Prices of the shapes that real coins and currencies have: tiny prices, one rate a day, books full of crumbs.

Each case was seen in live data on 29 December 2026, where the agent gave a wrong, empty, or misleading answer.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from core.contracts.market import CandleSeries, OrderBookSnapshot, TradePrint, series_from_arrays
from core.contracts.vocabulary import DataClass, Timeframe
from services.agents.framework import AGENTS, AgentContext, AgentRequest, NotApplicable
from services.agents.tools import has_range, move_since, number, percent
from services.markets.calendars import target_holidays
from tests.support.agents import NOW, FakeData, path, prices, ramp, run, walk

DOGE = "DOGEUSD"


def book(symbol: str, bids: list[tuple[float, float]], asks: list[tuple[float, float]]) -> OrderBookSnapshot:
    return OrderBookSnapshot(symbol, tuple(bids), tuple(asks), "test source", NOW)


def dated(symbol: str, days: list[datetime], closes: np.ndarray, *, single_price: bool = False) -> CandleSeries:
    """Daily bars on the given trading dates."""
    wide = 0.0 if single_price else 0.003
    opens = closes if single_price else np.concatenate([[closes[0]], closes[:-1]])
    evenly = series_from_arrays(
        symbol, Timeframe.D1, opens, np.maximum(opens, closes) * (1 + wide), np.minimum(opens, closes) * (1 - wide),
        closes, source="test source", data_class=DataClass.END_OF_DAY,
    )  # fmt: skip
    candles = tuple(c.model_copy(update={"timestamp": d}) for c, d in zip(evenly.candles, days, strict=True))
    return replace(evenly, candles=candles)


def weekdays(count: int, end: datetime = datetime(2026, 6, 9, tzinfo=UTC)) -> list[datetime]:
    days, day = [], end
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def one_rate_a_day(symbol: str = "EURUSD", count: int = 600) -> CandleSeries:
    """What a central bank publishes: one price for each working day."""
    closes = 1.1 * np.exp(np.cumsum(np.random.default_rng(1).normal(0, 0.004, count)))
    return dated(symbol, weekdays(count), closes, single_price=True)


# Numbers in words -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "digits", "text"),
    [
        (0.0000002, 3, "0.00002%"), (0.0004, 0, "0.04%"), (0.005, 0, "0.5%"), (-0.0003, 1, "-0.03%"),
        (0.00000096, 3, "0.0001%"), (0.00096, 0, "0.1%"),
        (0.0, 3, "0.000%"), (1e-17, 1, "0.0%"), (-1e-17, 1, "0.0%"), (0.123, 1, "12.3%"), (None, 1, "unknown"),
        (float("nan"), 1, "unknown"),
    ],
)  # fmt: skip
def test_a_small_share_is_not_printed_as_nothing(value: float | None, digits: int, text: str) -> None:
    assert percent(value, digits) == text


def test_a_rounded_zero_has_no_minus_sign() -> None:
    assert (number(-0.001), number(-0.006), number(1234.5)) == ("0.00", "-0.01", "1,234.50")


def test_prices_of_a_cheap_coin_keep_their_decimals() -> None:
    closes = 0.047 + 0.002 * np.sin(2 * np.pi * np.arange(300) / 20)
    data = FakeData(prices(DOGE, closes, wick=0.001))
    for agent in ("support_resistance", "volume_profile", "market_profile", "breakout_detection", "time_series"):
        found = re.findall(r"0\.\d+", run(agent, data, DOGE).summary)
        assert [f for f in found if len(f) == 7], f"{agent} shows no price with five decimals: {found}"
        assert "0.05" not in found


# One price a day ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("agent", ["price_action", "candlestick", "liquidity_sweep", "auction_dynamics"])
def test_agents_that_read_ranges_refuse_bars_that_have_none(agent: str) -> None:
    series = one_rate_a_day()
    assert not has_range(series)
    assert has_range(walk("EURUSD", 300))
    with pytest.raises(NotApplicable, match="one price for each day"):
        run(agent, FakeData(series), "EURUSD")


def test_swing_does_not_call_a_daily_rate_a_night_move() -> None:
    out = run("swing_strategy", FakeData(one_rate_a_day()), "EURUSD")
    assert out.data["overnight_share"] is None
    assert "closed" not in out.summary
    coin = run("swing_strategy", FakeData(walk("BTCUSD", 700)), "BTCUSD")
    assert coin.data["overnight_share"] is None, "a market that never closes has no nights"


def test_the_spread_estimates_are_fractions_of_the_price() -> None:
    rng = np.random.default_rng(3)
    middle = 50_000 * np.exp(np.cumsum(rng.normal(0, 0.0005, 400)))
    series = prices("BTCUSD", middle * (1 + 0.002 * rng.choice([-1, 1], 400)))
    out = run("spread_analysis", FakeData(series), "BTCUSD")
    assert out.data["from_closes"] == pytest.approx(0.004, rel=0.2), "trades bounce 0.2% to each side"
    assert run("spread_analysis", FakeData(one_rate_a_day()), "EURUSD").data["from_highs_lows"] is None


def test_a_bar_with_one_trade_is_described_without_a_range() -> None:
    closes = np.full(40, 100.0) + np.arange(40) % 2
    highs, lows = closes + 1, closes - 1
    highs[-1] = lows[-1] = closes[-1]
    out = run("price_action", FakeData(prices("BTCUSD", closes, highs=highs, lows=lows, opens=closes)), "BTCUSD")
    assert "with a single price" in out.summary
    assert "unknown" not in out.summary


# Order books and trades -----------------------------------------------------------------------------------------


def test_the_order_book_says_what_share_each_side_holds() -> None:
    data = FakeData()
    data.books["BTCUSDT"] = [book("BTCUSDT", [(49_000.00, 3.0)], [(49_000.01, 1.0)])]
    text = run("order_book", data, "BTCUSDT").summary
    assert "buyers hold 75% of the size" in text
    assert "0.00002% of the price" in text
    data.books["BTCUSDT"] = [book("BTCUSDT", [(49_000.00, 2.0)], [(49_000.01, 2.0)])]
    assert "the same size" in run("order_book", data, "BTCUSDT").summary


def test_walls_are_the_few_largest_levels_and_not_everything_above_a_crumb() -> None:
    crumbs = [(100.0 - i, 0.001) for i in range(60)]
    normal = [(40.0 - i, 1.0 + i / 100) for i in range(30)]
    data = FakeData()
    data.books["BTCUSD"] = [book("BTCUSD", [*crumbs, *normal, (9.0, 20.0), (8.0, 50.0)], [(101.0, 1.0), (102.0, 1.0)])]
    walls = run("order_book", data, "BTCUSD").data["walls"]
    assert [w["quantity"] for w in walls] == [50.0, 20.0]


def test_trades_and_volume_name_the_side_that_was_eager() -> None:
    data = FakeData()
    data.prints["BTCUSD"] = [
        TradePrint(str(i), 100.0, 0.3 if i % 2 else 0.7, NOW + timedelta(seconds=10 * i), bool(i % 2))
        for i in range(40)
    ]
    text = run("trade_flow", data, "BTCUSD").summary
    assert "Sellers started 70% of the volume" in text
    assert "6.2 per minute" in text
    closes = np.linspace(130, 100, 100)
    falling = FakeData(prices("RELIANCE.NS", closes, highs=closes + 1, lows=closes))
    assert "Net selling was 100.0% of the volume" in run("cumulative_volume_delta", falling).summary


def test_slippage_is_measured_from_the_book_that_was_walked() -> None:
    """The quote is fetched first. In the time to the order book the price moved, which is not slippage."""
    data = FakeData(walk("BTCUSD", 120)).set_quote("BTCUSD", 99.0, 101.0)
    data.books["BTCUSD"] = [book("BTCUSD", [(109.0, 5.0)], [(111.0, 0.5), (113.0, 0.25)])]
    out = run("slippage_estimation", data, "BTCUSD", quantity=0.5)
    assert out.data["per_unit"] == pytest.approx(1.0)
    assert out.data["fraction"] == pytest.approx(1 / 110)
    assert "Buying 0.5 BTC" in out.summary
    short = run("slippage_estimation", data, "BTCUSD", quantity=2)
    assert short.data["enough_depth"] is False
    assert "holds only 0.75" in short.summary


def test_market_impact_uses_a_quantity_that_can_be_traded() -> None:
    series = prices("BTCUSD", walk("BTCUSD", 120).closes, volumes=np.full(120, 12.3456789))
    out = run("market_impact", FakeData(series), "BTCUSD")
    assert out.data["quantity"] == pytest.approx(0.12345)
    assert out.summary.startswith("0.12345 BTC is 1.00% of a usual day")


# Calendars and wording ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("symbol", ["AAPL", "EURUSD", "RELIANCE.NS", "BTCUSD"])
def test_daily_bars_are_checked_on_their_own_dates(symbol: str) -> None:
    """In New York the stamp of a daily bar, midnight UTC, is still the evening before."""
    days = weekdays(200) if symbol != "BTCUSD" else [datetime(2026, 6, 9, tzinfo=UTC) - timedelta(days=i)
                                                     for i in range(200)][::-1]  # fmt: skip
    closes = 100 * np.exp(np.cumsum(np.random.default_rng(4).normal(0, 0.01, 200)))
    out = run("data_quality_monitoring", FakeData(dated(symbol, days, closes)), symbol)
    assert out.data["stale"] is False
    assert len(out.data["missing_days"]) == 0
    gone = [d for i, d in enumerate(days) if i != 150]
    out = run("data_quality_monitoring", FakeData(dated(symbol, gone, np.delete(closes, 150))), symbol)
    assert out.data["missing_days"] == [days[150].date().isoformat()]
    assert "1 trading day is missing" in out.summary


def test_markets_are_compared_over_the_same_calendar_days() -> None:
    """Twenty-one bars are three weeks of Bitcoin and more than four of a share."""
    shares, coins = weekdays(80), [datetime(2026, 6, 9, tzinfo=UTC) - timedelta(days=i) for i in range(80)][::-1]
    jump = datetime(2026, 5, 16, tzinfo=UTC)  # 24 days before the last bar: 16 bars of a share, 24 of Bitcoin
    data = FakeData(
        dated("SPY", shares, np.where(np.array(shares) >= jump, 110.0, 100.0)),
        dated("BTCUSD", coins, np.where(np.array(coins) >= jump, 120.0, 100.0)),
    )
    out = run("global_market_monitoring", data, None)
    month = {m["symbol"]: m["month"] for m in out.data["moves"]}
    assert month == {"SPY": pytest.approx(0.1), "BTCUSD": pytest.approx(0.2)}
    series = dated("BTCUSD", coins, np.arange(1.0, 81.0))
    assert move_since(series, coins[69].timestamp()) == pytest.approx(80 / 70 - 1)
    assert np.isnan(move_since(series, coins[0].timestamp() - 1))


def test_sentences_agree_with_their_numbers() -> None:
    start = (NOW - timedelta(days=701)).replace(hour=0, minute=0)
    monday = np.array([(start + timedelta(days=i)).weekday() == 0 for i in range(700)])
    noise = np.random.default_rng(1).normal(0, 0.005, 700)
    out = run("hypothesis_testing", FakeData(path("RELIANCE.NS", noise - 0.003 * monday)))
    assert out.data["survivors"] == ["Monday"]
    assert "1 survives the test" in out.summary
    tails = run("statistical_analysis", FakeData(path("RELIANCE.NS", noise * np.exp(noise * 200)))).summary
    assert "tails fatter than in a normal distribution" in tails
    options = run("options_strategy", FakeData(walk("BTCUSD", 500)), "BTCUSD").summary
    assert "USD for each BTC" in options
    assert "INR for each share" in run("options_strategy", FakeData(walk("RELIANCE.NS", 500))).summary
    trend = run("trend_following_strategy", FakeData(ramp("RELIANCE.NS", 900, 0.001))).summary
    assert trend.startswith(("Moving-average crossover made", "Supertrend made"))


def test_central_bank_holidays_are_not_missing_days() -> None:
    """Currencies are traded on Easter Monday, but the central bank publishes no rates."""
    days = weekdays(400)
    closed = {day for year in (2024, 2025, 2026) for day in target_holidays(year)}
    published = [d for d in days if d.date() not in closed]
    holidays = len(days) - len(published)
    assert holidays >= 8
    closes = 1.1 * np.exp(np.cumsum(np.random.default_rng(6).normal(0, 0.004, len(published))))
    series = dated("EURUSD", published, closes, single_price=True)
    traded = run("data_quality_monitoring", FakeData(series), "EURUSD").data
    assert len(traded["missing_days"]) == holidays, "from any other source these days are gaps"
    official = run("data_quality_monitoring", FakeData(replace(series, source="ecb")), "EURUSD").data
    assert official["missing_days"] == []


def test_holidays_of_a_year_without_a_table_are_not_missing_days() -> None:
    """The holidays of the Indian exchange are loaded from 2026 on. In 2025 it was closed on 14 weekdays."""
    days = [d for d in weekdays(300) if (d.year, d.month, d.day) not in {(2025, 10, 2), (2025, 12, 25), (2026, 4, 3)}]
    closes = 100 * np.exp(np.cumsum(np.random.default_rng(8).normal(0, 0.01, len(days))))
    out = run("data_quality_monitoring", FakeData(dated("RELIANCE.NS", days, closes)))
    assert (out.data["missing_days"], out.data["quality"]) == ([], "good")
    gone = [i for i, d in enumerate(days) if (d.year, d.month, d.day) == (2026, 4, 7)]
    series = dated("RELIANCE.NS", [d for i, d in enumerate(days) if i not in gone], np.delete(closes, gone))
    assert run("data_quality_monitoring", FakeData(series)).data["missing_days"] == ["2026-04-07"]


def test_the_prices_of_a_group_are_fetched_side_by_side() -> None:
    """On a new installation each history is downloaded first, and 23 of them in a row took too long."""

    class Slow(FakeData):
        def bars(self, symbol: str, timeframe: Timeframe, count: int) -> CandleSeries:
            time.sleep(0.1)
            return super().bars(symbol, timeframe, count)

    symbols = ["RELIANCE.NS", "TCS.NS", "INFY.NS", "ITC.NS", "SBIN.NS", "LT.NS", "CIPLA.NS", "HDFCBANK.NS"]
    data = Slow(*(walk(s, 300) for s in symbols if s != "ITC.NS"))
    context = AgentContext(
        AGENTS["equity_market"], AgentRequest("user_1", None, Timeframe.D1, 300), data, NOW, threading.Event()
    )
    start = time.perf_counter()
    found = context.group(symbols)
    assert time.perf_counter() - start < 0.6, "one after the other they take 0.8 seconds"
    assert list(found) == [s for s in symbols if s != "ITC.NS"], "the order stays the same"
    assert set(context.missing) == {"ITC.NS"}


def test_the_central_bank_calendar_follows_easter() -> None:
    dates = {day.isoformat() for day in target_holidays(2026)}
    assert dates == {"2026-01-01", "2026-04-03", "2026-04-06", "2026-05-01", "2026-12-25", "2026-12-26"}


def test_a_coin_is_not_compared_with_itself_in_another_currency() -> None:
    dollars = walk("BTCUSD", 400)
    data = FakeData(
        dollars, replace(dollars, symbol="BTCUSDT"), walk("SPY", 400), walk("GLD", 400), walk("ETHUSDT", 400)
    )
    for agent in ("regression", "scenario_modeling"):
        with pytest.raises(NotApplicable, match="no separate market index"):
            run(agent, data, "BTCUSDT")
    assert run("regression", data, "ETHUSDT").data
    links = run("intermarket_relationships", data, "BTCUSDT").data["links"]
    assert {link["symbol"] for link in links} == {"SPY", "GLD"}


# Answers that must not contradict themselves --------------------------------------------------------------------


def test_the_two_readings_of_volatility_are_told_apart() -> None:
    rng = np.random.default_rng(9)
    moves = np.concatenate([rng.normal(0, 0.006, 200), rng.normal(0, 0.05, 150), rng.normal(0, 0.006, 150)])
    closes = 100 * np.exp(np.cumsum(moves))
    opens = np.concatenate([[closes[0]], closes[:-1]])
    wick = np.where(np.arange(500) < 480, 0.004, 0.2)
    wide = prices(
        "BTCUSD", closes, highs=np.maximum(opens, closes) * (1 + wick), lows=np.minimum(opens, closes) / (1 + wick)
    )
    out = run("regime_detection", FakeData(wide), "BTCUSD")
    assert out.data["agree"] is False
    assert out.summary.startswith("Market condition: high volatility.")
    assert "fits its calm times" in out.summary
    assert "The two readings disagree" in out.summary
    assert "disagree" not in run("regime_detection", FakeData(path("BTCUSD", moves)), "BTCUSD").summary


def test_indicators_without_a_common_direction_are_not_said_to_point_somewhere() -> None:
    split = run(
        "indicator_confluence", FakeData(path("BTCUSD", np.random.default_rng(1).normal(0, 0.01, 400))), "BTCUSD"
    )
    assert split.summary.startswith("The 4 families do not agree on a direction.")
    united = run("indicator_confluence", FakeData(walk("BTCUSD", 300, drift=0.01, volatility=0.004)), "BTCUSD")
    assert "families point up" in united.summary


@pytest.mark.parametrize(("newest", "word"), [(0.03, "higher"), (0.01, "higher"), (0.003, "about the same")])
def test_the_volatility_forecast_is_compared_with_the_present(newest: float, word: str) -> None:
    calm, last = np.random.default_rng(1).normal(0, 0.01, 480), np.random.default_rng(2).normal(0, newest, 20)
    out = run("volatility", FakeData(path("BTCUSD", np.concatenate([calm, last]))), "BTCUSD")
    assert f"The forecast for the next bar is {word}" in out.summary
    change = out.data["forecast"]["yearly"] / out.data["yearly"]
    assert (change > 1.25) if word == "higher" else (0.8 <= change <= 1.25)


def test_changing_volatility_is_not_taken_for_memory() -> None:
    """Calm and wild times alone made one coin in three look as if its past returns helped to predict the next."""
    found = 0
    for seed in range(40):
        rng = np.random.default_rng(1000 + seed)
        moves, variance = np.empty(500), 1e-4
        for i in range(500):
            moves[i] = rng.standard_t(4) * np.sqrt(variance / 2)
            variance = 2e-6 + 0.15 * moves[i] ** 2 + 0.83 * variance
        out = run("statistical_analysis", FakeData(path("BTCUSD", moves)), "BTCUSD")
        found += out.data["has_memory"]
        assert ("say nothing about the next one" in out.summary) is not out.data["has_memory"]
    assert found <= 6


def test_fairly_priced_options_give_no_position_an_edge() -> None:
    """A wild two months in a calm year made the covered call look like free money."""
    rng = np.random.default_rng(5)
    for first, last in ((0.012, 0.04), (0.04, 0.012)):
        series = path("BTCUSD", np.concatenate([rng.normal(0.002, first, 440), rng.normal(0, last, 60)]))
        spot, usual = float(series.closes[-1]), last * np.sqrt(30)
        out = run("options_strategy", FakeData(series), "BTCUSD")
        assert "no position has an edge" in out.summary
        for position in out.data["positions"]:
            assert abs(position["average_result"]) < 0.05 * usual * spot, position["position"]
    dear = run("options_strategy", FakeData(series), "BTCUSD", implied_volatility=1.4)
    assert dear.data["best_average"] == "covered_call"
    assert "the covered call has the best average result" in dear.summary
    cheap = run("options_strategy", FakeData(series), "BTCUSD", implied_volatility=0.2)
    assert cheap.data["best_average"] == "straddle"


def test_a_target_as_far_as_the_stop_is_worth_nothing_without_a_trend() -> None:
    out = run("probability_modeling", FakeData(path("BTCUSD", np.random.default_rng(3).normal(0.004, 0.05, 700))),
              "BTCUSD", target=0.1, stop=0.1, bars_ahead=30)  # fmt: skip
    # Prices are checked at the close of each bar, so both sides are passed by a little.
    assert abs(out.data["expected_value"]) < 0.004


# Prices that are pure chance ------------------------------------------------------------------------------------

COINS = ("BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "ADAUSD", "DOGEUSD")


def chance(seed: int, count: int) -> np.ndarray:
    """Returns without any pattern except that calm and wild times alternate, as they do in every market."""
    rng, moves, variance = np.random.default_rng([seed, 9]), np.empty(count), 1e-4
    for i in range(count):
        moves[i] = rng.standard_t(4) * np.sqrt(variance / 2)
        variance = 2e-6 + 0.10 * moves[i] ** 2 + 0.88 * variance
    return moves


def coins_by_chance(seed: int, count: int = 900) -> FakeData:
    """Six coins that follow one market and have nothing else in common."""
    market = chance(seed, count)
    return FakeData(*(path(c, 0.9 * market + 0.6 * chance(100 * seed + i + 1, count)) for i, c in enumerate(COINS)))


@pytest.mark.parametrize(
    ("agent", "claim", "allowed", "runs"),
    [
        ("statistical_arbitrage", "tradeable", 4, 20), ("pairs_trading_research", "stable", 3, 20),
        ("mean_reversion_research", "returns_to_average", 4, 20), ("bayesian_inference", None, 4, 20),
        ("regime_detection", "recent_change", 3, 12), ("clustering", "clear", 0, 4),
        ("statistical_analysis", "has_memory", 3, 20), ("probability_calibration", "useful_after", 2, 12),
        ("technical_signal_validation", "useful", 3, 20), ("time_series", "has_edge", 1, 20),
        ("cointegration", "partner", 4, 20),
    ],
)  # fmt: skip
def test_agents_do_not_see_patterns_in_chance(agent: str, claim: str | None, allowed: int, runs: int) -> None:
    """On such prices several agents used to claim something: one of them in 95% of cases."""
    claims = 0
    for seed in range(1, runs + 1):
        out = run(agent, coins_by_chance(seed), "ETHUSD", bars=500)
        if claim is None:
            claims += abs(out.stance or 0.0) * (out.confidence or 0.0) > 0.25
            continue
        value = out.data[claim]
        if isinstance(value, dict):
            value = value.get("changed", value.get("passes_1pct"))
        claims += value not in (False, None, [], "no clear answer")
    assert claims <= allowed, f"{claims} claims in {runs} runs about pure chance"


def test_a_share_that_really_returns_to_its_peers_is_still_found() -> None:
    market = chance(3, 500)
    gap = np.zeros(500)
    for i, shock in enumerate(np.random.default_rng(4).normal(0, 0.01, 500)):
        gap[i] = (0.75 * gap[i - 1] if i else 0.0) + shock
    data = FakeData(path("ETHUSD", market + np.diff(gap, prepend=0.0)))
    data.add(*(path(c, market + 0.3 * chance(50 + i, 500)) for i, c in enumerate(COINS) if c != "ETHUSD"))
    out = run("statistical_arbitrage", data, "ETHUSD")
    assert out.data["tradeable"] is True
    assert out.data["half_life_bars"] < 6
    assert "such gaps halve in about" in out.summary


def test_a_pair_found_by_searching_needs_stronger_proof() -> None:
    searched = [run("pairs_trading_strategy", coins_by_chance(seed), "ETHUSD").data["related"] for seed in range(1, 25)]
    assert sum(searched) <= 6, "five partners are tried, so about one in ten looks related by luck"


# Plans for orders -----------------------------------------------------------------------------------------------


def test_the_plans_split_an_order_that_can_be_split() -> None:
    quarters = walk("BTCUSD", 1000, timeframe=Timeframe.M15)
    data = FakeData(walk("BTCUSD", 60), quarters).set_quote("BTCUSD", 100.0, 100.02)
    for agent in ("vwap_execution", "twap_execution"):
        out = run(agent, data, "BTCUSD")
        quantities = [part["quantity"] for part in out.data["schedule"]]
        assert len(quantities) > 1, agent
        assert sum(quantities) == pytest.approx(0.001)
    assert " UTC; the largest" in run("vwap_execution", data, "BTCUSD").summary


def test_slippage_without_a_quantity_is_for_a_usual_private_order() -> None:
    data = FakeData(walk("BTCUSD", 120)).set_quote("BTCUSD", 49_999.0, 50_001.0)
    data.books["BTCUSD"] = [book("BTCUSD", [(49_999.0, 5.0)], [(50_001.0, 5.0)])]
    assert "Buying 0.2 BTC" in run("slippage_estimation", data, "BTCUSD").summary


def test_a_falling_year_does_not_make_waiting_look_clever() -> None:
    """Bitcoin had halved, so every wait would have been cheaper. That is the trend and not a good limit price."""
    for trend in (-0.004, 0.004):
        for side in ("buy", "sell"):
            data = FakeData(walk("BTCUSD", 500, drift=trend, volatility=0.02))
            out = run("limit_order_logic", data, "BTCUSD", side=side, days=3)
            assert out.data["suggested_price"] is None
            assert out.summary.startswith("No limit price was clearly better than trading at once.")
    steady = run("limit_order_logic", FakeData(ramp("BTCUSD", 400, 0.01)), "BTCUSD", side="buy", days=3)
    assert steady.data["suggested_price"] is None


def test_a_market_order_needs_a_live_price() -> None:
    series = one_rate_a_day()
    price = float(series.closes[-1])
    data = FakeData(series).set_quote("EURUSD", price, price, data_class=DataClass.END_OF_DAY)
    out = run("market_order_safeguards", data, "EURUSD")
    assert out.data["safe"] is False
    assert any("one price a day" in problem for problem in out.data["problems"])


def test_the_order_check_names_the_order() -> None:
    data = FakeData(walk("BTCUSD", 100))
    data.preview = {"decision": {"approved": True, "reasons": [], "checks": []}, "would_fill_now": True}
    assert "accept this order to buy 0.00025 BTC." in run("order_validation", data, "BTCUSD", quantity=0.00025).summary
    data.preview = {"decision": {"approved": False, "reasons": ["Too large."], "checks": []}}
    text = run("order_validation", data, "BTCUSD", side="sell", quantity=2).summary
    assert "refuse this order to sell 2 BTC: Too large." in text
