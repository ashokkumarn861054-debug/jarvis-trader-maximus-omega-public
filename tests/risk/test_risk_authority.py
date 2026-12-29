"""The independent risk authority, one control at a time.

The base case is approved. Each case then changes one fact and must be refused by exactly the control named.
"""

from __future__ import annotations

import ast
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from core.contracts.broker import BrokerOrderRequest
from core.contracts.schemas import (
    DemoOrderRequest,
    MarketClass,
    MarketQuote,
    OrderSide,
    OrderTerms,
    OrderType,
    RiskDecision,
)
from core.contracts.vocabulary import DataClass
from core.exceptions import ConfigurationError, InvalidRequestError, LiveTradingDisabledError, PermissionDeniedError
from services.markets.instruments import get_instrument
from services.risk.authority import (
    AccountState,
    IndependentRiskAuthority,
    MarketState,
    PositionState,
    RecentOrder,
    order_fingerprint,
)
from services.risk.policy import RiskPolicy, validate_limits

NOW = datetime(2026, 6, 10, 5, 30, tzinfo=UTC)
BUY, SELL = OrderSide.BUY, OrderSide.SELL


def quote(symbol: str = "RELIANCE.NS", bid: float = 1000.0, ask: float = 1000.1, **extra: Any) -> MarketQuote:
    instrument = get_instrument(symbol)
    fields: dict[str, Any] = {
        "instrument": symbol,
        "market": instrument.market,
        "bid": bid,
        "ask": ask,
        "spread": ask - bid,
        "timestamp": NOW,
        "provider": "test",
        "data_class": DataClass.LIVE,
        "session_open": True,
    }
    fields.update(extra)
    return MarketQuote(**fields)


def order(**extra: Any) -> DemoOrderRequest:
    fields: dict[str, Any] = {
        "instrument": "RELIANCE.NS",
        "side": BUY,
        "quantity_lots": 100,
        "stop_loss": 960.0,
        "take_profit": 1080.0,
        "idempotency_key": "key-000001",
        "signal_timestamp": NOW - timedelta(seconds=30),
    }
    fields.update(extra)
    return DemoOrderRequest(**fields)


MARKET = MarketState(
    quote=quote(),
    fx_rate=1.0,
    average_daily_quantity=1_000_000,
    annual_volatility=0.25,
    volatility_ratio=1.1,
    previous_close=1002.0,
    daily_volatility=0.015,
    one_day_shock=0.06,
    correlations={"TCS.NS": 0.3, "NIFTY50": 0.3, "XOM": 0.1, "MSFT": 0.3, "BTCUSD": 0.1, "INFY.NS": 0.3},
)
ACCOUNT = AccountState(currency="INR", equity=1e6, peak_equity=1e6, day_start_equity=1e6)


def position(symbol: str = "TCS.NS", notional: float = 100_000.0, **extra: Any) -> PositionState:
    instrument = get_instrument(symbol)
    fields: dict[str, Any] = {
        "symbol": symbol,
        "side": BUY,
        "quantity": 10,
        "market": instrument.market,
        "notional": notional,
        "max_leverage": instrument.max_leverage,
        "risk_to_stop": 1_000.0,
        "base_currency": instrument.base_currency,
        "quote_currency": instrument.quote_currency,
        "sector": instrument.sector,
        "issuer": instrument.issuer,
        "country": instrument.country,
        "one_day_shock": 0.06,
    }
    fields.update(extra)
    return PositionState(**fields)


def decide(
    request: DemoOrderRequest | None = None,
    market: MarketState = MARKET,
    account: AccountState = ACCOUNT,
    policy: RiskPolicy | None = None,
    **extra: Any,
) -> RiskDecision:
    request = request or order()
    authority = IndependentRiskAuthority(policy)
    return authority.evaluate_order(
        "user_1", request, get_instrument(request.instrument), market, account, now=NOW, **extra
    )


