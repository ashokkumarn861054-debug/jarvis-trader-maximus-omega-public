"""Answers in the shapes that the brokers' official documents show, read on 29 December 2026.

They are examples, not recordings: no account was ever connected. A test that passes with them shows that an adapter
understands the documented messages. It does not show that a connection works.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from core.contracts.broker import BrokerOrderStatus, Environment
from services.brokers.adapter import BrokerAdapter
from services.brokers.catalog import make_adapter
from services.brokers.permits import PermitOffice

Answer = Any | Callable[[httpx.Request], httpx.Response]
SECRET = "very-secret-value-1234"  # noqa: S105
S = BrokerOrderStatus


@dataclass
class Recorder:
    """Answers known requests and keeps every request it saw."""

    answers: dict[tuple[str, str], Answer]
    seen: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        answer = self.answers.get((request.method, path), self.answers.get((request.method, "*")))
        if answer is None:
            raise AssertionError(f"Not in the documentation used here: {request.method} {path}")
        return answer(request) if callable(answer) else httpx.Response(200, json=answer)

    def bodies(self, method: str) -> list[Any]:
        found = []
        for request in self.seen:
            if request.method == method and request.content:
                kind = request.headers.get("content-type", "")
                text = request.content.decode()
                found.append(json.loads(text) if "json" in kind else dict(httpx.QueryParams(text)))
        return found


@dataclass(frozen=True)
class Sample:
    """One broker's system, with its documented answers and what an adapter must make of them."""

    broker: str
    environment: Environment
    credentials: Mapping[str, str]
    symbol: str
    reads: Mapping[tuple[str, str], Answer]
    #: Where orders are placed, changed, and cancelled, with the documented answers.
    place: tuple[str, str, Answer]
    modify: tuple[str, str, Answer]
    cancel: tuple[str, str, Answer]
    refusal: Mapping[str, Any]
    refusal_status: int
    order_host: str
    order_number: str
    statuses: Mapping[str, BrokerOrderStatus]
    #: A stored order's row with another status word, as the order-status request returns it.
    with_status: Callable[[str], Mapping[tuple[str, str], Answer]]
    #: The order book without our order.
    without_order: Mapping[tuple[str, str], Answer]
    quantity: str = "10"

    def adapter(self, office: PermitOffice, recorder: Recorder) -> BrokerAdapter:
        client = httpx.Client(transport=httpx.MockTransport(recorder))
        return make_adapter(self.broker, self.environment, "acc_1", self.credentials, office, client)

    @property
    def id(self) -> str:
        return f"{self.broker}-{self.environment.value}"


# Upstox --------------------------------------------------------------------------------------------------------

_UPSTOX_ORDER = {
    "exchange": "NSE", "price": 995.0, "product": "D", "quantity": 10, "status": "open", "tag": "apexref01",
    "instrument_token": "NSE_EQ|INE002A01018", "placed_by": "4XAB12", "trading_symbol": "RELIANCE-EQ",
    "order_type": "LIMIT", "validity": "DAY", "trigger_price": 0.0, "disclosed_quantity": 0,
    "transaction_type": "BUY", "average_price": 0.0, "filled_quantity": 0, "pending_quantity": 10,
    "status_message": None, "exchange_order_id": "1100000036", "order_id": "260610000000001", "variety": "SIMPLE",
    "order_timestamp": "2026-06-10 11:00:05", "exchange_timestamp": "2026-06-10 11:00:05", "is_amo": False,
}  # fmt: skip


def _ok(data: Any) -> dict[str, Any]:
    return {"status": "success", "data": data}


def _upstox_status(word: str) -> dict[tuple[str, str], Answer]:
    return {("GET", "/v2/order/details"): _ok({**_UPSTOX_ORDER, "status": word})}


