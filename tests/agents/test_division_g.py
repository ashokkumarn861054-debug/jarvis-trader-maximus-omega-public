"""One behaviour test per portfolio and risk agent, on a paper account set up by hand."""

from __future__ import annotations

import numpy as np
import pytest

from services.agents.framework import NeedsInput, NotApplicable
from services.risk.analytics import Holding
from tests.support.agents import FakeData, path, populate, prices, run, walk


def account(**portfolio: object) -> FakeData:
    data = FakeData(
        walk("RELIANCE.NS", 600, volatility=0.01), walk("TCS.NS", 600, volatility=0.01),
        walk("INFY.NS", 600, volatility=0.03),
    )  # fmt: skip
    populate(data)
    data.account.portfolio_data.update(portfolio)
    return data


def test_position_sizing_risks_a_fixed_share_and_respects_the_position_limit() -> None:
    wide = run("position_sizing", account(), entry=100, stop=90, risk=0.01).data
    assert (wide["quantity"], wide["loss_at_stop"], wide["cut_by_limit"]) == (1000, 10_000, False)
    tight = run("position_sizing", account(), entry=100, stop=99.9, risk=0.01)
    assert tight.data["quantity"] == 1000  # 30% of the account in one instrument, less the 20% already held
    assert tight.data["cut_by_limit"] is True
    assert tight.warnings
    empty = account()
    empty.account.holdings_data = []
    assert run("position_sizing", empty, entry=100, stop=99.9, risk=0.01).data["quantity"] == 3000
    with pytest.raises(NeedsInput):
        run("position_sizing", account(), entry=100, stop=100)


def test_position_sizing_says_why_nothing_fits() -> None:
    full = account()
    full.account.holdings_data = [Holding("RELIANCE.NS", 300_000.0, "stocks", "INR", "RELIANCE", "Energy", 3_000.0)]
    out = run("position_sizing", full, entry=100, stop=90, risk=0.01)
    assert out.data["quantity"] == 0
    assert "You already hold so much of RELIANCE.NS" in out.summary
    out = run("position_sizing", account(), entry=90_000, stop=40_000, risk=0.01)
    assert "Even the smallest quantity (1 share) risks more than" in out.summary
    empty = account()
    empty.account.holdings_data = []
    out = run("position_sizing", empty, entry=400_000, stop=399_000, risk=0.01)
    assert "Even the smallest quantity (1 share) is worth more than the limit" in out.summary


def test_portfolio_allocation_gives_the_wild_share_less() -> None:
    out = run("portfolio_allocation", account(), symbols=["RELIANCE.NS", "TCS.NS", "INFY.NS"], method="risk_parity")
    weights = out.data["weights"]
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-6)
    assert weights["INFY.NS"] < min(weights["RELIANCE.NS"], weights["TCS.NS"])


def test_exposure_adds_long_and_short_and_compares_with_limits() -> None:
    out = run("exposure_monitoring", account())
    assert out.data["exposure"]["gross_share"] == pytest.approx(0.35)
    assert out.data["exposure"]["net_share"] == pytest.approx(0.25)
    assert out.data["over_limit"] == []
    with pytest.raises(NotApplicable):
        run("exposure_monitoring", FakeData())


def test_volatility_adjusted_size_targets_the_account_volatility() -> None:
    data = account()
    out = run("volatility_adjusted_risk", data, target=0.15)
    price = float(data.series[("RELIANCE.NS", next(iter(data.series))[1])].closes[-1])
    assert out.data["share_of_account"] * out.data["expected_volatility"] == pytest.approx(0.15, rel=0.01)
    assert out.data["quantity"] == pytest.approx(out.data["share_of_account"] * 1_000_000 / price, rel=0.01)


def test_value_at_risk_reports_the_largest_of_four_estimates_and_checks_it() -> None:
    out = run("value_at_risk", account())
    assert len(out.data["estimates"]) == 4
    assert out.data["largest"] == max(out.data["estimates"].values())
    assert out.data["share_of_account"] == pytest.approx(out.data["largest"] / 1_000_000)
    assert out.data["check"] is not None


def test_value_at_risk_in_todays_market_grows_when_the_market_is_nervous() -> None:
    rng = np.random.default_rng(90)
    moves = np.concatenate([rng.normal(0, 0.008, 480), rng.normal(0, 0.04, 20)])
    data = account()
    data.add(path("RELIANCE.NS", moves), path("TCS.NS", moves), path("INFY.NS", 0.2 * moves))
    out = run("conditional_value_at_risk", data)
    assert out.data["nervousness"] > 2
    assert out.data["loss_level"] > out.data["ordinary_level"]
    assert out.warnings


