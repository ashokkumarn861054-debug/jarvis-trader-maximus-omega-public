"""Charges and fill rules, checked against amounts worked out by hand."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from core.contracts.schemas import OHLCVCandle, OrderSide, OrderType
from core.exceptions import InvalidRequestError
from core.money import plain
from services.execution.costs import (
    Product,
    assumed_spread,
    india_futures_costs,
    india_options_costs,
    round_trip_cost_fraction,
    trading_costs,
)
from services.execution.fills import entry_on_bar, estimate_slippage, exit_on_bar, reward_to_risk
from services.execution.venue import adverse_price
from services.markets.instruments import get_instrument

BUY, SELL = OrderSide.BUY, OrderSide.SELL


def bar(o: float, h: float, low: float, c: float) -> OHLCVCandle:
    return OHLCVCandle(timestamp=datetime(2026, 6, 10, tzinfo=UTC), open=o, high=h, low=low, close=c, volume=1.0)


# Numbers in messages --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.00001, "0.00001"), (5_333_937.0, "5,333,937"), (123_456.75, "123,456.75"), (1e16, "10,000,000,000,000,000"),
        (100.0, "100"), (0.1 + 0.2, "0.3"), (0.0, "0"), (-0.0, "0"), (-2.50, "-2.5"), (1_000_000.0, "1,000,000"),
    ],
)  # fmt: skip
def test_numbers_in_messages_keep_every_digit_that_counts(value: float, text: str) -> None:
    assert plain(value) == text


# Indian charges -------------------------------------------------------------------------------------------


def test_delivery_purchase_of_one_lakh_rupees() -> None:
    cost = trading_costs(get_instrument("RELIANCE.NS"), BUY, 100, 1000.0)
    # STT 100, exchange 3.07, SEBI 0.10, stamp duty 15, and 18% GST on the exchange and SEBI fees.
    assert cost.items == pytest.approx(
        {
            "securities_transaction_tax": 100.0,
            "exchange_fee": 3.07,
            "sebi_fee": 0.10,
            "stamp_duty": 15.0,
            "gst": 0.5706,
        }
    )
    assert cost.total == pytest.approx(118.7406)
    assert cost.currency == "INR" and not cost.assumed


def test_delivery_sale_has_no_stamp_duty_but_a_depository_fee() -> None:
    cost = trading_costs(get_instrument("RELIANCE.NS"), SELL, 100, 1000.0)
    assert "stamp_duty" not in cost.items
    assert cost.items["depository_fee"] == 15.34
    assert cost.total == pytest.approx(119.0806)


def test_intraday_brokerage_is_capped_at_twenty_rupees() -> None:
    instrument = get_instrument("RELIANCE.NS")
    buy = trading_costs(instrument, BUY, 100, 1000.0, product=Product.INTRADAY)
    sell = trading_costs(instrument, SELL, 100, 1000.0, product=Product.INTRADAY)
    assert buy.items["brokerage"] == 20.0
    assert "securities_transaction_tax" not in buy.items
    assert buy.total == pytest.approx(30.3406)
    assert sell.items["securities_transaction_tax"] == pytest.approx(25.0)
    assert sell.total == pytest.approx(52.3406)
    small = trading_costs(instrument, BUY, 10, 1000.0, product=Product.INTRADAY)
    assert small.items["brokerage"] == pytest.approx(3.0)


def test_bse_uses_its_own_exchange_fee() -> None:
    nse = trading_costs(get_instrument("RELIANCE.NS"), BUY, 100, 1000.0)
    bse = trading_costs(get_instrument("RELIANCE.BO"), BUY, 100, 1000.0)
    assert bse.items["exchange_fee"] == pytest.approx(3.75)
    assert nse.items["exchange_fee"] < bse.items["exchange_fee"]


def test_futures_and_options_charges() -> None:
    sell = india_futures_costs(SELL, 1_690_000.0)
    assert sell.items["brokerage"] == 20.0
    assert sell.items["securities_transaction_tax"] == pytest.approx(845.0)
    assert sell.items["exchange_fee"] == pytest.approx(30.927)
    assert sell.items["gst"] == pytest.approx(0.18 * (20 + 30.927 + 1.69))
    buy = india_futures_costs(BUY, 1_690_000.0)
    assert "securities_transaction_tax" not in buy.items
    assert buy.items["stamp_duty"] == pytest.approx(33.8)
    option = india_options_costs(SELL, 6_500.0)
    assert option.items["securities_transaction_tax"] == pytest.approx(9.75)
    assert option.items["exchange_fee"] == pytest.approx(2.30945)
    assert "stamp_duty" not in option.items


def test_models_that_are_guesses_say_so() -> None:
    for symbol in ("EURUSD", "BTCUSD", "AAPL"):
        cost = trading_costs(get_instrument(symbol), BUY, 1, 100.0)
        assert cost.assumed and cost.note.startswith("Assumes")


@pytest.mark.parametrize(("quantity", "price"), [(-1, 100), (float("nan"), 100), (1, 0), (1, float("inf"))])
def test_costs_refuse_impossible_inputs(quantity: float, price: float) -> None:
    with pytest.raises(InvalidRequestError):
        trading_costs(get_instrument("AAPL"), BUY, quantity, price)


def test_round_trip_cost_matches_the_two_sides_plus_a_spread() -> None:
    instrument = get_instrument("RELIANCE.NS")
    fraction = round_trip_cost_fraction(instrument, 1000.0, 100)
    # The assumed spread is at least 0.02% of the price for a share, here 0.20 rupees.
    assert fraction == pytest.approx((118.7406 + 119.0806 + 0.2 * 100) / 100_000)
    assert assumed_spread(instrument, 1000.0) == pytest.approx(0.2)
    assert assumed_spread(instrument, 100.0) == max(instrument.typical_spread, instrument.tick_for(100.0), 0.02)
    # USD 7 a lot plus one pip, worth USD 10, on a position of USD 110,000.
    fx = round_trip_cost_fraction(get_instrument("EURUSD"), 1.10, 1.0)
    assert fx == pytest.approx((7.0 + 10.0) / 110_000)
    # The same USD 7 on USD 100,000 when the pair is priced in yen, plus 1.1 pips.
    yen = round_trip_cost_fraction(get_instrument("USDJPY"), 150.0, 1.0)
    assert yen == pytest.approx(7.0 / 100_000 + 0.011 / 150.0)


# Slippage and rounding ------------------------------------------------------------------------------------


def test_slippage_grows_with_the_square_root_of_size() -> None:
    small = estimate_slippage(100.0, 0.04, 1_000, average_daily_quantity=1e6, daily_volatility=0.02)
    large = estimate_slippage(100.0, 0.04, 4_000, average_daily_quantity=1e6, daily_volatility=0.02)
    assert small.spread_part == pytest.approx(0.01)
    assert small.impact_part == pytest.approx(0.02 * 0.0316227766 * 100, rel=1e-6)
    assert large.impact_part == pytest.approx(2 * small.impact_part)
    unknown = estimate_slippage(100.0, 0.04, 1_000)
    assert unknown.impact_part == 0.0 and unknown.participation is None


def test_prices_round_against_the_trader_and_stop_at_the_limit() -> None:
    reliance = get_instrument("RELIANCE.NS")
    assert adverse_price(reliance, BUY, 1000.125) == 1000.2
    assert adverse_price(reliance, SELL, 1099.975) == 1099.9
    assert adverse_price(reliance, BUY, 1000.1) == 1000.1
    assert adverse_price(reliance, BUY, 1000.4, limit=1000.2) == 1000.2
    assert adverse_price(reliance, SELL, 999.7, limit=999.9) == 999.9


# Entries on a bar -----------------------------------------------------------------------------------------


def test_limit_orders_need_the_price_to_trade_through() -> None:
    assert entry_on_bar(OrderType.LIMIT, BUY, bar(101, 102, 100, 101), 100.0, None) is None
    through = entry_on_bar(OrderType.LIMIT, BUY, bar(101, 102, 99.9, 101), 100.0, None)
    assert through is not None and through.price == 100.0 and not through.at_open
    gap = entry_on_bar(OrderType.LIMIT, BUY, bar(98, 99, 97, 98), 100.0, None)
    assert gap is not None and gap.price == 98 and gap.at_open
    short = entry_on_bar(OrderType.LIMIT, SELL, bar(99, 100.5, 98, 99), 100.0, None)
    assert short is not None and short.price == 100.0


def test_stop_orders_fill_at_the_open_after_a_gap() -> None:
    assert entry_on_bar(OrderType.STOP, BUY, bar(98, 99, 97, 98), None, 100.0) is None
    touched = entry_on_bar(OrderType.STOP, BUY, bar(98, 100, 97, 99), None, 100.0)
    assert touched is not None and touched.price == 100.0
    gap = entry_on_bar(OrderType.STOP, BUY, bar(104, 105, 103, 104), None, 100.0)
    assert gap is not None and gap.price == 104 and gap.at_open
    sell = entry_on_bar(OrderType.STOP, SELL, bar(96, 97, 95, 96), None, 100.0)
    assert sell is not None and sell.price == 96


def test_market_orders_fill_at_the_open() -> None:
    fill = entry_on_bar(OrderType.MARKET, SELL, bar(50, 51, 49, 50), None, None)
    assert fill is not None and fill.price == 50 and fill.at_open


# Exits on a bar -------------------------------------------------------------------------------------------


def test_a_gap_through_the_stop_fills_at_the_worse_open() -> None:
    hit = exit_on_bar(BUY, bar(90, 92, 88, 91), 95.0, 110.0)
    assert hit is not None and hit.price == 90 and hit.reason == "stop_loss_gap"


def test_when_both_levels_are_inside_the_bar_the_stop_comes_first() -> None:
    hit = exit_on_bar(BUY, bar(100, 111, 94, 105), 95.0, 110.0)
    assert hit is not None and hit.reason == "stop_loss" and hit.price == 95.0
    short = exit_on_bar(SELL, bar(100, 106, 89, 95), 105.0, 90.0)
    assert short is not None and short.reason == "stop_loss" and short.price == 105.0


def test_a_target_touched_on_the_entry_bar_does_not_count() -> None:
    assert exit_on_bar(BUY, bar(100, 111, 99, 105), 95.0, 110.0, entered_inside_bar=True) is None
    stop = exit_on_bar(BUY, bar(100, 111, 94, 105), 95.0, 110.0, entered_inside_bar=True)
    assert stop is not None and stop.price == 95.0


def test_a_target_needs_to_be_traded_through_unless_the_bar_opens_past_it() -> None:
    assert exit_on_bar(BUY, bar(105, 110, 104, 106), None, 110.0) is None
    assert exit_on_bar(BUY, bar(105, 110.1, 104, 106), None, 110.0).price == 110.0  # type: ignore[union-attr]
    gap = exit_on_bar(BUY, bar(115, 116, 114, 115), None, 110.0)
    assert gap is not None and gap.price == 115 and gap.reason == "take_profit_gap"


prices = st.floats(min_value=1.0, max_value=1_000.0, allow_nan=False)


@given(values=st.lists(prices, min_size=4, max_size=4), stop=prices, target=prices, long=st.booleans())
def test_exits_are_never_better_than_the_level_for_a_stop(
    values: list[float], stop: float, target: float, long: bool
) -> None:
    low, high = min(values), max(values)
    candle = bar(values[0], high, low, values[1])
    side = BUY if long else SELL
    hit = exit_on_bar(side, candle, stop, target)
    if hit is None:
        # Nothing was reached: the whole bar stayed between the stop and the target.
        assert (low > stop and high <= target) if long else (high < stop and low >= target)
        return
    assert low <= hit.price <= high
    if hit.reason.startswith("stop"):
        assert hit.price <= stop if long else hit.price >= stop
    else:
        assert hit.price >= target if long else hit.price <= target


def test_reward_to_risk_compares_the_distance_to_the_target_with_the_distance_to_the_stop() -> None:
    assert reward_to_risk(100.0, 95.0, 110.0) == 2.0
    assert reward_to_risk(100.0, 105.0, 90.0) == 2.0
    assert reward_to_risk(100.0, None, 110.0) is None
    assert reward_to_risk(100.0, 95.0, None) is None
    assert reward_to_risk(100.0, 100.0, 110.0) is None
    assert reward_to_risk(None, 95.0, 110.0) is None