def failed(decision: RiskDecision) -> set[str]:
    return {c.control for c in decision.checks if not c.passed}


def test_the_base_case_is_approved_with_every_check_listed() -> None:
    decision = decide()
    assert decision.approved and decision.reasons == []
    # Risk is (1000.10 - 960) x 100.
    assert decision.computed_risk_amount == 4_010.0
    assert decision.computed_risk_pct == pytest.approx(0.00401)
    assert decision.order_value == 100_010.0
    assert len(decision.checks) >= 25
    assert all(c.detail for c in decision.checks)


FX_MARKET = replace(MARKET, quote=quote("EURUSD", 1.1000, 1.1001), fx_rate=90.0, previous_close=1.1)
FX_ORDER = order(instrument="EURUSD", quantity_lots=0.1, stop_loss=1.0950, take_profit=1.12)


#: Apple for a rupee account: five shares at 200 dollars are worth 90,000 rupees.
US_MARKET = replace(MARKET, quote=quote("AAPL", 199.99, 200.01), fx_rate=90.0, previous_close=200.0)
US_ORDER = order(instrument="AAPL", quantity_lots=5, stop_loss=190.0, take_profit=230.0)


CASES: list[tuple[str, dict[str, Any]]] = [
    ("emergency_stop", {"account": replace(ACCOUNT, emergency_stop=True)}),
    ("venue_connection", {"account": replace(ACCOUNT, venue_connected=False)}),
    ("reconciliation", {"account": replace(ACCOUNT, reconciled=False)}),
    ("account_value", {"account": replace(ACCOUNT, unpriced_symbols=("TCS.NS",))}),
    ("account_value", {"account": replace(ACCOUNT, stale_symbols=("TCS.NS",))}),
    ("data_consistency", {"account": replace(ACCOUNT, price_kinds=frozenset({True}))}),
    ("daily_loss", {"account": replace(ACCOUNT, day_start_equity=1_060_000.0, peak_equity=1_060_000.0)}),
    ("daily_loss", {"account": replace(ACCOUNT, day_start_equity=0.0)}),
    ("drawdown", {"account": replace(ACCOUNT, peak_equity=1_120_000.0)}),
    ("fresh_data", {"market": replace(MARKET, quote=quote(is_stale=True, stale_reason="it is 9 minutes old"))}),
    ("liquidity_spread", {"market": replace(MARKET, quote=quote(ask=1005.0))}),
    ("abnormal_price", {"market": replace(MARKET, previous_close=850.0)}),
    ("liquidity_volume", {"market": replace(MARKET, average_daily_quantity=1_500)}),
    ("volatility", {"market": replace(MARKET, annual_volatility=3.0)}),
    ("volatility", {"market": replace(MARKET, annual_volatility=float("nan"))}),
    ("volatility_spike", {"market": replace(MARKET, volatility_ratio=5.0)}),
    ("reference_history", {"market": replace(MARKET, previous_close=None)}),
    ("reference_history", {"market": replace(MARKET, annual_volatility=None)}),
    ("signal_age", {"request": order(signal_timestamp=NOW - timedelta(minutes=6))}),
    ("signal_age", {"request": order(signal_timestamp=NOW + timedelta(minutes=2))}),
    ("signal_age", {"request": order(signal_timestamp=NOW.replace(tzinfo=None))}),
    (
        "order_rate",
        {
            "account": replace(
                ACCOUNT,
                recent_orders=tuple(RecentOrder("TCS.NS", BUY, i, NOW - timedelta(minutes=i)) for i in range(1, 21)),
            )
        },
    ),
    (
        "duplicate_order",
        {"account": replace(ACCOUNT, recent_orders=(RecentOrder("RELIANCE.NS", BUY, 100, NOW),))},
    ),
    ("quantity", {"request": order(quantity_lots=10.5)}),
    ("short_selling", {"request": order(side=SELL, stop_loss=1040.0, take_profit=950.0)}),
    ("stop_loss", {"request": order(stop_loss=1000.05)}),
    ("take_profit", {"request": order(take_profit=990.0)}),
    ("order_type", {"request": order(order_type=OrderType.STOP, stop_price=999.0)}),
    ("order_type", {"request": order(order_type=OrderType.STOP)}),
    ("order_type", {"request": order(order_type=OrderType.LIMIT)}),
    ("risk_per_trade", {"request": order(quantity_lots=250, stop_loss=900.0)}),
    ("total_open_risk", {"account": replace(ACCOUNT, positions=(position(risk_to_stop=58_000.0),))}),
    ("total_open_risk", {"account": replace(ACCOUNT, positions=(position(notional=70_000.0, risk_to_stop=None),))}),
    (
        "open_positions",
        {"policy": RiskPolicy(max_open_positions=1), "account": replace(ACCOUNT, positions=(position(),))},
    ),
    ("order_value", {"policy": RiskPolicy(max_order_value_multiple=0.05)}),
    ("portfolio_exposure", {"policy": RiskPolicy(max_gross_exposure_multiple=0.05)}),
    (
        "margin",
        {"account": replace(ACCOUNT, positions=(position("NIFTY50", 850_000.0),))},
    ),
    ("concentration", {"account": replace(ACCOUNT, positions=(position("RELIANCE.NS", 250_000.0),))}),
    ("concentration", {"account": replace(ACCOUNT, positions=(position("RELIANCE.BO", 250_000.0),))}),
    ("sector_concentration", {"account": replace(ACCOUNT, positions=(position("XOM", 550_000.0),))}),
    ("losing_streak", {"account": replace(ACCOUNT, losing_streak=5)}),
    (
        "broker_concentration",
        {"policy": RiskPolicy(max_broker_share_pct=0.5), "account": replace(ACCOUNT, broker_share=0.8)},
    ),
    (
        "daily_order_count",
        {
            "account": replace(
                ACCOUNT,
                day_started_at=NOW - timedelta(hours=4),
                recent_orders=tuple(RecentOrder("TCS.NS", BUY, 1, NOW - timedelta(hours=2)) for _ in range(60)),
            )
        },
    ),
    (
        "strategy_order_rate",
        {
            "request": order(strategy_tag="momentum"),
            "account": replace(
                ACCOUNT,
                recent_orders=tuple(
                    RecentOrder("TCS.NS", BUY, i, NOW - timedelta(minutes=i), "momentum") for i in range(1, 11)
                ),
            ),
        },
    ),
    (
        "country_concentration",
        {
            "request": US_ORDER,
            "market": US_MARKET,
            "account": replace(ACCOUNT, positions=(position("MSFT", 350_000.0),)),
        },
    ),
    (
        "foreign_currency",
        {
            "request": US_ORDER,
            "market": US_MARKET,
            "account": replace(ACCOUNT, positions=(position("BTCUSD", 550_000.0),)),
        },
    ),
    (
        "correlated_exposure",
        {
            "market": replace(MARKET, correlations={"TCS.NS": 0.8}),
            "account": replace(ACCOUNT, positions=(position("TCS.NS", 550_000.0),)),
        },
    ),
    (
        "gap_loss",
        {"account": replace(ACCOUNT, positions=(position("NIFTY50", 700_000.0, one_day_shock=0.36),))},
    ),
    (
        "currency_lots",
        {
            "request": FX_ORDER,
            "market": FX_MARKET,
            "account": replace(ACCOUNT, positions=(position("GBPJPY", 100_000.0, quantity=5.0),)),
        },
    ),
    (
        "currency_concentration",
        {
            "request": FX_ORDER,
            "market": FX_MARKET,
            "account": replace(ACCOUNT, positions=tuple(position("USDJPY", 1_000.0, quantity=0.01) for _ in range(3))),
        },
    ),
]