UPSTOX = Sample(
    broker="upstox",
    environment=Environment.LIVE,
    credentials={"api_key": "app-key", "api_secret": SECRET, "access_token": f"{SECRET}-token"},
    symbol="RELIANCE.NS",
    reads={
        ("GET", "/v2/user/profile"): _ok({
            "email": "someone@example.test", "exchanges": ["NSE", "BSE"], "products": ["D", "I"], "broker": "UPSTOX",
            "user_id": "4XAB12", "user_name": "Example", "order_types": ["MARKET", "LIMIT", "SL", "SL-M"],
            "user_type": "individual", "poa": False, "is_active": True,
        }),
        ("GET", "/v3/user/get-funds-and-margin"): _ok({
            "available_to_trade": {"total": 90000.5},
            "cash_available_to_trade": {
                "total": 90000.5, "margin_used": {"total": 1500.0, "delivery_margin": {"total": 1000.0}},
            },
        }),
        ("GET", "/v2/portfolio/long-term-holdings"): _ok([{
            "isin": "INE002A01018", "product": "D", "instrument_token": "NSE_EQ|INE002A01018", "average_price": 900.0,
            "last_price": 1000.0, "close_price": 990.0, "pnl": 700.0, "trading_symbol": "RELIANCE", "quantity": 7,
            "exchange": "NSE",
        }]),
        ("GET", "/v2/portfolio/short-term-positions"): _ok([
            {"instrument_token": "NSE_FO|35001", "trading_symbol": "NIFTY26JUNFUT", "product": "I", "quantity": -75,
             "average_price": 23100.0, "last_price": 23050.0, "close_price": 23080.0, "pnl": 3750.0},
            {"instrument_token": "NSE_EQ|INE467B01029", "trading_symbol": "TCS", "product": "D", "quantity": 0,
             "average_price": 0.0, "last_price": 3400.0, "close_price": 3400.0, "pnl": 0.0},
        ]),
        ("GET", "/v2/market-quote/quotes"): _ok({"NSE_EQ:RELIANCE": {
            "ohlc": {"open": 998.0, "high": 1004.0, "low": 992.0, "close": 1000.0},
            "depth": {"buy": [{"quantity": 5, "price": 999.9, "orders": 1}],
                      "sell": [{"quantity": 5, "price": 1000.1, "orders": 1}]},
            "timestamp": "2026-06-10T11:00:05.000+05:30", "instrument_token": "NSE_EQ|INE002A01018",
            "symbol": "RELIANCE", "last_price": 1000.0, "volume": 123, "lower_circuit_limit": 900.0,
            "upper_circuit_limit": 1100.0, "last_trade_time": "1781069405000",
        }}),
        ("GET", "/v2/order/details"): _ok(_UPSTOX_ORDER),
        ("GET", "/v2/order/retrieve-all"): _ok([_UPSTOX_ORDER]),
        ("GET", "/v2/order/trades"): _ok([{
            "exchange": "NSE", "product": "D", "trading_symbol": "RELIANCE-EQ", "transaction_type": "BUY",
            "exchange_order_id": "1100000036", "order_id": "260610000000001", "trade_id": "40011221",
            "exchange_timestamp": "10-Jun-2026 11:00:05", "average_price": 994.95, "quantity": 4,
        }]),
    },
    place=("POST", "/v3/order/place", {"status": "success", "data": {"order_ids": ["260610000000001"]},
                                       "metadata": {"latency": 30}}),
    modify=("PUT", "/v3/order/modify", {"status": "success", "data": {"order_id": "260610000000001"}}),
    cancel=("DELETE", "/v3/order/cancel", {"status": "success", "data": {"order_id": "260610000000001"}}),
    refusal={"status": "error", "errors": [{"error_code": "UDAPI100011", "message": "Insufficient funds",
                                            "property_path": None, "invalid_value": None}]},
    refusal_status=400,
    order_host="api-hft.upstox.com",
    order_number="260610000000001",
    statuses={
        "validation pending": S.PENDING, "put order req received": S.PENDING, "open pending": S.PENDING,
        "open": S.WORKING, "trigger pending": S.WORKING, "modify pending": S.WORKING, "not cancelled": S.WORKING,
        "cancel pending": S.CANCEL_PENDING, "complete": S.FILLED, "cancelled": S.CANCELLED, "rejected": S.REJECTED,
        "a new word": S.UNKNOWN,
    },
    with_status=_upstox_status,
    without_order={("GET", "/v2/order/retrieve-all"): _ok([{**_UPSTOX_ORDER, "tag": "someone-else"}])},
)  # fmt: skip

