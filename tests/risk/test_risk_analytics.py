"""Portfolio risk numbers against cases that can be worked out by hand."""

from __future__ import annotations

import math

import numpy as np
import pytest

from core.exceptions import InsufficientDataError, InvalidRequestError
from services.markets.calendars import get_calendar
from services.markets.instruments import get_instrument
from services.research.fundamentals import CurrencyMacroSnapshot, evaluate_fx_fundamentals
from services.risk.analytics import (
    Holding,
    concentration,
    correlation_risk,
    exit_time,
    exposure,
    portfolio_returns,
    position_stress,
    stress,
    value_at_risk,
)
from tests.support.series import from_closes, random_walk

NYSE = get_calendar("XNYS")
BOOK = [
    Holding("RELIANCE.NS", 300_000.0, "stocks", "INR", "RELIANCE", "Energy", 100),
    Holding("RELIANCE.BO", 100_000.0, "stocks", "INR", "RELIANCE", "Energy", 33),
    Holding("AAPL", 200_000.0, "stocks", "USD", "AAPL", "Information Technology", 10),
    Holding("EURUSD", -100_000.0, "forex", "USD", "EURUSD", None, 0.01),
]


def test_exposure_and_concentration():
    out = exposure(BOOK, 1_000_000.0)
    assert (out["long"], out["short"], out["gross_share"], out["net_share"]) == (600_000.0, 100_000.0, 0.7, 0.5)
    assert out["by_currency"] == {"INR": 0.4, "USD": 0.3} and out["by_sector"]["unknown"] == 0.1
    names = concentration(BOOK, 1_000_000.0)
    # Two listings of one company are one name with 4/7 of the positions.
    assert names["names"] == 3 and names["largest"] == {"name": "RELIANCE", "share_of_account": 0.4}
    assert names["herfindahl_index"] == pytest.approx((16 + 4 + 1) / 49, abs=1e-4)
    with pytest.raises(InsufficientDataError):
        exposure([], 1000.0)
    with pytest.raises(InvalidRequestError):
        exposure(BOOK, 0.0)


def test_value_at_risk_of_one_position_is_the_quantile_of_its_moves():
    rng = np.random.default_rng(1)
    moves = rng.normal(0, 0.02, 5000)
    book = [Holding("AAPL", 500_000.0, "stocks", "USD", "AAPL")]
    out = value_at_risk(book, 1_000_000.0, {"AAPL": np.log1p(moves)})
    assert out["value_at_risk"]["normal"] == pytest.approx(1.645 * 0.02 * 500_000, rel=0.03)
    assert out["value_at_risk"]["historical"] == pytest.approx(-np.quantile(moves, 0.05) * 500_000, rel=0.02)
    assert out["expected_shortfall"]["historical"] > out["value_at_risk"]["historical"]
    ten = value_at_risk(book, 1_000_000.0, {"AAPL": np.log1p(moves)}, days=10)
    assert ten["value_at_risk"]["normal"] == pytest.approx(math.sqrt(10) * out["value_at_risk"]["normal"], rel=1e-3)
    assert out["extreme_value_estimate"]["var_99"] == pytest.approx(2.326 * 0.02 * 500_000, rel=0.06)


def test_a_hedge_removes_the_risk():
    moves = np.random.default_rng(2).normal(0, 0.02, 400)
    book = [Holding("A", 1000.0, "stocks", "USD", "A"), Holding("B", -1000.0, "stocks", "USD", "B")]
    result = portfolio_returns(book, 10_000.0, {"A": moves, "B": moves})
    assert np.allclose(result, 0.0)


def test_correlation_finds_one_bet_in_disguise():
    rng = np.random.default_rng(3)
    market = rng.normal(0, 0.01, 500)
    same = {n: market + rng.normal(0, 0.002, 500) for n in "ABC"}
    apart = {n: rng.normal(0, 0.01, 500) for n in "ABC"}
    book = [Holding(n, 1000.0, "stocks", "USD", n) for n in "ABC"]
    joined, loose = correlation_risk(book, same), correlation_risk(book, apart)
    assert joined["average_correlation"] > 0.9 and joined["share_of_movement_from_one_factor"] > 0.9
    assert abs(loose["average_correlation"]) < 0.15 and loose["share_of_movement_from_one_factor"] < 0.45
    with pytest.raises(InsufficientDataError):
        correlation_risk(book[:1], same)
    with pytest.raises(InsufficientDataError, match="No price history"):
        correlation_risk(book, {"A": market})