@pytest.mark.parametrize(("control", "changes"), CASES, ids=[f"{i}-{c[0]}" for i, c in enumerate(CASES)])
def test_each_control_refuses_on_its_own(control: str, changes: dict[str, Any]) -> None:
    decision = decide(**changes)
    assert not decision.approved
    assert failed(decision) == {control}
    assert decision.approval_token is None
    assert decision.reasons and all(r.endswith(".") for r in decision.reasons)


def test_every_control_in_the_source_has_a_case() -> None:
    source = Path("services/risk/authority.py").read_text()
    controls = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add":
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                controls.add(node.args[0].value)
    covered = {c[0] for c in CASES} | {"valid_numbers", "valid_quote", "equity", "instrument_permitted"}
    assert controls == covered


def exposure(correlations: dict[str, float], *held: PositionState) -> float | None:
    """Share of equity that counts as one bet with the order, or ``None`` when nothing does."""
    decision = decide(market=replace(MARKET, correlations=correlations), account=replace(ACCOUNT, positions=held))
    return next((c.value for c in decision.checks if c.control == "correlated_exposure"), None)


def test_what_counts_as_one_bet() -> None:
    held = position("TCS.NS", 200_000.0)
    assert exposure({"TCS.NS": 0.69}, held) is None
    assert exposure({"TCS.NS": 0.70}, held) == pytest.approx(0.30001)
    # Without enough shared history nobody can say that two holdings are independent.
    assert exposure({}, held) == pytest.approx(0.30001)
    # A short position in something that moves the other way gains and loses with the new one.
    short = replace(held, side=SELL)
    assert exposure({"TCS.NS": 0.9}, short) is None
    assert exposure({"TCS.NS": -0.9}, short) == pytest.approx(0.30001)
    # Another listing of the same company is the same bet, whatever the figures say.
    assert exposure({"RELIANCE.BO": 0.0}, position("RELIANCE.BO", 100_000.0)) == pytest.approx(0.20001)