# Zerodha -------------------------------------------------------------------------------------------------------

_ZERODHA_ORDER = {
    "placed_by": "AB1234", "order_id": "100000000000000", "exchange_order_id": "200000000000000",
    "parent_order_id": None, "status": "OPEN", "status_message": None, "status_message_raw": None,
    "order_timestamp": "2026-06-10 11:00:05", "exchange_timestamp": "2026-06-10 11:00:05", "variety": "regular",
    "exchange": "NSE", "tradingsymbol": "RELIANCE", "instrument_token": 738561, "order_type": "LIMIT",
    "transaction_type": "BUY", "validity": "DAY", "product": "CNC", "quantity": 10, "disclosed_quantity": 0,
    "price": 995.0, "trigger_price": 0, "average_price": 0, "filled_quantity": 0, "pending_quantity": 10,
    "cancelled_quantity": 0, "tag": "apexref01", "tags": ["apexref01"],
}  # fmt: skip


def _zerodha_status(word: str) -> dict[tuple[str, str], Answer]:
    steps = [{**_ZERODHA_ORDER, "status": "PUT ORDER REQ RECEIVED"}, {**_ZERODHA_ORDER, "status": word}]
    return {("GET", "/orders/100000000000000"): _ok(steps)}


ZERODHA = Sample(
    broker="zerodha",
    environment=Environment.LIVE,
    credentials={"api_key": "app-key", "api_secret": SECRET, "access_token": f"{SECRET}-token"},
    symbol="RELIANCE.NS",
    reads={
        ("GET", "/user/profile"): _ok({
            "user_id": "AB1234", "user_type": "individual", "email": "someone@example.test", "user_name": "Example",
            "broker": "ZERODHA", "exchanges": ["NSE", "BSE"], "products": ["CNC", "NRML", "MIS"],
            "order_types": ["MARKET", "LIMIT", "SL", "SL-M"], "meta": {"demat_consent": "physical"},
        }),
        ("GET", "/user/margins"): _ok({"equity": {
            "enabled": True, "net": 99725.05,
            "available": {"adhoc_margin": 0, "cash": 99725.05, "opening_balance": 99725.05, "live_balance": 99725.05,
                          "collateral": 5000.0, "intraday_payin": 0},
            "utilised": {"debits": 1500, "exposure": 300, "m2m_realised": 0, "m2m_unrealised": 0, "span": 200,
                         "delivery": 0},
        }}),
        ("GET", "/portfolio/holdings"): _ok([{
            "tradingsymbol": "RELIANCE", "exchange": "NSE", "instrument_token": 738561, "isin": "INE002A01018",
            "product": "CNC", "price": 0, "quantity": 4, "used_quantity": 1, "t1_quantity": 2, "realised_quantity": 4,
            "average_price": 900.0, "last_price": 1000.0, "close_price": 990.0, "pnl": 700.0,
            "mtf": {"quantity": 0},
        }]),
        ("GET", "/portfolio/positions"): _ok({"net": [{
            "tradingsymbol": "NIFTY26JUNFUT", "exchange": "NFO", "instrument_token": 13238786, "product": "NRML",
            "quantity": -75, "average_price": 23100.0, "last_price": 23050.0, "close_price": 23080.0, "pnl": 3750.0,
        }], "day": []}),
        ("GET", "/orders"): _ok([_ZERODHA_ORDER]),
        ("GET", "/orders/100000000000000"): _ok([_ZERODHA_ORDER]),
        ("GET", "/orders/100000000000000/trades"): _ok([{
            "trade_id": "10000000", "order_id": "100000000000000", "exchange": "NSE", "tradingsymbol": "RELIANCE",
            "instrument_token": 738561, "product": "CNC", "average_price": 994.95, "quantity": 4,
            "exchange_order_id": "200000000000000", "transaction_type": "BUY",
            "fill_timestamp": "2026-06-10 11:00:05", "order_timestamp": "11:00:05",
            "exchange_timestamp": "2026-06-10 11:00:05",
        }]),
    },
    place=("POST", "/orders/regular", _ok({"order_id": "100000000000000"})),
    modify=("PUT", "/orders/regular/100000000000000", _ok({"order_id": "100000000000000"})),
    cancel=("DELETE", "/orders/regular/100000000000000", _ok({"order_id": "100000000000000"})),
    refusal={"status": "error", "message": "Insufficient funds. Required margin is 9560.", "error_type":
             "MarginException"},
    refusal_status=400,
    order_host="api.kite.trade",
    order_number="100000000000000",
    statuses={
        "PUT ORDER REQ RECEIVED": S.PENDING, "VALIDATION PENDING": S.PENDING, "OPEN PENDING": S.PENDING,
        "OPEN": S.WORKING, "TRIGGER PENDING": S.WORKING, "MODIFY PENDING": S.WORKING,
        "CANCEL PENDING": S.CANCEL_PENDING, "COMPLETE": S.FILLED, "CANCELLED": S.CANCELLED, "REJECTED": S.REJECTED,
        "A NEW WORD": S.UNKNOWN,
    },
    with_status=_zerodha_status,
    without_order={("GET", "/orders"): _ok([{**_ZERODHA_ORDER, "tag": None}])},
)  # fmt: skip