def test_stress_scenarios_apply_the_listed_moves():
    out = stress(BOOK, 1_000_000.0)
    crash = next(r for r in out["scenarios"] if r["scenario"] == "equity_crash")
    assert crash["profit"] == pytest.approx(600_000 * -0.20 + -100_000 * -0.02)
    assert not crash["within_limit"] and out["worst"] == "equity_crash"
    mine = stress(BOOK, 1_000_000.0, extra={"stocks": -0.5})["worst_loss_share"]
    assert mine == pytest.approx(0.30)
    with pytest.raises(InvalidRequestError):
        stress(BOOK, 1_000_000.0, extra={"stocks": -1.5})


def test_time_to_exit():
    out = exit_time(BOOK, {"RELIANCE.NS": 500.0, "AAPL": 1e6}, participation=0.10)
    assert out["slowest_days"] == pytest.approx(2.0) and set(out["volume_unknown"]) == {"RELIANCE.BO", "EURUSD"}


def test_stress_uses_daily_moves_whatever_the_bar_size():
    """The old test called one bar's volatility daily, so on hourly bars every loss was about 2.6 times too small."""
    hourly = from_closes(random_walk(4000, volatility=0.004, seed=4), timeframe="1h")
    daily = from_closes(random_walk(4000, volatility=0.004 * math.sqrt(6.5), seed=4), timeframe="1d")
    first = position_stress(hourly, NYSE, 50_000.0, 100_000.0)
    second = position_stress(daily, NYSE, 50_000.0, 100_000.0)
    assert first["daily_volatility_pct"] == pytest.approx(100 * 0.004 * math.sqrt(7), rel=0.08)
    assert first["daily_volatility_pct"] == pytest.approx(second["daily_volatility_pct"], rel=0.06)
    three = next(r for r in first["scenarios"] if r["scenario_name"] == "three_sigma_day")
    assert three["estimated_loss"] == pytest.approx(3 * first["daily_volatility_pct"] / 100 * 50_000, rel=1e-3)


def test_a_short_position_loses_when_prices_rise():
    closes = np.full(100, 100.0) + 0.01 * (np.arange(100) % 2)
    closes[60:] = 130.0
    series = from_closes(closes)
    worst = {
        side: next(
            r
            for r in position_stress(series, NYSE, side * 1000.0, 1e5)["scenarios"]
            if r["scenario_name"] == "worst_bar_in_history"
        )
        for side in (1, -1)
    }
    assert worst[-1]["estimated_loss"] == pytest.approx(300.0, abs=1) and worst[1]["estimated_loss"] < 1
    for bad in (0.0, float("nan")):
        with pytest.raises(InvalidRequestError):
            position_stress(series, NYSE, bad, 1e5)


# Currency fundamentals --------------------------------------------------------------------------------------


def figures(currency, rate, inflation, growth, **extra):
    return CurrencyMacroSnapshot(
        currency=currency, policy_rate_pct=rate, cpi_yoy_pct=inflation, gdp_yoy_pct=growth, **extra
    )


def test_fundamentals_use_the_exact_real_rate_and_forward():
    out = evaluate_fx_fundamentals(get_instrument("USDINR"), figures("USD", 4, 3, 2), figures("INR", 6, 5, 7))
    assert out["rate_differential_bps"] == -200.0
    assert out["real_rate_differential_bps"] == pytest.approx((1.04 / 1.03 - 1.06 / 1.05) * 1e4, abs=0.1)
    assert out["one_year_forward_premium_pct"] == pytest.approx((1.06 / 1.04 - 1) * 100, abs=1e-3)
    assert len(out["warnings"]) == 2


def test_fundamentals_refuse_figures_for_the_wrong_currency():
    """The old version accepted yen figures for EURUSD and returned a confident score."""
    with pytest.raises(InvalidRequestError, match="needs EUR"):
        evaluate_fx_fundamentals(get_instrument("EURUSD"), figures("JPY", 1, 2, 1), figures("USD", 4, 3, 2))
    with pytest.raises(InvalidRequestError, match="needs USD"):
        evaluate_fx_fundamentals(get_instrument("EURUSD"), figures("EUR", 1, 2, 1), figures("GBP", 4, 3, 2))
    with pytest.raises(InvalidRequestError, match="not a currency pair"):
        evaluate_fx_fundamentals(get_instrument("AAPL"), figures("USD", 1, 2, 1), figures("USD", 4, 3, 2))
