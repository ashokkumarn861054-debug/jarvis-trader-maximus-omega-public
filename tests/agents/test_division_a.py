"""One behaviour test per market intelligence agent, with prices chosen so that the answer is known."""

from __future__ import annotations

import math

import numpy as np
import pytest

from core.exceptions import NoMarketDataError
from services.agents.framework import NeedsInput, NotApplicable
from services.quantitative.derivatives import black_scholes
from tests.support.agents import NOW, FakeData, path, prices, ramp, run, walk


def test_global_market_monitoring_names_leaders_and_missing() -> None:
    rates = {"NIFTY50": 0.01, "SPY": 0.002, "TLT": 0.001, "GLD": 0.001, "USO": -0.01, "EURUSD": -0.001}
    out = run("global_market_monitoring", FakeData(*(ramp(s, 40, r) for s, r in rates.items())), None)
    assert out.data["rising_share"] == pytest.approx(4 / 6)
    assert "Indian shares did best" in out.summary
    assert "Oil worst" in out.summary
    assert set(out.data["missing"]) == {"Dollar in rupees", "Bitcoin"}
    assert out.data["mood"] is None, "straight lines have no volatility to measure a move against"


@pytest.mark.parametrize(("risky", "safe", "mood"), [(0.01, -0.01, "risk_on"), (-0.01, 0.01, "risk_off")])
def test_global_market_monitoring_names_the_mood(risky: float, safe: float, mood: str) -> None:
    drifts = {"NIFTY50": risky, "SPY": risky, "TLT": safe, "GLD": safe}
    data = FakeData(*(walk(s, 120, drift=d, volatility=0.004) for s, d in drifts.items()))
    out = run("global_market_monitoring", data, None)
    assert out.data["mood"] == mood
    assert abs(out.data["risk_appetite"]) >= 1.0
    assert ("Risky assets are beating" in out.summary) == (mood == "risk_on")


def test_equity_market_counts_breadth() -> None:
    up = ["RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS"]
    data = FakeData(*(ramp(s, 80, 0.004) for s in up), *(ramp(s, 80, -0.004) for s in ["TCS.NS", "INFY.NS"]))
    out = run("equity_market", data, None)
    assert out.data["shares"] == 6
    assert out.data["above_50_day"] == pytest.approx(4 / 6)
    assert (out.data["new_highs"], out.data["new_lows"]) == (4, 2)
    assert out.stance is not None
    assert out.stance > 0


def test_forex_market_recovers_the_strength_of_each_currency() -> None:
    strength = {"USD": 0.02, "INR": -0.03, "EUR": 0.0, "GBP": 0.01, "JPY": 0.0}
    series = []
    for pair in ["EURUSD", "GBPUSD", "USDINR", "EURINR", "USDJPY"]:
        gap = strength[pair[:3]] - strength[pair[3:]]
        steps = np.concatenate([np.zeros(19), np.linspace(0, gap, 22)[1:]])
        series.append(prices(pair, np.exp(steps)))
    out = run("forex_market", FakeData(*series), "USDINR")
    assert (out.data["strongest"], out.data["weakest"]) == ("USD", "INR")
    assert out.data["strength"]["INR"] == pytest.approx(-0.03, abs=1e-6)
    assert out.data["misfit"] < 1e-9
    assert out.stance is not None
    assert out.stance > 0


def test_cryptocurrency_market_measures_beta_against_bitcoin() -> None:
    moves = np.random.default_rng(7).normal(0, 0.02, 120)
    data = FakeData(path("BTCUSD", moves), path("ETHUSD", 2 * moves), path("SOLUSD", 0.5 * moves))
    out = run("cryptocurrency_market", data, None)
    assert out.data["betas"]["ETHUSD"] == pytest.approx(2.0, abs=1e-6)
    assert out.data["betas"]["SOLUSD"] == pytest.approx(0.5, abs=1e-6)


def test_commodity_market_flags_dear_gold() -> None:
    gold = prices("XAUUSD", np.full(120, 2000.0) + np.arange(120) * 0.01)
    silver = prices("XAGUSD", np.concatenate([np.full(119, 25.0), [20.0]]))
    out = run("commodity_market", FakeData(gold, silver), None)
    assert out.data["gold_silver_ratio"] == pytest.approx(2001.19 / 20.0)
    assert out.data["ratio_deviations"] > 3


def test_index_market_compares_expected_with_actual_volatility() -> None:
    data = FakeData(walk("NIFTY50", 300, drift=0.001, volatility=0.008), prices("INDIAVIX", np.full(30, 14.0)))
    out = run("index_market", data, None)
    assert out.data["expected_volatility"] == pytest.approx(0.14)
    assert out.data["volatility_premium"] == pytest.approx(0.14 - out.data["realised_volatility"])
    assert out.data["index"] == "NIFTY50"