def test_a_missing_history_is_assumed_to_jump_by_a_tenth() -> None:
    held = position("TCS.NS", 200_000.0, one_day_shock=None)
    decision = decide(market=replace(MARKET, one_day_shock=None), account=replace(ACCOUNT, positions=(held,)))
    gap = next(c for c in decision.checks if c.control == "gap_loss")
    assert gap.value == pytest.approx(0.030001)


def test_only_orders_for_a_named_account_can_be_approved() -> None:
    authority = IndependentRiskAuthority()
    fields = order().model_dump(exclude={"account_mode"})
    first = BrokerOrderRequest(**fields, account_id="brk_first")
    decision = authority.evaluate_order("user_1", first, get_instrument("RELIANCE.NS"), MARKET, ACCOUNT, now=NOW)
    assert decision.approved
    authority.verify_approval(decision, "user_1", first, NOW)
    # The approval is for this account, product, and validity only, and never for the paper account.
    changes = ({"account_id": "brk_second"}, {"product": "intraday"}, {"time_in_force": "GTC"})
    for changed in (*(first.model_copy(update=c) for c in changes), order()):
        with pytest.raises(PermissionDeniedError):
            authority.verify_approval(decision, "user_1", changed, NOW)
    bare = OrderTerms(**fields)
    with pytest.raises(LiveTradingDisabledError):
        authority.evaluate_order("user_1", bare, get_instrument("RELIANCE.NS"), MARKET, ACCOUNT, now=NOW)


def test_an_order_without_a_stop_counts_as_risking_everything() -> None:
    decision = decide(order(stop_loss=None, take_profit=None))
    assert {"stop_loss", "risk_per_trade", "total_open_risk"} == failed(decision)
    assert decision.computed_risk_amount == 100_010.0


