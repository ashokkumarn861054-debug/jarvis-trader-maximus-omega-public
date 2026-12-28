"""Nothing can reach real money, and the practice adapter keeps to its rules."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest

from adapters.brokers.oanda_sandbox import PRACTICE_BASE_URL, OandaPracticeAdapter
from core.configuration.settings import Settings
from core.contracts.schemas import OrderSide, OrderType
from core.exceptions import (
    InvalidRequestError,
    LiveTradingDisabledError,
    NotFoundError,
    PermissionDeniedError,
    ProviderUnavailableError,
)
from services.execution.live_boundary import LiveExecutionBoundary
from services.markets.instruments import get_instrument
from services.risk.authority import AccountState, IndependentRiskAuthority, MarketState
from tests.support.market import WEDNESDAY
from tests.support.trading import USER, make_desk

TOKEN, ACCOUNT = "practice-token-123", "101-001-7654321-001"


# Live boundary --------------------------------------------------------------------------------------------


def test_live_trading_is_never_ready_even_when_everything_checkable_passes():
    boundary = LiveExecutionBoundary(Settings(env="test"))
    check = boundary.evaluate_readiness(
        audit_chain_valid=True, emergency_stop_active=False, reconciled=True, practice_account_connected=True
    )
    assert not check.ready and not check.live_trading_enabled
    assert {k for k, passed in check.checks.items() if not passed} == {
        "live_broker_adapter", "live_trading_switch", "owner_authorization", "regulatory_approval"
    }  # fmt: skip
    with pytest.raises(LiveTradingDisabledError):
        boundary.assert_live_allowed()


def test_readiness_names_the_problems_it_can_see():
    check = LiveExecutionBoundary(Settings(env="test")).evaluate_readiness(
        audit_chain_valid=False, emergency_stop_active=True, reconciled=False
    )
    text = " ".join(check.blocking_reasons)
    assert "integrity check" in text and "emergency stop" in text and "balance" in text


# Practice adapter -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://api-fxtrade.oanda.com/v3",
        "https://api-fxpractice.oanda.com.evil.example/v3",
        "https://api-fxpractice.oanda.com@api-fxtrade.oanda.com/v3",
        "http://api-fxpractice.oanda.com/v3",
        "https://api-fxpractice.oanda.com:8443/v3",
    ],
)
def test_only_the_practice_host_is_accepted(url):
    with pytest.raises(LiveTradingDisabledError):
        OandaPracticeAdapter(TOKEN, ACCOUNT, base_url=url)


def approved(authority, **changes):
    """A genuine approval for a small currency order."""
    desk = make_desk(now=WEDNESDAY, currency="USD", balance=50_000.0, jurisdiction="US")
    fields = {"side": OrderSide.BUY, "stop_loss": 149.0, "take_profit": 152.0, **changes}
    order = desk.order("USDJPY", fields.pop("quantity", 0.1), fields.pop("stop_loss"), **fields)
    desk.price("USDJPY", 150.0, 150.01)
    desk.history("USDJPY", 150.0)
    instrument = get_instrument("USDJPY")
    market = MarketState(
        quote=desk.market.get_quote("USDJPY"), fx_rate=1 / 150.0, average_daily_quantity=None,
        annual_volatility=0.1, volatility_ratio=1.0, previous_close=150.0, daily_volatility=0.006,
    )  # fmt: skip
    account = AccountState("USD", 50_000.0, 50_000.0, 50_000.0)
    decision = authority.evaluate_order(USER, order, instrument, market, account, now=WEDNESDAY)
    assert decision.approved, decision.reasons
    return order, decision, instrument


def adapter(handler, authority=None):
    return OandaPracticeAdapter(
        TOKEN, ACCOUNT, authority=authority, client=httpx.Client(transport=httpx.MockTransport(handler))
    )


@pytest.fixture
def authority():
    return IndependentRiskAuthority(jurisdiction="US")


def test_an_approved_order_is_sent_with_the_right_units_and_precision(authority):
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        fill = {"id": "9981", "instrument": "USD_JPY", "units": "10000", "price": "150.012"}
        return httpx.Response(201, json={"orderFillTransaction": fill})

    order, decision, instrument = approved(authority)
    result = adapter(handler, authority).submit_market_order(USER, order, decision, instrument, now=WEDNESDAY)
    assert result["price"] == 150.012 and result["units"] == 10_000 and result["mode"] == "SANDBOX_ONLY"
    assert str(sent[0].url).startswith(PRACTICE_BASE_URL)
    body = json.loads(sent[0].content)["order"]
    assert body["units"] == "10000" and body["timeInForce"] == "FOK"
    # Yen pairs have three decimals. The old adapter always sent five, which OANDA rejects.
    assert body["stopLossOnFill"]["price"] == "149.000" and body["takeProfitOnFill"]["price"] == "152.000"
    assert body["clientExtensions"]["id"] == order.idempotency_key


def test_nothing_is_sent_without_a_current_matching_approval(authority):
    def handler(_request):
        raise AssertionError("no request may be sent")

    order, decision, instrument = approved(authority)
    guarded = adapter(handler, authority)
    changed = order.model_copy(update={"quantity_lots": 5.0})
    with pytest.raises(PermissionDeniedError):
        guarded.submit_market_order(USER, changed, decision, instrument, now=WEDNESDAY)
    with pytest.raises(PermissionDeniedError):
        guarded.submit_market_order("someone_else", order, decision, instrument, now=WEDNESDAY)
    with pytest.raises(PermissionDeniedError, match="expired"):
        guarded.submit_market_order(USER, order, decision, instrument, now=WEDNESDAY + timedelta(hours=1))
    with pytest.raises(PermissionDeniedError):
        adapter(handler, IndependentRiskAuthority()).submit_market_order(
            USER, order, decision, instrument, now=WEDNESDAY
        )
    with pytest.raises(PermissionDeniedError):
        adapter(handler).submit_market_order(USER, order, decision, instrument, now=WEDNESDAY)


def test_sell_orders_have_negative_units(authority):
    units = []

    def handler(request):
        units.append(json.loads(request.content)["order"]["units"])
        return httpx.Response(201, json={"orderFillTransaction": {"id": "1", "units": units[-1], "price": "150"}})

    order, decision, instrument = approved(authority, side=OrderSide.SELL, stop_loss=151.0, take_profit=148.0)
    adapter(handler, authority).submit_market_order(USER, order, decision, instrument, now=WEDNESDAY)
    assert units == ["-10000"]


def test_unsupported_orders_are_refused(authority):
    order, decision, _ = approved(authority)
    guarded = adapter(lambda r: httpx.Response(500), authority)
    with pytest.raises(InvalidRequestError, match="currency pairs"):
        guarded.submit_market_order(USER, order, decision, get_instrument("AAPL"), now=WEDNESDAY)
    limit, decision, instrument = approved(authority, order_type=OrderType.LIMIT, limit_price=149.9)
    with pytest.raises(InvalidRequestError):
        guarded.submit_market_order(USER, limit, decision, instrument, now=WEDNESDAY)


def test_an_unfilled_order_is_reported_as_unfilled(authority):
    order, decision, instrument = approved(authority)
    reply = {"orderCancelTransaction": {"reason": "INSUFFICIENT_LIQUIDITY"}}
    guarded = adapter(lambda r: httpx.Response(201, json=reply), authority)
    with pytest.raises(ProviderUnavailableError, match="INSUFFICIENT_LIQUIDITY"):
        guarded.submit_market_order(USER, order, decision, instrument, now=WEDNESDAY)


def _timeout(request):
    raise httpx.ReadTimeout(f"timed out reading {request.url}", request=request)


def _refused(request):
    raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        _timeout,
        _refused,
        lambda r: httpx.Response(401, json={"errorMessage": f"bad token {TOKEN}"}),
        lambda r: httpx.Response(500, text=f"failure for {ACCOUNT}"),
        lambda r: httpx.Response(400, json={"errorCode": "UNITS_INVALID", "errorMessage": ACCOUNT}),
        lambda r: httpx.Response(200, text="<html>"),
        lambda r: httpx.Response(200, json=[]),
        lambda r: httpx.Response(200, json={}),
        lambda r: httpx.Response(200, json={"account": {"balance": "many"}}),
    ],
)
def test_errors_never_reveal_the_token_or_account(handler):
    with pytest.raises(ProviderUnavailableError) as caught:
        adapter(handler).get_account_summary()
    shown = f"{caught.value} {caught.value.message} {caught.value.__cause__}"
    assert TOKEN not in shown and ACCOUNT not in shown
    assert TOKEN not in repr(adapter(handler)) and ACCOUNT not in repr(adapter(handler))


def test_a_timed_out_order_can_be_looked_up_instead_of_repeated(authority):
    order, decision, instrument = approved(authority)
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            return _timeout(request)
        assert request.url.path.endswith(f"/orders/@{order.idempotency_key}")
        return httpx.Response(200, json={"order": {"id": "55", "state": "FILLED"}})

    guarded = adapter(handler, authority)
    with pytest.raises(ProviderUnavailableError, match="before sending it again"):
        guarded.submit_market_order(USER, order, decision, instrument, now=WEDNESDAY)
    assert calls == ["POST"]
    assert guarded.find_order(order.idempotency_key)["state"] == "FILLED"
    assert adapter(lambda r: httpx.Response(404)).find_order("a/../../b") is None


def test_account_and_trades_are_read():
    def handler(request):
        if request.url.path.endswith("/summary"):
            account = {"currency": "USD", "balance": "10000.00", "NAV": "10012.50", "openTradeCount": 1}
            return httpx.Response(200, json={"account": account})
        trade = {"id": "7", "instrument": "EUR_USD", "currentUnits": "-1000", "price": "1.08", "unrealizedPL": "2.5"}
        return httpx.Response(200, json={"trades": [trade]})

    practice = adapter(handler)
    assert practice.get_account_summary()["nav"] == 10012.5
    assert practice.get_open_trades()[0] == {
        "trade_id": "7", "instrument": "EURUSD", "units": -1000.0, "price": 1.08, "unrealized": 2.5, "client_id": None
    }  # fmt: skip
    missing = OandaPracticeAdapter(None, None)
    assert not missing.is_configured()
    with pytest.raises(ProviderUnavailableError, match="not configured"):
        missing.get_account_summary()
    with pytest.raises(NotFoundError):
        adapter(lambda r: httpx.Response(404)).get_account_summary()
