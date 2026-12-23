"""Property-based testing with Hypothesis verifying mathematical, risk, and cryptographic invariants."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from core.contracts.schemas import DemoOrderRequest, MarketClass, MarketQuote, OHLCVCandle, OrderSide
from core.security.crypto import decrypt_aes_256_gcm, encrypt_aes_256_gcm
from services.quantitative.indicators import compute_indicators
from services.quantitative.statistical import compute_statistical_features
from services.risk.authority import IndependentRiskAuthority


@settings(max_examples=25)
@given(
    deltas=st.lists(
        st.floats(min_value=-0.005, max_value=0.005, allow_nan=False, allow_infinity=False),
        min_size=35,
        max_size=60,
    )
)
def test_indicator_and_statistical_invariants(deltas: list[float]) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    price = 1.1000
    candles: list[OHLCVCandle] = []
    for i, d in enumerate(deltas):
        o = price
        c = max(0.2, o + d)
        h = max(o, c) + 0.0005
        low_v = max(0.1, min(o, c) - 0.0005)
        candles.append(
            OHLCVCandle(
                timestamp=start + timedelta(hours=i),
                open=round(o, 5),
                high=round(h, 5),
                low=round(low_v, 5),
                close=round(c, 5),
                volume=1000.0,
            )
        )
        price = c

    snap = compute_indicators(candles)
    assert snap.rsi_14 is not None and 0.0 <= snap.rsi_14 <= 100.0
    assert snap.atr_14 is not None and snap.atr_14 >= 0.0
    assert snap.bb_upper is not None and snap.bb_middle is not None and snap.bb_lower is not None
    assert snap.bb_upper >= snap.bb_middle >= snap.bb_lower

    stat = compute_statistical_features(candles)
    assert 0.0 <= stat.hurst_exponent <= 1.0
    assert 0.0 <= stat.bayesian_bull_posterior <= 1.0
    assert stat.bayesian_ci_95[0] <= stat.bayesian_bull_posterior <= stat.bayesian_ci_95[1]
    assert stat.garman_klass_vol_ann >= 0.0


@settings(max_examples=25)
@given(
    lots=st.floats(min_value=0.01, max_value=10.0, allow_nan=False, allow_infinity=False),
    sl_pips=st.floats(min_value=5.0, max_value=200.0, allow_nan=False, allow_infinity=False),
)
def test_risk_authority_never_approves_excessive_risk(lots: float, sl_pips: float) -> None:
    auth = IndependentRiskAuthority()
    quote = MarketQuote(
        instrument="EURUSD",
        market=MarketClass.FOREX,
        bid=1.08495,
        ask=1.08505,
        spread=0.00010,
        timestamp=datetime.now(UTC),
        provider="deterministic_forex_fixture",
    )
    sl_price = round(quote.ask - sl_pips * 0.0001, 5)
    order = DemoOrderRequest(
        instrument="EURUSD",
        side=OrderSide.BUY,
        quantity_lots=round(lots, 2),
        stop_loss=sl_price,
        idempotency_key=f"hyp_{int(lots * 100)}_{int(sl_pips)}",
    )
    decision = auth.evaluate_order(
        order,
        quote,
        account_equity=10000.0,
        daily_realized_pnl=0.0,
        open_positions_count=0,
        current_exposure_lots=0.0,
        emergency_stop_active=False,
        is_duplicate_key=False,
    )
    if decision.approved:
        assert decision.computed_risk_pct <= 0.02
        assert order.quantity_lots <= 5.0


@settings(max_examples=25)
@given(payload=st.binary(min_size=1, max_size=2048))
def test_aes_256_gcm_roundtrip_property(payload: bytes) -> None:
    key = os.urandom(32)
    blob = encrypt_aes_256_gcm(payload, key, aad=b"prop_test")
    assert decrypt_aes_256_gcm(blob, key, aad=b"prop_test") == payload