@pytest.mark.parametrize("field", ["equity", "peak_equity", "day_start_equity"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_numbers_that_are_not_numbers_are_refused(field: str, bad: float) -> None:
    """The old authority approved orders when equity was NaN."""
    decision = decide(account=replace(ACCOUNT, **{field: bad}))
    assert not decision.approved and "valid_numbers" in failed(decision)
    assert math.isfinite(decision.computed_risk_pct)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 0.0, -1.0])
def test_an_unusable_exchange_rate_is_refused(bad: float) -> None:
    decision = decide(market=replace(MARKET, fx_rate=bad))
    assert failed(decision) & {"valid_numbers", "valid_quote"}


def test_unusable_quotes_are_refused() -> None:
    crossed = quote().model_copy(update={"bid": 1001.0, "ask": 1000.0})
    assert "valid_quote" in failed(decide(market=replace(MARKET, quote=crossed)))
    broken = quote().model_copy(update={"bid": float("nan")})
    assert "valid_numbers" in failed(decide(market=replace(MARKET, quote=broken)))


@pytest.mark.parametrize("equity", [0.0, -100.0])
def test_an_empty_account_cannot_trade(equity: float) -> None:
    decision = decide(account=replace(ACCOUNT, equity=equity))
    assert "equity" in failed(decision)


@pytest.mark.parametrize("symbol", ["NIFTY50", "ES"])
def test_instruments_that_are_not_for_paper_trading_are_refused(symbol: str) -> None:
    market = replace(MARKET, quote=quote(symbol))
    decision = decide(order(instrument=symbol, quantity_lots=1), market)
    assert "instrument_permitted" in failed(decision)


def test_real_money_orders_are_never_evaluated() -> None:
    request = order().model_copy(update={"account_mode": "live"})
    with pytest.raises(LiveTradingDisabledError):
        decide(request)
    authority = IndependentRiskAuthority()
    with pytest.raises(LiveTradingDisabledError):
        authority.verify_approval(decide(), "user_1", request, NOW)


def test_the_second_check_of_a_waiting_order_ignores_the_signals_age() -> None:
    old = order(signal_timestamp=NOW - timedelta(days=2))
    assert failed(decide(old)) == {"signal_age"}
    assert decide(old, triggered=True).approved


# Approvals ------------------------------------------------------------------------------------------------


def _approve(authority: IndependentRiskAuthority, request: DemoOrderRequest) -> RiskDecision:
    decision = authority.evaluate_order("user_1", request, get_instrument(request.instrument), MARKET, ACCOUNT, now=NOW)
    assert decision.approved
    return decision


def test_an_approval_covers_one_exact_order_for_one_user_for_a_short_time() -> None:
    authority = IndependentRiskAuthority()
    request = order()
    decision = _approve(authority, request)
    authority.verify_approval(decision, "user_1", request, NOW)
    for changed in (
        {"quantity_lots": 101},
        {"side": SELL},
        {"stop_loss": 950.0},
        {"take_profit": None},
        {"instrument": "TCS.NS"},
        {"idempotency_key": "key-000002"},
        {"order_type": OrderType.LIMIT, "limit_price": 999.0},
    ):
        with pytest.raises(PermissionDeniedError, match="does not match"):
            authority.verify_approval(decision, "user_1", request.model_copy(update=changed), NOW)
    with pytest.raises(PermissionDeniedError, match="does not match"):
        authority.verify_approval(decision, "user_2", request, NOW)
    with pytest.raises(PermissionDeniedError, match="expired"):
        authority.verify_approval(decision, "user_1", request, NOW + timedelta(seconds=31))
    with pytest.raises(PermissionDeniedError, match="does not match"):
        IndependentRiskAuthority().verify_approval(decision, "user_1", request, NOW)


@pytest.mark.parametrize("token", [None, "", "1", "abc.def", ".", "99999999999."])
def test_malformed_approvals_are_refused(token: str | None) -> None:
    authority = IndependentRiskAuthority()
    decision = _approve(authority, order()).model_copy(update={"approval_token": token})
    with pytest.raises(PermissionDeniedError):
        authority.verify_approval(decision, "user_1", order(), NOW)