# Alpaca --------------------------------------------------------------------------------------------------------

_ALPACA_NUMBER = "904837e3-3b76-47ec-b432-046db621571b"
_ALPACA_ORDER = {
    "id": _ALPACA_NUMBER, "client_order_id": "apexref01", "created_at": "2026-06-10T15:00:05.123456789Z",
    "updated_at": "2026-06-10T15:00:05.123456789Z", "submitted_at": "2026-06-10T15:00:05.123456789Z",
    "filled_at": None, "expired_at": None, "canceled_at": None, "failed_at": None, "replaced_at": None,
    "replaced_by": None, "replaces": None, "asset_id": "b0b6dd9d-8b9b-48a9-ba46-b9d54906e415", "symbol": "AAPL",
    "asset_class": "us_equity", "notional": None, "qty": "10", "filled_qty": "0", "filled_avg_price": None,
    "order_class": "", "order_type": "limit", "type": "limit", "side": "buy", "time_in_force": "day",
    "limit_price": "199.5", "stop_price": None, "status": "new", "extended_hours": False, "legs": None,
}  # fmt: skip


def _alpaca_status(word: str) -> dict[tuple[str, str], Answer]:
    return {("GET", f"/v2/orders/{_ALPACA_NUMBER}"): {**_ALPACA_ORDER, "status": word}}


def _not_found(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, json={"code": 40410000, "message": "order not found"})