def test_fixed_income_reads_the_curve_and_needs_something_to_read() -> None:
    out = run("fixed_income", FakeData(ramp("TLT", 40, 0.001)), None, yields={2: 0.065, 10: 0.072})
    assert out.data["curve"]["shape"] == "upward"
    assert out.data["estimated_yield_change"] == pytest.approx(-out.data["bond_fund_month"] / 16)
    with pytest.raises(NeedsInput):
        run("fixed_income", FakeData(), None)


def test_derivatives_market_recovers_carry_and_implied_volatility() -> None:
    series = walk("RELIANCE.NS", 120)
    spot, years = float(series.closes[-1]), 30 / 365
    option = black_scholes(spot, spot * 1.05, years, 0.25, rate=0.065, is_call=True).price
    out = run(
        "derivatives_market", FakeData(series), future_price=spot * math.exp(0.07 * years), days_to_expiry=30,
        option_strikes={spot * 1.05: option},
    )  # fmt: skip
    assert out.data["implied_carry"] == pytest.approx(0.07)
    assert list(out.data["implied_volatility"].values())[0] == pytest.approx(0.25, abs=1e-4)
    with pytest.raises(NeedsInput):
        run("derivatives_market", FakeData(series))


def test_energy_market_measures_the_link_with_oil() -> None:
    rng = np.random.default_rng(3)
    oil = np.concatenate([rng.normal(0, 0.01, 295), np.full(5, 0.03)])
    share = 0.5 * oil + rng.normal(0, 0.002, 300)
    out = run("energy_market", FakeData(path("RELIANCE.NS", share), path("USO", oil)))
    assert out.data["sensitivity"] == pytest.approx(0.5, abs=0.05)
    assert out.data["p_value"] < 0.001
    assert out.data["is_shock"] is True


def test_macro_compares_real_interest_and_only_for_currencies() -> None:
    base = {"currency": "EUR", "policy_rate_pct": 2, "cpi_yoy_pct": 3, "gdp_yoy_pct": 1, "source": "ECB",
            "as_of": NOW.date().isoformat()}  # fmt: skip
    quote = {**base, "currency": "USD", "policy_rate_pct": 5, "cpi_yoy_pct": 2, "gdp_yoy_pct": 2, "source": "Fed"}
    out = run("macro_economic_intelligence", FakeData(), "EURUSD", base=base, quote=quote)
    assert out.data["comparison"]["real_rate_differential_bps"] < 0
    assert out.stance is not None
    assert out.stance < 0
    with pytest.raises(NeedsInput):
        run("macro_economic_intelligence", FakeData(), "EURUSD")
    with pytest.raises(NotApplicable):
        run("macro_economic_intelligence", FakeData(), "RELIANCE.NS")


def test_sector_analysis_ranks_sectors() -> None:
    rates = {"HDFCBANK.NS": 0.006, "ICICIBANK.NS": 0.004, "RELIANCE.NS": 0.001, "TCS.NS": -0.003, "INFY.NS": -0.003}
    out = run("sector_analysis", FakeData(*(ramp(s, 90, r) for s, r in rates.items())), "HDFCBANK.NS")
    assert [r["sector"] for r in out.data["sectors"]] == ["Financials", "Energy", "Information Technology"]
    assert out.data["own_sector_rank"] == 1
    assert out.data["against_sector"] > 0


def test_intermarket_relationships_finds_the_market_that_moves_with_it() -> None:
    rng = np.random.default_rng(11)
    spy = rng.normal(0, 0.01, 300)
    data = FakeData(
        path("SPY", spy), path("RELIANCE.NS", spy + rng.normal(0, 0.003, 300)), walk("GLD", 300), walk("USO", 300)
    )
    out = run("intermarket_relationships", data)
    assert out.data["strongest"] == "US shares"
    assert next(r for r in out.data["links"] if r["symbol"] == "SPY")["significant"] is True


def test_news_and_events_warns_before_a_large_item_and_gives_a_tone() -> None:
    data = FakeData()
    data.news_summary = {
        "news": [
            {"title": "Record profit", "source": "a paper", "classification": "entered_by_you", "doubt": None},
            {"title": "Policy statement", "source": "RBI", "classification": "official", "doubt": None},
        ],
        "events": [{"title": "Quarterly results"}],
        "score": 0.8,
        "high_impact_soon": True,
    }
    out = run("news_and_events", data)
    assert out.stance == pytest.approx(0.48)
    assert 0 < out.confidence <= 0.35
    assert any("within a day" in w for w in out.warnings)
    assert out.data["events"] == ["Quarterly results"]
    with pytest.raises(NoMarketDataError, match="No source in use has news"):
        run("news_and_events", FakeData())