def test_expected_shortfall_finds_the_position_behind_the_worst_days() -> None:
    data = account()
    data.account.holdings_data = [
        Holding("RELIANCE.NS", 100_000, "stocks", "INR", "RELIANCE", "Energy", 1),
        Holding("INFY.NS", 100_000, "stocks", "INR", "INFY", "Technology", 1),
    ]
    out = run("expected_shortfall", data)
    assert out.data["main_cause"] == "INFY.NS"  # three times as volatile
    assert out.data["average_worst"] == pytest.approx(sum(out.data["by_position"].values()))


def test_drawdown_says_what_gain_is_needed_to_recover() -> None:
    out = run("drawdown_monitoring", account(peak_equity=1_250_000.0))
    assert out.data["drawdown"] == pytest.approx(0.2)
    assert out.data["gain_needed"] == pytest.approx(0.25)
    assert out.data["used"] == pytest.approx(2.0)
    assert out.warnings == ["New trades are refused until the account recovers."]


def test_stress_test_hurts_a_long_book_in_a_crash() -> None:
    out = run("stress_testing", account())
    assert len(out.data["scenarios"]) == 5
    assert 0 < out.data["worst_share"] < 0.35


def test_liquidity_risk_counts_days_to_sell() -> None:
    data = account()
    series = data.bars("RELIANCE.NS", next(iter(data.series))[1], 600)
    size = float(series.volumes[-20:].mean()) * 0.3  # three days at a tenth of the volume
    data.account.holdings_data = [Holding("RELIANCE.NS", 100_000, "stocks", "INR", "RELIANCE", "Energy", size)]
    out = run("liquidity_risk", data)
    assert out.data["slowest_days"] == pytest.approx(3.0, abs=0.01)
    assert out.warnings


def test_concentration_names_the_largest_holding() -> None:
    data = account()
    data.account.holdings_data[0] = Holding("RELIANCE.NS", 400_000, "stocks", "INR", "RELIANCE", "Energy", 1)
    out = run("concentration_risk", data)
    assert out.data["over_limit"] is True
    assert out.data["concentration"]["largest"]["name"] == "RELIANCE"


def test_correlation_risk_sees_positions_that_fall_together() -> None:
    moves = np.random.default_rng(91).normal(0, 0.01, 500)
    data = account()
    data.add(path("RELIANCE.NS", moves), path("TCS.NS", moves + 1e-4), path("INFY.NS", moves - 1e-4))
    out = run("correlation_risk", data)
    assert out.data["average"] == pytest.approx(1.0, abs=1e-6)
    assert out.data["spreads_risk"] is False


def test_tail_risk_tells_heavy_tails_from_normal_ones() -> None:
    rng = np.random.default_rng(92)
    heavy = run("tail_risk", FakeData(path("RELIANCE.NS", rng.standard_t(2.5, 2000) * 0.008)), bars=2000)
    normal = run("tail_risk", FakeData(path("RELIANCE.NS", rng.normal(0, 0.01, 2000))), bars=2000)
    assert heavy.data["heavy_tail"] is True
    assert heavy.data["one_in_1000"] > 1.5 * heavy.data["normal_would_say"]
    assert normal.data["one_in_1000"] < 1.25 * normal.data["normal_would_say"]


def test_risk_limit_check_offers_a_reckless_order_and_expects_a_refusal() -> None:
    data = account()
    out = run("risk_limit_enforcement", data)
    assert out.data["reckless_order_refused"] is True
    assert out.data["refused_by"] == ["order_value"]
    order = data.previewed[-1]
    assert order["quantity_lots"] * data.bars("RELIANCE.NS", next(iter(data.series))[1], 2).closes[-1] > 1e8
    data.preview = {"decision": {"approved": True, "reasons": [], "checks": []}}
    assert "accepted a reckless order" in run("risk_limit_enforcement", data).warnings[0]


def test_the_reckless_order_is_one_that_the_application_can_take() -> None:
    """A thousand accounts buy 225 million Dogecoin, and one order may hold 10 million."""
    data = account()
    data.add(prices("DOGEUSD", np.full(10, 0.047)))
    out = run("risk_limit_enforcement", data, "DOGEUSD")
    assert data.previewed[-1]["quantity_lots"] == 10_000_000
    assert "A test order of 42 times the account was refused" in out.summary
    data.add(prices("DOGEUSD", np.full(10, 0.0002)))
    small = run("risk_limit_enforcement", data, "DOGEUSD")
    assert small.data["reckless_order_refused"] is None, "an order below the account's size proves nothing"
    assert small.warnings == []


def test_safety_stops_report_your_switch_and_paused_sources() -> None:
    data = account(emergency_stop=True)
    data.add(prices("NIFTY50", [100.0, 92.0]))
    data.parts["providers"] = [{"id": "x", "title": "Feed", "status": "paused"}]
    out = run("circuit_breaker_monitoring", data, None)
    assert out.data["trading_possible"] is False
    assert out.data["paused_sources"] == ["Feed"]
    assert out.data["halt_near"] is True