ALPACA = Sample(
    broker="alpaca",
    environment=Environment.PRACTICE,
    credentials={"key_id": "PKEXAMPLE", "secret_key": SECRET},
    symbol="AAPL",
    reads={
        ("GET", "/v2/account"): {
            "id": "e6fe16f3-64a4-4921-8928-cadf02f92f98", "account_number": "PA3EXAMPLE1", "status": "ACTIVE",
            "currency": "USD", "cash": "90000.5", "equity": "92000", "last_equity": "91500", "buying_power": "180001",
            "non_marginable_buying_power": "90000.5", "initial_margin": "0", "maintenance_margin": "0",
            "trading_blocked": False, "transfers_blocked": False, "account_blocked": False,
            "trade_suspended_by_user": False, "multiplier": "2", "shorting_enabled": True,
        },
        ("GET", "/v2/positions"): [{
            "asset_id": "904837e3", "symbol": "AAPL", "exchange": "NASDAQ", "asset_class": "us_equity",
            "avg_entry_price": "180", "qty": "7", "side": "long", "market_value": "1400", "cost_basis": "1260",
            "unrealized_pl": "140", "current_price": "200", "lastday_price": "198", "change_today": "0.01",
        }],
        ("GET", "/v2/stocks/AAPL/quotes/latest"): {"symbol": "AAPL", "quote": {
            "t": "2026-06-10T15:00:05.123456789Z", "ax": "V", "ap": 200.02, "as": 2, "bx": "V", "bp": 199.98, "bs": 3,
            "c": ["R"], "z": "C",
        }},
        ("GET", f"/v2/orders/{_ALPACA_NUMBER}"): _ALPACA_ORDER,
        ("GET", "/v2/orders"): [_ALPACA_ORDER],
        ("GET", "/v2/orders:by_client_order_id"): _ALPACA_ORDER,
        ("GET", "/v2/account/activities/FILL"): [
            {"activity_type": "FILL", "id": "20260610110005000::1", "cum_qty": "4", "leaves_qty": "6",
             "price": "199.45", "qty": "4", "side": "buy", "symbol": "AAPL", "order_id": _ALPACA_NUMBER,
             "transaction_time": "2026-06-10T15:00:05.123456789Z", "type": "partial_fill"},
            {"activity_type": "FILL", "id": "2", "price": "50", "qty": "1", "side": "buy", "symbol": "MSFT",
             "order_id": "another", "transaction_time": "2026-06-10T15:00:05Z", "type": "fill"},
        ],
    },
    place=("POST", "/v2/orders", _ALPACA_ORDER),
    modify=("PATCH", f"/v2/orders/{_ALPACA_NUMBER}", {**_ALPACA_ORDER, "id": "a-new-number", "replaces":
                                                     _ALPACA_NUMBER}),
    cancel=("DELETE", f"/v2/orders/{_ALPACA_NUMBER}", lambda _r: httpx.Response(204)),
    refusal={"code": 40310000, "message": "insufficient buying power", "buying_power": "0"},
    refusal_status=403,
    order_host="paper-api.alpaca.markets",
    order_number=_ALPACA_NUMBER,
    statuses={
        "accepted": S.PENDING, "pending_new": S.PENDING, "held": S.PENDING, "new": S.WORKING,
        "done_for_day": S.WORKING, "pending_replace": S.WORKING, "partially_filled": S.PARTIALLY_FILLED,
        "filled": S.FILLED, "pending_cancel": S.CANCEL_PENDING, "canceled": S.CANCELLED, "expired": S.EXPIRED,
        "rejected": S.REJECTED, "a_new_word": S.UNKNOWN,
    },
    with_status=_alpaca_status,
    without_order={("GET", "/v2/orders:by_client_order_id"): _not_found},
)  # fmt: skip

# OANDA ---------------------------------------------------------------------------------------------------------

_OANDA = "/v3/accounts/101-001-1234567-001"
_OANDA_ORDER = {
    "id": "6372", "createTime": "2026-06-10T05:30:05.123456789Z", "type": "LIMIT", "instrument": "USD_JPY",
    "units": "10000", "price": "149.500", "timeInForce": "GFD", "positionFill": "DEFAULT",
    "triggerCondition": "DEFAULT", "state": "PENDING", "clientExtensions": {"id": "apexref01"},
}  # fmt: skip


def _oanda_status(word: str) -> dict[tuple[str, str], Answer]:
    row = {**_OANDA_ORDER, "state": word}
    if word == "FILLED":
        row |= {"fillingTransactionID": "6373"}
    if word == "CANCELLED":
        row |= {"cancellingTransactionID": "6374"}
    return {
        ("GET", f"{_OANDA}/orders/6372"): {"order": row, "lastTransactionID": "6375"},
        ("GET", f"{_OANDA}/transactions/6374"): {"transaction": {"type": "ORDER_CANCEL", "reason": "CLIENT_REQUEST"}},
    }


