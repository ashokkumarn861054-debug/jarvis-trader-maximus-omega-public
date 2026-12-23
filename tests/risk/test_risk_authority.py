"""Independent Risk Authority tests (Section 10 & 19)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.configuration.settings import Settings
from core.contracts.schemas import DemoOrderRequest, MarketClass, MarketQuote, OrderSide
from core.exceptions import ConfigurationError
from services.risk.authority import IndependentRiskAuthority, RiskPolicy


def _fresh_quote(instrument: str = "EURUSD", stale: bool = False) -> MarketQuote:
    return MarketQuote(
        instrument=instrument,
        market=MarketClass.FOREX,
        bid=1.08495,
        ask=1.08505,
        spread=0.00010,
        timestamp=datetime.now(UTC) - timedelta(seconds=600 if stale else 1),
        provider="deterministic_forex_fixture",
        is_stale=stale,
        staleness_seconds=600.0 if stale else 1.0,
    )


def test_valid_demo_order_approved() -> None:
    auth = IndependentRiskAuthority()
    order = DemoOrderRequest(
        instrument="EURUSD",
        side=OrderSide.BUY,
        quantity_lots=0.1,
        stop_loss=1.08005,
        take_profit=1.09505,
        idempotency_key="ord_valid_1",
    )
    decision = auth.evaluate_order(
        order,
        _fresh_quote(),
        account_equity=10000.0,
        daily_realized_pnl=0.0,
        open_positions_count=0,
        current_exposure_lots=0.0,
        emergency_stop_active=False,
        is_duplicate_key=False,
    )
    assert decision.approved is True
    assert decision.computed_risk_pct <= 0.02


def test_risk_rejections_enforced() -> None:
    auth = IndependentRiskAuthority(RiskPolicy())
    q = _fresh_quote()

    # 1. Emergency kill switch
    order = DemoOrderRequest(
        instrument="EURUSD", side=OrderSide.BUY, quantity_lots=0.1, stop_loss=1.08005, idempotency_key="key_0001"
    )
    d = auth.evaluate_order(
        order,
        q,
        account_equity=10000.0,
        daily_realized_pnl=0.0,
        open_positions_count=0,
        current_exposure_lots=0.0,
        emergency_stop_active=True,
        is_duplicate_key=False,
    )
    assert not d.approved and any("kill switch" in r for r in d.reasons)

    # 2. Excessive per-trade risk (>2%)
    big = DemoOrderRequest(
        instrument="EURUSD", side=OrderSide.BUY, quantity_lots=2.0, stop_loss=1.07005, idempotency_key="key_0002"
    )
    d2 = auth.evaluate_order(
        big,
        q,
        account_equity=10000.0,
        daily_realized_pnl=0.0,
        open_positions_count=0,
        current_exposure_lots=0.0,
        emergency_stop_active=False,
        is_duplicate_key=False,
    )
    assert not d2.approved and any("Per-trade risk" in r for r in d2.reasons)

    # 3. Missing stop-loss
    no_sl = DemoOrderRequest(instrument="EURUSD", side=OrderSide.BUY, quantity_lots=0.1, idempotency_key="key_0003")
    d3 = auth.evaluate_order(
        no_sl,
        q,
        account_equity=10000.0,
        daily_realized_pnl=0.0,
        open_positions_count=0,
        current_exposure_lots=0.0,
        emergency_stop_active=False,
        is_duplicate_key=False,
    )
    assert not d3.approved and any("Stop-loss is mandatory" in r for r in d3.reasons)

    # 4. Daily loss limit breached
    d4 = auth.evaluate_order(
        order,
        q,
        account_equity=10000.0,
        daily_realized_pnl=-600.0,
        open_positions_count=0,
        current_exposure_lots=0.0,
        emergency_stop_active=False,
        is_duplicate_key=False,
    )
    assert not d4.approved and any("Daily loss limit" in r for r in d4.reasons)

    # 5. Stale quote & duplicate key & restricted instrument
    d5 = auth.evaluate_order(
        DemoOrderRequest(
            instrument="BTCUSD", side=OrderSide.BUY, quantity_lots=0.1, stop_loss=1.0, idempotency_key="key_0005"
        ),
        _fresh_quote("BTCUSD", stale=True),
        account_equity=10000.0,
        daily_realized_pnl=0.0,
        open_positions_count=5,
        current_exposure_lots=5.0,
        emergency_stop_active=False,
        is_duplicate_key=True,
    )
    assert not d5.approved and len(d5.reasons) >= 4


def test_live_trading_cannot_be_enabled_in_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_LIVE_TRADING_ENABLED", "true")
    with pytest.raises(ConfigurationError):
        Settings.from_env()
