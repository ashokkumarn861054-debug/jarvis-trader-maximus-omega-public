"""One behaviour test per execution agent. None of them can place an order."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pytest

from core.contracts.vocabulary import Timeframe
from core.exceptions import InsufficientDataError
from services.agents.framework import NeedsInput
from tests.support.agents import NOW, FakeData, populate, prices, run, walk


def market() -> FakeData:
    data = FakeData(walk("RELIANCE.NS", 600), walk("RELIANCE.NS", 1000, timeframe=Timeframe.M15, volatility=0.002))
    price = float(data.series[("RELIANCE.NS", Timeframe.D1)].closes[-1])
    return populate(data.set_quote("RELIANCE.NS", price * 0.9999, price * 1.0001))


def test_order_check_passes_on_the_risk_layers_answer_and_assumes_a_stop() -> None:
    data = market()
    out = run("order_validation", data, side="buy", quantity=5)
    assert (out.data["allowed"], out.data["controls_total"], out.data["controls_passed"]) == (False, 1, 0)
    assert out.data["order"]["stop_loss"] < data.series[("RELIANCE.NS", Timeframe.D1)].closes[-1]
    assert out.warnings
    assert data.previewed[-1]["quantity_lots"] == 5
    with pytest.raises(NeedsInput):
        run("order_validation", data, quantity=0.5)
    data.preview = {"decision": {"approved": True, "reasons": [], "checks": []}, "would_fill_now": False}
    assert "It would then wait" in run("order_validation", data, quantity=5).summary
    data.preview["would_fill_now"] = True
    assert "wait" not in run("order_validation", data, quantity=5).summary


def test_order_routing_sends_to_paper_and_never_to_real_money() -> None:
    out = run("order_routing", market())
    assert (out.data["route"], out.data["real_money"]) == ("paper", False)
    assert "1 of 2 conditions" in out.summary


def test_execution_planning_splits_a_large_order_and_sends_a_small_urgent_one() -> None:
    data = market()
    volume = data.series[("RELIANCE.NS", Timeframe.D1)].volumes[-20:].mean()
    large = run("execution_planning", data, quantity=int(volume * 0.2))
    small = run("execution_planning", data, quantity=1, urgency="high")
    assert (large.data["style"], large.data["days"]) == ("split_over_days", 4)
    assert small.data["style"] == "market"


def test_vwap_plan_adds_up_to_the_order_exactly() -> None:
    out = run("vwap_execution", market(), quantity=1000, slices=6)
    assert sum(p["quantity"] for p in out.data["schedule"]) == 1000
    assert out.data["sessions_used"] > 1


def test_twap_plan_is_equal_parts_and_repeatable() -> None:
    first = run("twap_execution", market(), quantity=100, slices=4, minutes=60)
    again = run("twap_execution", market(), quantity=100, slices=4, minutes=60)
    assert [p["quantity"] for p in first.data["schedule"]] == [25, 25, 25, 25]
    assert first.data["schedule"] == again.data["schedule"]
    assert first.data["ends_in_session"] is True


def test_limit_price_suggestion_weighs_the_saving_against_missing() -> None:
    chance = [run("limit_order_logic", FakeData(walk("RELIANCE.NS", 300 + i)), side=side, days=3)
              for i in range(10) for side in ("buy", "sell")]  # fmt: skip
    for out in chance:
        fills = [c["chance_of_fill"] for c in out.data["choices"]]
        assert fills == sorted(fills, reverse=True), "a price further away is reached less often"
    assert sum(out.data["suggested_price"] is not None for out in chance) <= 2, "a random walk has no better price"
    # Every day dips by 2% and recovers, so waiting for the dip pays.
    closes = 100 * np.exp(np.cumsum(np.random.default_rng(3).normal(0, 0.003, 400)))
    out = run("limit_order_logic", FakeData(prices("RELIANCE.NS", closes, wick=0.02)), side="buy", days=3)
    assert out.data["suggested_price"] < closes[-1] * 0.99
    assert out.data["gain"] > 0.005
    assert "better on average than trading at once" in out.summary


def test_market_order_safeguards_stop_a_closed_or_wide_market() -> None:
    data = market()
    assert run("market_order_safeguards", data).data["safe"] is True
    price = float(data.series[("RELIANCE.NS", Timeframe.D1)].closes[-1])
    data.set_quote("RELIANCE.NS", price * 0.97, price * 1.03, session_open=False)
    out = run("market_order_safeguards", data)
    assert out.data["safe"] is False
    assert len(out.data["problems"]) == 2


def test_slippage_monitoring_notices_that_fills_got_worse() -> None:
    data = market()
    data.account.fill_rows = [
        {
            "instrument": "RELIANCE.NS", "side": "SELL", "reference_price": 100.0,
            "fill_price": 100.0 - (0.01 if i < 20 else 0.2) - (i % 3) * 0.001,
            "created_at": (NOW - timedelta(days=40 - i)).isoformat(),
        }
        for i in range(40)
    ]  # fmt: skip
    out = run("slippage_monitoring", data, None)
    assert out.data["worsening"] is True
    assert out.data["recent"] > 0.0019


def test_fill_quality_places_each_fill_in_the_days_range() -> None:
    day = prices("RELIANCE.NS", [100.0] * 10, highs=[110.0] * 10, lows=[90.0] * 10)
    when = day.candles[-1].timestamp.isoformat()
    data = market().add(day)
    data.account.fill_rows = [
        {"instrument": "RELIANCE.NS", "side": "BUY", "fill_price": 90.0, "created_at": when},
        {"instrument": "RELIANCE.NS", "side": "SELL", "fill_price": 90.0, "created_at": when},
        {"instrument": "RELIANCE.NS", "side": "BUY", "fill_price": 150.0, "created_at": when},
    ]
    out = run("fill_quality_analysis", data, None)
    assert out.data["average_place"] == pytest.approx(0.5)
    assert len(out.data["outside_range"]) == 1
    data.account.fill_rows = []
    with pytest.raises(InsufficientDataError):
        run("fill_quality_analysis", data, None)


def test_duplicate_orders_are_suspected_within_five_minutes() -> None:
    out = run("duplicate_order_prevention", market(), None)
    assert [(s["first"], s["second"], s["seconds_apart"]) for s in out.data["suspects"]] == [("o1", "o2", 40.0)]


def test_reconciliation_adds_up_the_ledger_again() -> None:
    data = market()
    out = run("broker_reconciliation", data, None)
    assert (out.data["agrees"], out.data["ledger_total"]) == (True, 999_000.0)
    data.account.portfolio_data["balance"] = 1_005_000.0
    wrong = run("broker_reconciliation", data, None)
    assert wrong.data["agrees"] is False
    assert wrong.warnings