def _oanda_missing(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, json={"errorCode": "NO_SUCH_ORDER", "errorMessage": "The order ID does not exist"})


OANDA = Sample(
    broker="oanda",
    environment=Environment.PRACTICE,
    credentials={"access_token": SECRET, "account_number": "101-001-1234567-001"},
    symbol="USDJPY",
    quantity="0.1",
    reads={
        ("GET", f"{_OANDA}/summary"): {"account": {
            "id": "101-001-1234567-001", "alias": "Primary", "currency": "USD", "balance": "90000.5",
            "NAV": "90012.5", "marginUsed": "500", "marginAvailable": "89512.5", "openTradeCount": 1,
            "openPositionCount": 1, "pendingOrderCount": 1, "hedgingEnabled": False,
        }, "lastTransactionID": "6375"},
        ("GET", f"{_OANDA}/openPositions"): {"positions": [{
            "instrument": "USD_JPY", "pl": "0", "unrealizedPL": "12",
            "long": {"units": "0", "pl": "0"},
            "short": {"units": "-10000", "averagePrice": "150.100", "tradeIDs": ["7"], "unrealizedPL": "12"},
        }], "lastTransactionID": "6375"},
        ("GET", f"{_OANDA}/pricing"): {"prices": [{
            "type": "PRICE", "time": "2026-06-10T05:30:05.123456789Z", "instrument": "USD_JPY", "tradeable": True,
            "bids": [{"price": "149.998", "liquidity": 1000000}], "asks": [{"price": "150.012", "liquidity": 1000000}],
            "closeoutBid": "149.99", "closeoutAsk": "150.02",
        }]},
        ("GET", f"{_OANDA}/orders/6372"): {"order": _OANDA_ORDER, "lastTransactionID": "6375"},
        ("GET", f"{_OANDA}/orders/@apexref01"): {"order": _OANDA_ORDER, "lastTransactionID": "6375"},
        ("GET", f"{_OANDA}/orders"): {"orders": [
            _OANDA_ORDER, {"id": "6380", "type": "STOP_LOSS", "tradeID": "7", "price": "149", "state": "PENDING"},
        ], "lastTransactionID": "6375"},
        ("GET", f"{_OANDA}/transactions/6373"): {"transaction": {
            "id": "6373", "type": "ORDER_FILL", "orderID": "6372", "instrument": "USD_JPY", "units": "10000",
            "price": "149.499", "time": "2026-06-10T05:30:06.123456789Z", "commission": "0.0000",
        }},
    },
    place=("POST", f"{_OANDA}/orders", {"orderCreateTransaction": {"id": "6372", "type": "LIMIT_ORDER"},
                                        "relatedTransactionIDs": ["6372"], "lastTransactionID": "6372"}),
    modify=("PUT", f"{_OANDA}/orders/6372", {"orderCancelTransaction": {"id": "6376", "reason":
                                             "CLIENT_REQUEST_REPLACED"}, "orderCreateTransaction": {"id": "6377"}}),
    cancel=("PUT", f"{_OANDA}/orders/6372/cancel", {"orderCancelTransaction": {"id": "6378", "orderID": "6372"}}),
    refusal={"orderRejectTransaction": {"type": "LIMIT_ORDER_REJECT", "rejectReason": "INSUFFICIENT_MARGIN"},
             "errorCode": "INSUFFICIENT_MARGIN", "errorMessage": "The account has insufficient margin"},
    refusal_status=400,
    order_host="api-fxpractice.oanda.com",
    order_number="6372",
    statuses={"PENDING": S.WORKING, "TRIGGERED": S.WORKING, "FILLED": S.FILLED, "CANCELLED": S.CANCELLED,
              "A_NEW_WORD": S.UNKNOWN},
    with_status=_oanda_status,
    without_order={("GET", f"{_OANDA}/orders/@apexref01"): _oanda_missing},
)  # fmt: skip

SAMPLES = (UPSTOX, ZERODHA, ALPACA, OANDA)
