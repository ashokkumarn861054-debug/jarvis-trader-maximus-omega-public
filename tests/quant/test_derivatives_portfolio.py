"""Options, bonds, order-book maths, and portfolio construction."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from core.contracts.market import OrderBookSnapshot, TradePrint
from core.contracts.schemas import OrderSide
from core.exceptions import InsufficientDataError, InvalidRequestError
from services.quantitative import derivatives as dv
from services.quantitative import microstructure as ms
from services.quantitative import portfolio as pf
from tests.support.series import from_closes, walk_series

NOW = datetime(2026, 6, 10, tzinfo=UTC)


# Options --------------------------------------------------------------------------------------------------


def test_option_price_matches_the_textbook_example():
    """Hull, Options, Futures, and Other Derivatives: S=42, K=40, r=10%, volatility 20%, six months."""
    call = dv.black_scholes(42, 40, 0.5, 0.20, rate=0.10)
    put = dv.black_scholes(42, 40, 0.5, 0.20, rate=0.10, is_call=False)
    assert call.price == pytest.approx(4.76, abs=0.005) and put.price == pytest.approx(0.81, abs=0.005)


option_inputs = st.tuples(
    st.floats(50, 200), st.floats(50, 200), st.floats(0.02, 3), st.floats(0.05, 1.0), st.floats(-0.02, 0.12)
)


@settings(max_examples=80, deadline=None)
@given(option_inputs, st.floats(0, 0.06))
def test_put_call_parity_and_bounds(inputs, dividend):
    spot, strike, years, volatility, rate = inputs
    call = dv.black_scholes(spot, strike, years, volatility, rate=rate, dividend_yield=dividend)
    put = dv.black_scholes(spot, strike, years, volatility, rate=rate, dividend_yield=dividend, is_call=False)
    forward = spot * math.exp(-dividend * years) - strike * math.exp(-rate * years)
    assert call.price - put.price == pytest.approx(forward, abs=1e-8)
    assert call.price >= max(0.0, forward) - 1e-9 and put.price >= max(0.0, -forward) - 1e-9


@pytest.mark.parametrize("is_call", [True, False])
def test_greeks_match_numerical_derivatives(is_call):
    base = {"spot": 100.0, "strike": 105.0, "years": 0.7, "volatility": 0.25, "rate": 0.05}

    def price(**change):
        values = {**base, **change}
        return dv.black_scholes(
            values["spot"], values["strike"], values["years"], values["volatility"],
            rate=values["rate"], dividend_yield=0.02, is_call=is_call,
        ).price  # fmt: skip

    greeks = dv.black_scholes(100, 105, 0.7, 0.25, rate=0.05, dividend_yield=0.02, is_call=is_call)
    h = 1e-3
    assert greeks.delta == pytest.approx((price(spot=100 + h) - price(spot=100 - h)) / (2 * h), rel=1e-5)
    gamma = (price(spot=100.1) - 2 * price() + price(spot=99.9)) / 0.01
    assert greeks.gamma == pytest.approx(gamma, rel=1e-4)
    assert greeks.vega == pytest.approx((price(volatility=0.25 + h) - price(volatility=0.25 - h)) / (2 * h), rel=1e-4)
    assert greeks.theta == pytest.approx(-(price(years=0.7 + h) - price(years=0.7 - h)) / (2 * h), rel=1e-4)
    assert greeks.rho == pytest.approx((price(rate=0.05 + h) - price(rate=0.05 - h)) / (2 * h), rel=1e-4)


@settings(max_examples=60, deadline=None)
@given(st.floats(80, 125), st.floats(0.05, 2), st.floats(0.08, 0.9), st.booleans())
def test_implied_volatility_recovers_the_input(strike, years, volatility, is_call):
    value = dv.black_scholes(100, strike, years, volatility, rate=0.05, is_call=is_call)
    if value.vega < 1e-3:
        return  # The price barely depends on volatility here, so it cannot be recovered.
    found = dv.implied_volatility(value.price, 100, strike, years, rate=0.05, is_call=is_call)
    assert found == pytest.approx(volatility, abs=1e-4)


def test_impossible_option_prices_are_refused():
    with pytest.raises(InvalidRequestError):
        dv.implied_volatility(101.0, 100, 100, 1.0)
    with pytest.raises(InvalidRequestError):
        dv.implied_volatility(1.0, 100, 90, 0.5)
    with pytest.raises(InvalidRequestError):
        dv.implied_volatility(1.0, 100, 100, 0.0)
    expired = dv.black_scholes(110, 100, 0.0, 0.2)
    assert (expired.price, expired.delta, expired.gamma) == (10.0, 1.0, 0.0)


def test_spread_payoff_has_known_limits():
    spread = [dv.OptionLeg(True, 100, 1, 6.0), dv.OptionLeg(True, 110, -1, 2.0)]
    result = dv.payoff_summary(spread, 100)
    assert result["maximum_loss"] == pytest.approx(4.0) and result["maximum_profit"] == pytest.approx(6.0)
    assert result["break_even"] == [pytest.approx(104.0)]
    short_call = dv.payoff_summary([dv.OptionLeg(True, 100, -1, 3.0)], 100)
    assert short_call["unlimited_loss"] and short_call["maximum_loss"] is None
    straddle = dv.payoff_summary([dv.OptionLeg(True, 100, 1, 4.0), dv.OptionLeg(False, 100, 1, 3.0)], 100)
    assert straddle["break_even"] == [pytest.approx(93.0), pytest.approx(107.0)]
    assert straddle["unlimited_profit"] and straddle["maximum_loss"] == pytest.approx(7.0)


def test_futures_carry_round_trip():
    future = dv.futures_fair_value(20_000, 0.25, 0.065, 0.012)
    assert dv.implied_carry(20_000, future, 0.25) == pytest.approx(0.053)
    with pytest.raises(InvalidRequestError):
        dv.implied_carry(0, 1, 1)


# Bonds ----------------------------------------------------------------------------------------------------


def test_bond_price_yield_and_risk():
    assert dv.bond_price(100, 0.07, 0.07, 10) == pytest.approx(100.0)
    price = dv.bond_price(100, 0.05, 0.07, 10)
    assert price < 100 and dv.bond_yield(price, 100, 0.05, 10) == pytest.approx(0.07)
    risk = dv.bond_risk(100, 0.05, 0.07, 10)
    up, down = dv.bond_price(100, 0.05, 0.0701, 10), dv.bond_price(100, 0.05, 0.0699, 10)
    assert risk["modified_duration"] == pytest.approx((down - up) / (2 * price * 0.0001), rel=1e-5)
    assert risk["convexity"] == pytest.approx((up + down - 2 * price) / (price * 0.0001**2), rel=1e-3)
    # A bond without coupons has a duration equal to its life.
    assert dv.bond_risk(100, 0.0, 0.05, 7)["macaulay_duration"] == pytest.approx(7.0)
    with pytest.raises(InvalidRequestError):
        dv.bond_yield(1e6, 100, 0.05, 10)


def test_curve_shapes():
    assert dv.curve_shape({0.25: 0.05, 2: 0.045, 5: 0.04, 10: 0.038})["shape"] == "inverted"
    normal = dv.curve_shape({1: 0.02, 5: 0.035, 10: 0.04})
    assert normal["shape"] == "upward" and normal["curvature"] == pytest.approx(0.01)
    assert dv.curve_shape({1: 0.04, 10: 0.0405})["shape"] == "flat"


# Order book -----------------------------------------------------------------------------------------------


BOOK = OrderBookSnapshot("TEST", ((99.0, 10.0), (98.0, 30.0)), ((101.0, 5.0), (102.0, 5.0), (105.0, 50.0)), "test", NOW)


def test_book_summary_by_hand():
    result = ms.book_summary(BOOK)
    assert result["spread_bps"] == pytest.approx(200.0)
    assert result["microprice"] == pytest.approx((99 * 5 + 101 * 10) / 15)
    assert result["imbalance"] == pytest.approx((40 - 60) / 100)


def test_walking_the_book():
    result = ms.walk_book(BOOK, OrderSide.BUY, 10)
    assert result["average_price"] == pytest.approx(101.5) and result["cost_bps"] == pytest.approx(150.0)
    assert ms.walk_book(BOOK, OrderSide.SELL, 5)["average_price"] == 99.0
    too_big = ms.walk_book(BOOK, OrderSide.SELL, 100)
    assert not too_big["enough_depth"] and too_big["unfilled"] == pytest.approx(60.0)
    assert sum(level["value"] for level in ms.liquidity_map(BOOK, buckets=10, reach=0.06)) == pytest.approx(
        99 * 10 + 98 * 30 + 505 + 510 + 5250
    )


def test_auction_clears_where_most_volume_matches():
    book = OrderBookSnapshot("TEST", ((102.0, 10.0), (100.0, 5.0)), ((99.0, 6.0), (101.0, 6.0)), "test", NOW)
    result = ms.auction_estimate(book)
    assert result["crossed"] and result["matched"] == 10.0 and result["price"] in (101.0, 102.0)
    assert not ms.auction_estimate(BOOK)["crossed"]


def test_spread_estimates_recover_a_known_bounce():
    rng = np.random.default_rng(5)
    middle = 100 * np.exp(np.cumsum(rng.normal(0, 0.0005, 4000)))
    bounce = middle * (1 + 0.002 * rng.choice([-1.0, 1.0], 4000))
    # The true spread is 0.4% of the price.
    assert ms.roll_spread(from_closes(bounce)) == pytest.approx(0.004, rel=0.1)
    trending = from_closes(100 * np.exp(np.cumsum(np.repeat(rng.normal(0, 0.01, 60), 5))))
    assert ms.roll_spread(trending) is None


def test_high_low_spread_estimate():
    rng = np.random.default_rng(6)
    steps = rng.normal(0, 0.01 / math.sqrt(300), size=(600, 300))
    levels = np.cumsum(steps.ravel()).reshape(600, 300)
    price = 100 * np.exp(levels)
    side = rng.choice([-0.005, 0.005], size=price.shape)
    traded = price * (1 + side)
    from core.contracts.market import series_from_arrays

    series = series_from_arrays("TEST", "1d", traded[:, 0], traded.max(1), traded.min(1), traded[:, -1])
    assert ms.corwin_schultz_spread(series) == pytest.approx(0.010, abs=0.004)


def test_illiquidity_and_impact():
    liquid = walk_series(100, seed=3)
    assert ms.amihud_illiquidity(liquid) > 0
    with pytest.raises(InsufficientDataError):
        ms.amihud_illiquidity(from_closes(np.linspace(100, 110, 60)))
    assert ms.square_root_impact(10_000, 1_000_000, 0.02) == pytest.approx(0.002)
    rng = np.random.default_rng(9)
    trades, price = [], 100.0
    for i in range(2000):
        buy = bool(rng.random() < 0.5)
        size = float(rng.exponential(2.0))
        price += 0.01 * (size if buy else -size)
        trades.append(TradePrint(str(i), price, size, NOW + timedelta(seconds=i), buy))
    assert ms.kyle_lambda(trades)["lambda"] == pytest.approx(0.01, rel=0.05)
    with pytest.raises(InsufficientDataError):
        ms.kyle_lambda(trades[:50])


def test_execution_quality_signs():
    buy = ms.execution_quality(OrderSide.BUY, 100.0, [(100.1, 5), (100.3, 5)], benchmark=100.4)
    assert buy["shortfall_bps"] == pytest.approx(20.0) and buy["versus_benchmark_bps"] < 0
    sell = ms.execution_quality(OrderSide.SELL, 100.0, [(100.2, 1)])
    assert sell["shortfall_bps"] == pytest.approx(-20.0) and sell["versus_benchmark_bps"] is None


def test_share_of_volume_at_the_open_and_close():
    series = walk_series(24, timeframe="1h")
    days = [i // 6 for i in range(24)]
    result = ms.closing_auction_share(series, days)
    expected = np.mean([series.volumes[d * 6 + 5] / series.volumes[d * 6 : d * 6 + 6].sum() for d in range(4)])
    assert result["close_share"] == pytest.approx(expected) and result["sessions"] == 4


# Portfolio ------------------------------------------------------------------------------------------------


def covariance(volatility, correlation):
    v = np.array(volatility)
    matrix = np.full((len(v), len(v)), correlation)
    np.fill_diagonal(matrix, 1.0)
    return np.outer(v, v) * matrix


def test_minimum_variance_matches_the_closed_form():
    matrix = covariance([0.1, 0.2], 0.0)
    np.testing.assert_allclose(pf.minimum_variance(matrix), [0.8, 0.2], atol=1e-4)
    capped = pf.minimum_variance(matrix, ceiling=0.6)
    np.testing.assert_allclose(capped, [0.6, 0.4], atol=1e-6)
    with pytest.raises(InvalidRequestError):
        pf.minimum_variance(matrix, ceiling=0.4)


def test_risk_parity_spreads_risk_evenly():
    matrix = covariance([0.05, 0.1, 0.2, 0.4], 0.3)
    weights = pf.risk_parity(matrix)
    np.testing.assert_allclose(pf.risk_contributions(weights, matrix), 0.25, atol=1e-6)
    np.testing.assert_allclose(pf.inverse_volatility(matrix), weights, atol=1e-6)


def test_maximum_sharpe_beats_other_portfolios_on_its_own_inputs():
    rng = np.random.default_rng(3)
    matrix, means = covariance([0.1, 0.15, 0.3], 0.2), np.array([0.05, 0.08, 0.10])

    def sharpe(w):
        return w @ means / math.sqrt(w @ matrix @ w)

    best = sharpe(pf.maximum_sharpe(means, matrix))
    assert all(sharpe(rng.dirichlet(np.ones(3))) <= best + 1e-9 for _ in range(500))
    with pytest.raises(InvalidRequestError):
        pf.maximum_sharpe(-means, matrix)


def test_hierarchical_weights_split_between_groups_not_assets():
    """Two copies of one asset should share the weight one of them would get."""
    base = np.array([[1.0, 0.99, 0.0], [0.99, 1.0, 0.0], [0.0, 0.0, 1.0]]) * 0.04
    weights = pf.hierarchical_risk_parity(base)
    assert weights[2] == pytest.approx(0.5, abs=0.02) and weights[0] == pytest.approx(weights[1])
    assert pf.hierarchical_risk_parity(np.array([[0.04]])).tolist() == [1.0]


@settings(max_examples=40, deadline=None)
@given(seed=st.integers(0, 1000), method=st.sampled_from([m for m in pf.METHODS if m != "maximum_sharpe"]))
def test_every_allocation_is_long_only_and_adds_up(seed, method):
    rng = np.random.default_rng(seed)
    returns = rng.normal(0, 0.01, size=(80, 4)) @ rng.normal(size=(4, 4))
    result = pf.allocate(returns, ["A", "B", "C", "D"], method=method)
    weights = np.array(list(result["weights"].values()))
    assert weights.min() >= 0 and weights.sum() == pytest.approx(1.0, abs=1e-5)
    assert sum(result["risk_contributions"].values()) == pytest.approx(1.0, abs=1e-5)


def test_allocation_input_checks():
    returns = np.random.default_rng(1).normal(size=(80, 2))
    with pytest.raises(InvalidRequestError):
        pf.allocate(returns, ["A", "B"], method="astrology")
    with pytest.raises(InvalidRequestError):
        pf.allocate(returns, ["A"])


# Sizing ---------------------------------------------------------------------------------------------------


def test_sizing_by_hand():
    assert pf.fixed_fractional_size(1_000_000, 0.01, 1000, 980, 1.0) == pytest.approx(500)
    assert pf.volatility_target_size(1_000_000, 0.10, 0.25, 200, 1.0) == pytest.approx(2000)
    assert pf.kelly_fraction(0.55, 1.0, 1.0) == pytest.approx(0.10)
    assert pf.kelly_fraction(0.4, 1.0, 1.0) == 0.0
    with pytest.raises(InvalidRequestError):
        pf.fixed_fractional_size(1000, 0.01, 10, 10, 1.0)


@settings(max_examples=100, deadline=None)
@given(st.floats(0, 1e6), st.sampled_from([0.001, 0.01, 1.0, 65.0]))
def test_rounding_never_increases_the_size(quantity, step):
    rounded = pf.round_down(quantity, step)
    assert rounded <= quantity * (1 + 1e-9) + 1e-9
    assert quantity - rounded < step * (1 + 1e-6)
    assert rounded / step == pytest.approx(round(rounded / step), abs=1e-6)