def test_flipping_a_refusal_to_approved_does_not_help() -> None:
    authority = IndependentRiskAuthority()
    refused = decide(order(stop_loss=None))
    forged = refused.model_copy(update={"approved": True, "reasons": []})
    with pytest.raises(PermissionDeniedError):
        authority.verify_approval(forged, "user_1", order(stop_loss=None), NOW)


def test_the_fingerprint_does_not_depend_on_letter_case() -> None:
    assert order_fingerprint("u", order(instrument="reliance.ns")) == order_fingerprint("u", order())


# Policy ---------------------------------------------------------------------------------------------------


def test_a_users_limits_only_tighten() -> None:
    policy = RiskPolicy()
    looser = {k: v * 10 for k, v in policy.as_dict().items() if k != "duplicate_window_seconds"}
    assert policy.tightened(looser) == policy
    tighter = policy.tightened({"max_open_positions": 2, "duplicate_window_seconds": 30, "unknown": 1})
    assert tighter.max_open_positions == 2 and tighter.duplicate_window_seconds == 30
    assert policy.tightened({"duplicate_window_seconds": 1}).duplicate_window_seconds == 3
    decision = decide(limits=RiskPolicy(max_risk_per_trade_pct=0.001))
    assert failed(decision) == {"risk_per_trade"}


def test_the_operator_cannot_go_beyond_the_hard_ceilings() -> None:
    assert RiskPolicy.from_json('{"max_open_positions": 5}').max_open_positions == 5
    for raw in (
        '{"max_risk_per_trade_pct": 0.5}',
        '{"max_daily_loss_pct": 1}',
        '{"max_open_positions": 0}',
        '{"max_open_positions": 2.5}',
        '{"max_open_positions": true}',
        '{"made_up": 1}',
        '{"max_risk_per_trade_pct": NaN}',
        "[1]",
        "not json",
    ):
        with pytest.raises(ConfigurationError):
            RiskPolicy.from_json(raw)
    with pytest.raises(InvalidRequestError):
        validate_limits({"max_risk_per_trade_pct": -1})


# Properties -----------------------------------------------------------------------------------------------


@settings(max_examples=300, deadline=None)
@given(
    quantity=st.integers(min_value=1, max_value=5_000),
    stop=st.floats(min_value=500.0, max_value=1_100.0),
    held=st.lists(st.floats(min_value=0, max_value=400_000), max_size=6),
    risk=st.floats(min_value=0, max_value=50_000),
    equity=st.floats(min_value=1_000, max_value=5_000_000),
)
def test_whatever_is_approved_is_within_every_limit(
    quantity: int, stop: float, held: list[float], risk: float, equity: float
) -> None:
    account = AccountState(
        currency="INR",
        equity=equity,
        peak_equity=equity,
        day_start_equity=equity,
        positions=tuple(position("TCS.NS", n, risk_to_stop=risk) for n in held),
    )
    decision = decide(order(quantity_lots=quantity, stop_loss=round(stop, 1), take_profit=None), account=account)
    if not decision.approved:
        assert decision.approval_token is None and decision.reasons
        return
    policy = RiskPolicy()
    value = quantity * 1000.1
    assert (1000.1 - round(stop, 1)) * quantity <= policy.max_risk_per_trade_pct * equity * 1.000001
    assert risk * len(held) + (1000.1 - round(stop, 1)) * quantity <= policy.max_open_risk_pct * equity * 1.000001
    assert value <= policy.max_symbol_exposure_pct * equity * 1.000001
    assert sum(held) + value <= policy.max_margin_use_pct * equity * 1.000001
    assert len(held) < policy.max_open_positions
    assert get_instrument("RELIANCE.NS").market is MarketClass.STOCKS
