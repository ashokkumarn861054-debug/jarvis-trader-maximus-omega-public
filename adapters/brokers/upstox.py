"""Upstox, a SEBI-registered broker in India: shares on NSE and BSE.

Written from Upstox's own API documentation, read on 29 December 2026 (links in ``docs/BROKERS.md``). Two systems:

* The real one. Reading uses ``api.upstox.com`` and orders use ``api-hft.upstox.com``. The person signs in on Upstox's
  own page, and the sign-in ends at 3:30 the next morning, Indian time.
* The sandbox, ``api-sandbox.upstox.com``. It takes, changes, and cancels orders and offers nothing else: no balance, no
  positions, and no way to look an order up again.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from adapters.brokers.common import india_symbol
from core.contracts.broker import (
    Balances,
    BrokerFill,
    BrokerHolding,
    BrokerOrder,
    BrokerOrderStatus,
    BrokerProfile,
    BrokerQuote,
    Capability,
    Environment,
    OrderAck,
    OrderChange,
    OrderEstimate,
    OrderTicket,
)
from core.contracts.news import CompanyDate, MediaReport
from core.contracts.schemas import OrderSide, OrderType
from core.exceptions import BrokerCannotError, BrokerError, BrokerRejectedError, BrokerSignInError, BrokerUncertainError
from services.brokers.adapter import BrokerAdapter, whole
from services.brokers.permits import PermitOffice
from services.brokers.transport import BrokerTransport, Refusal, decimal, mapping, optional_decimal, rows
from services.market_data.providers.base import RateGate
from services.markets.instruments import Instrument

API, ORDERS, SANDBOX = "api.upstox.com", "api-hft.upstox.com", "api-sandbox.upstox.com"
_IST = ZoneInfo("Asia/Kolkata")

#: The sandbox takes, changes, and cancels orders, and answers no question about them.
SANDBOX_CAPABILITIES = frozenset({Capability.PLACE, Capability.MODIFY, Capability.CANCEL})
CAPABILITIES = SANDBOX_CAPABILITIES | {
    Capability.PROFILE,
    Capability.BALANCES,
    Capability.POSITIONS,
    Capability.HOLDINGS,
    Capability.QUOTES,
    Capability.PREVIEW,
    Capability.FEES,
    Capability.ORDER_STATUS,
    Capability.ORDER_BOOK,
    Capability.FIND_BY_REFERENCE,
    Capability.FILLS,
    Capability.NEWS,
    Capability.COMPANY_DATES,
}

#: The seventeen status words of the documentation's appendix.
_STATUS: Mapping[str, BrokerOrderStatus] = {
    "put order req received": BrokerOrderStatus.PENDING,
    "validation pending": BrokerOrderStatus.PENDING,
    "open pending": BrokerOrderStatus.PENDING,
    "after market order req received": BrokerOrderStatus.PENDING,
    "modify after market order req received": BrokerOrderStatus.PENDING,
    "open": BrokerOrderStatus.WORKING,
    "trigger pending": BrokerOrderStatus.WORKING,
    "modify pending": BrokerOrderStatus.WORKING,
    "modify validation pending": BrokerOrderStatus.WORKING,
    "modified": BrokerOrderStatus.WORKING,
    "not modified": BrokerOrderStatus.WORKING,
    "not cancelled": BrokerOrderStatus.WORKING,
    "cancel pending": BrokerOrderStatus.CANCEL_PENDING,
    "complete": BrokerOrderStatus.FILLED,
    "cancelled": BrokerOrderStatus.CANCELLED,
    "cancelled after market order": BrokerOrderStatus.CANCELLED,
    "rejected": BrokerOrderStatus.REJECTED,
}


def read_refusal(status: int, body: Any) -> Refusal:
    errors = body.get("errors") if isinstance(body, dict) else None
    first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
    code = str(first.get("error_code") or first.get("errorCode") or "")
    if status == 423:
        return Refusal(code, "Upstox closes this service between midnight and 5:30 in the morning, Indian time.")
    return Refusal(code, str(first.get("message") or ""), sign_in=status == 401 or code == "UDAPI100050")


def transport(client: httpx.Client | None = None, secrets: tuple[str, ...] = ()) -> BrokerTransport:
    return BrokerTransport(
        "Upstox",
        (API, ORDERS, SANDBOX),
        read_refusal=read_refusal,
        # Half of what the documentation allows, because price requests count towards the same limit.
        read_gate=RateGate(((25, 1.0), (250, 60.0), (1_000, 1_800.0))),
        order_gate=RateGate(((5, 1.0), (100, 60.0), (500, 1_800.0))),
        client=client,
        secrets=secrets,
    )


def token_expiry(now: datetime) -> datetime:
    """A sign-in ends at the next 3:30 in the morning, Indian time."""
    local = now.astimezone(_IST)
    end = datetime.combine(local.date(), time(3, 30), tzinfo=_IST)
    return (end if local < end else end + timedelta(days=1)).astimezone(UTC)


class UpstoxSignIn:
    """The sign-in page is Upstox's own. This application never sees the person's password or code."""

    @staticmethod
    def address(credentials: Mapping[str, str], redirect_uri: str, state: str) -> str:
        query = {
            "response_type": "code", "client_id": credentials["api_key"], "redirect_uri": redirect_uri, "state": state
        }  # fmt: skip
        return f"https://{API}/v2/login/authorization/dialog?{urlencode(query)}"

    @staticmethod
    def finish(
        http: BrokerTransport, credentials: Mapping[str, str], redirect_uri: str, answer: Mapping[str, str],
        now: datetime,
    ) -> dict[str, str]:  # fmt: skip
        code = answer.get("code", "")
        if not code:
            raise BrokerRejectedError("Upstox did not confirm the sign-in.")
        body = mapping(
            http.call(
                "POST",
                f"https://{API}/v2/login/authorization/token",
                form={
                    "code": code, "client_id": credentials["api_key"], "client_secret": credentials["api_secret"],
                    "redirect_uri": redirect_uri, "grant_type": "authorization_code",
                },
            ),
            "Upstox",
        )  # fmt: skip
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise BrokerError("Upstox confirmed the sign-in without giving a token.")
        return {"access_token": token, "expires_at": token_expiry(now).isoformat()}


class UpstoxAdapter(BrokerAdapter):
    broker = "upstox"
    title = "Upstox"
    products = frozenset({"delivery", "intraday"})

    def __init__(
        self,
        account_id: str,
        environment: Environment,
        credentials: Mapping[str, str],
        office: PermitOffice,
        client: httpx.Client | None = None,
    ) -> None:
        self._token = credentials.get("access_token", "")
        live = environment is Environment.LIVE
        super().__init__(
            account_id, environment, CAPABILITIES if live else SANDBOX_CAPABILITIES, office,
            transport(client, (self._token, credentials.get("api_secret", ""))),
        )  # fmt: skip
        self._orders = ORDERS if live else SANDBOX

    def symbol_for(self, instrument: Instrument) -> str:
        if instrument.exchange not in ("XNSE", "XBOM") or not instrument.isin:
            raise BrokerCannotError(f"Upstox orders are available for NSE and BSE shares, not for {instrument.symbol}.")
        return f"{'NSE' if instrument.exchange == 'XNSE' else 'BSE'}_EQ|{instrument.isin}"

    def _headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        if not self._token:
            raise BrokerSignInError("Sign in to Upstox first.")
        return {"Authorization": f"Bearer {self._token}", **(extra or {})}

    def _get(self, path: str, params: Mapping[str, Any] | None = None, **headers: str) -> Any:
        extra = {name.replace("_", "-"): value for name, value in headers.items()}
        url = f"https://{API}{path}"
        body = mapping(self._http.call("GET", url, headers=self._headers(extra), params=params), "Upstox")
        return body.get("data")

    # Reading --------------------------------------------------------------------------------------------

    def profile(self) -> BrokerProfile:
        if self.environment is Environment.PRACTICE:
            return self._sandbox_profile()
        data = mapping(self._get("/v2/user/profile"), "Upstox")
        user = str(data.get("user_id") or "")
        if not user:
            raise BrokerError("Upstox's answer had no account number.")
        return BrokerProfile(
            account_number=user,
            environment=Environment.LIVE,
            evidence=f"{API} accepted the sign-in and named the account.",
            currency="INR",
            active=bool(data.get("is_active")),
            exchanges=frozenset(str(v) for v in data.get("exchanges") or ()),
            products=frozenset(str(v) for v in data.get("products") or ()),
            order_types=frozenset(str(v) for v in data.get("order_types") or ()),
        )

    def _sandbox_profile(self) -> BrokerProfile:
        """The sandbox cannot say who it is, so the token must prove that it is not for the real account."""
        try:
            self._get("/v2/user/profile")
        except (BrokerSignInError, BrokerRejectedError):
            return BrokerProfile(
                account_number="sandbox",
                environment=Environment.PRACTICE,
                evidence=f"{API} refuses this token, so it is not for a real account. Orders go to {SANDBOX}.",
                currency="INR",
                exchanges=frozenset({"NSE", "BSE"}),
                products=frozenset({"D", "I"}),
                order_types=frozenset({"LIMIT", "SL"}),
            )
        raise BrokerRejectedError(
            "This token opens a real Upstox account. Create a sandbox app at Upstox and use its token."
        )

    def balances(self) -> Balances:
        self._need(Capability.BALANCES)
        data = mapping(self._get("/v3/user/get-funds-and-margin", Api_Version="3.0"), "Upstox")
        free = mapping(data.get("available_to_trade"), "Upstox")
        cash = mapping(data.get("cash_available_to_trade"), "Upstox")
        used = mapping(cash.get("margin_used"), "Upstox")
        delivery = used.get("delivery_margin")
        spent = optional_decimal(delivery.get("total")) if isinstance(delivery, dict) else None
        blocked = (optional_decimal(used.get("total")) or Decimal(0)) - (spent or Decimal(0))
        return Balances(
            currency="INR",
            cash=decimal(cash.get("total"), "cash balance", "Upstox"),
            available=decimal(free.get("total"), "available balance", "Upstox"),
            # Money blocked for shares bought today is spent. The rest comes back when a position is closed.
            margin_used=max(Decimal(0), blocked),
        )

    def holdings(self) -> list[BrokerHolding]:
        self._need(Capability.POSITIONS)
        found = [self._holding(row, "holding") for row in rows(self._get("/v2/portfolio/long-term-holdings"), "Upstox")]
        found += [
            self._holding(row, "position") for row in rows(self._get("/v2/portfolio/short-term-positions"), "Upstox")
        ]
        return [h for h in found if h.quantity != 0]

    @staticmethod
    def _holding(row: Mapping[str, Any], kind: str) -> BrokerHolding:
        token = str(row.get("instrument_token") or "")
        name = str(row.get("trading_symbol") or row.get("tradingsymbol") or "")
        symbol, known = india_symbol(token.partition("_EQ|")[0] if "_EQ|" in token else "", name)
        return BrokerHolding(
            symbol=symbol,
            broker_symbol=token,
            quantity=decimal(row.get("quantity"), "quantity", "Upstox"),
            average_price=optional_decimal(row.get("average_price")) or Decimal(0),
            last_price=optional_decimal(row.get("last_price")),
            previous_close=optional_decimal(row.get("close_price")),
            kind="holding" if kind == "holding" else "position",
            is_margin=str(row.get("product")) not in ("D", "MTF") if kind == "position" else False,
            recognised=known,
            unrealized=optional_decimal(row.get("pnl")),
        )

    def quote(self, instrument: Instrument) -> BrokerQuote:
        self._need(Capability.QUOTES)
        key = self.symbol_for(instrument)
        data = mapping(self._get("/v2/market-quote/quotes", {"instrument_key": key}), "Upstox")
        row = next((v for v in data.values() if isinstance(v, dict) and v.get("instrument_token") == key), None)
        if row is None:
            raise BrokerError(f"Upstox has no price for {instrument.symbol}.")
        depth = row.get("depth") if isinstance(row.get("depth"), dict) else {}
        last = decimal(row.get("last_price"), "last price", "Upstox")
        try:
            at = datetime.fromisoformat(str(row.get("timestamp")))
        except ValueError:
            raise BrokerError("Upstox's price had no usable time.") from None
        if at.tzinfo is None:
            at = at.replace(tzinfo=_IST)
        return BrokerQuote(
            bid=_best(depth, "buy") or last,
            ask=_best(depth, "sell") or last,
            last=last,
            time=at.astimezone(UTC),
            lower_limit=optional_decimal(row.get("lower_circuit_limit")) or None,
            upper_limit=optional_decimal(row.get("upper_circuit_limit")) or None,
        )

    def estimate(self, ticket: OrderTicket) -> OrderEstimate:
        self._need(Capability.PREVIEW)
        line = {
            "instrument_key": ticket.broker_symbol, "quantity": whole(ticket.quantity, "Upstox"),
            "transaction_type": ticket.side.value, "product": _product(ticket), "price": float(ticket.limit_price or 0),
        }  # fmt: skip
        body = self._http.call(
            "POST", f"https://{API}/v2/charges/margin", headers=self._headers(), json_body={"instruments": [line]}
        )
        margin = mapping(mapping(body, "Upstox").get("data"), "Upstox")
        charges = mapping(
            self._get(
                "/v2/charges/brokerage",
                {
                    "instrument_token": ticket.broker_symbol, "quantity": line["quantity"], "product": line["product"],
                    "transaction_type": line["transaction_type"], "price": line["price"],
                },
            ),
            "Upstox",
        )  # fmt: skip
        cost = charges.get("charges")
        return OrderEstimate(
            currency="INR",
            margin=optional_decimal(margin.get("final_margin") or margin.get("required_margin")),
            charges=optional_decimal(cost.get("total")) if isinstance(cost, dict) else None,
        )

    def order(self, broker_order_id: str) -> BrokerOrder:
        self._need(Capability.ORDER_STATUS)
        return _order(mapping(self._get("/v2/order/details", {"order_id": broker_order_id}), "Upstox"))

    def orders(self) -> list[BrokerOrder]:
        self._need(Capability.ORDER_BOOK)
        return [_order(row) for row in rows(self._get("/v2/order/retrieve-all"), "Upstox")]

    def find(self, client_ref: str) -> BrokerOrder | None:
        self._need(Capability.FIND_BY_REFERENCE)
        return next((o for o in self.orders() if o.client_ref == client_ref), None)

    def fills(self, broker_order_id: str) -> list[BrokerFill]:
        self._need(Capability.FILLS)
        return [
            BrokerFill(
                trade_id=str(row.get("trade_id") or ""),
                quantity=decimal(row.get("quantity"), "traded quantity", "Upstox"),
                price=decimal(row.get("average_price"), "traded price", "Upstox"),
                time=_time(row.get("exchange_timestamp") or row.get("order_timestamp")),
            )
            for row in rows(self._get("/v2/order/trades", {"order_id": broker_order_id}), "Upstox")
        ]

    def news(self, instrument: Instrument) -> list[MediaReport]:
        """The last seven days. Upstox added this service on 17 April 2026, and the company dates on 11 May 2026."""
        self._need(Capability.NEWS)
        key = self.symbol_for(instrument)
        query = {"category": "instrument_keys", "instrument_keys": key, "page_size": 50}
        data = mapping(self._get("/v2/news", query), "Upstox")
        found = []
        for row in rows(data.get(key) or [], "Upstox"):
            try:
                at = datetime.fromtimestamp(float(row["published_time"]) / 1000, UTC)
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                continue  # a report without a usable time cannot be placed
            found.append(MediaReport(str(row.get("heading") or ""), str(row.get("article_link") or ""), at, self.title))
        return found

    def company_dates(self, instrument: Instrument) -> list[CompanyDate]:
        self._need(Capability.COMPANY_DATES)
        self.symbol_for(instrument)  # refuses anything but a listed share
        found = []
        for row in rows(self._get(f"/v2/fundamentals/{instrument.isin}/corporate-actions") or [], "Upstox"):
            details = {
                str(d.get("name")): str(d.get("value")) for d in row.get("event_details") or [] if isinstance(d, dict)
            }
            try:
                day = datetime.strptime(str(row.get("expiry_date")), "%d %b %Y").date()
            except ValueError:
                continue
            found.append(
                CompanyDate(
                    name=str(row.get("name") or "")[:40], day=day, amount=optional_decimal(row.get("amount")),
                    ratio=str(row["ratio"])[:20] if row.get("ratio") else None,
                    details=details.get("Details", "")[:300],
                )
            )  # fmt: skip
        return found

    # Ordering -------------------------------------------------------------------------------------------

    def _place(self, ticket: OrderTicket) -> OrderAck:
        body = {
            "quantity": whole(ticket.quantity, "Upstox"),
            "product": _product(ticket),
            "validity": "DAY",
            "price": float(ticket.limit_price or 0),
            "tag": ticket.client_ref,
            "instrument_token": ticket.broker_symbol,
            "order_type": _order_type(ticket.order_type),
            "transaction_type": ticket.side.value,
            "disclosed_quantity": 0,
            "trigger_price": float(ticket.trigger_price or 0),
            "is_amo": False,
            "slice": False,
        }
        reply = self._http.call(
            "POST", f"https://{self._orders}/v3/order/place", is_order=True, headers=self._headers(), json_body=body
        )
        data = reply.get("data") if isinstance(reply, dict) else None
        ids = data.get("order_ids") if isinstance(data, dict) else None
        if not isinstance(ids, list) or len(ids) != 1:
            raise BrokerUncertainError("Upstox took the order but did not name exactly one order number.")
        return OrderAck(str(ids[0]))

    def _modify(self, change: OrderChange) -> OrderAck:
        body = {
            "order_id": change.broker_order_id,
            "quantity": whole(change.quantity, "Upstox"),
            "validity": "DAY",
            "price": float(change.limit_price or 0),
            "order_type": _order_type(change.order_type),
            "disclosed_quantity": 0,
            "trigger_price": float(change.trigger_price or 0),
        }
        reply = self._http.call(
            "PUT", f"https://{self._orders}/v3/order/modify", is_order=True, headers=self._headers(), json_body=body
        )
        return _single(reply)

    def _cancel(self, broker_order_id: str) -> OrderAck:
        reply = self._http.call(
            "DELETE", f"https://{self._orders}/v3/order/cancel", is_order=True, headers=self._headers(),
            params={"order_id": broker_order_id},
        )  # fmt: skip
        return _single(reply)


def _single(reply: Any) -> OrderAck:
    data = reply.get("data") if isinstance(reply, dict) else None
    number = data.get("order_id") if isinstance(data, dict) else None
    if not number:
        raise BrokerUncertainError("Upstox answered without an order number.")
    return OrderAck(str(number))


def _product(ticket: OrderTicket) -> str:
    return "D" if ticket.product == "delivery" else "I"


def _order_type(kind: OrderType) -> str:
    """A stop leaves as a stop-limit. Orders without a price limit are never sent."""
    if kind is OrderType.MARKET:
        raise BrokerCannotError("Orders without a price limit are not sent to Upstox.")
    return "SL" if kind is OrderType.STOP else "LIMIT"


def _best(depth: Any, side: str) -> Decimal | None:
    levels = depth.get(side) if isinstance(depth, dict) else None
    first = levels[0] if isinstance(levels, list) and levels and isinstance(levels[0], dict) else {}
    # An empty side of the book is sent as a price of zero.
    return optional_decimal(first.get("price")) or None


def _time(raw: Any) -> datetime | None:
    for shape in ("%Y-%m-%d %H:%M:%S", "%d-%b-%Y %H:%M:%S"):
        try:
            return datetime.strptime(str(raw), shape).replace(tzinfo=_IST).astimezone(UTC)
        except ValueError:
            continue
    return None


def _order(row: Mapping[str, Any]) -> BrokerOrder:
    raw = str(row.get("status") or "")
    token = str(row.get("instrument_token") or "")
    name = str(row.get("trading_symbol") or row.get("tradingsymbol") or "")
    symbol, _ = india_symbol(token.partition("_EQ|")[0] if "_EQ|" in token else "", name)
    side = str(row.get("transaction_type") or "").upper()
    return BrokerOrder(
        broker_order_id=str(row.get("order_id") or ""),
        status=_STATUS.get(raw.lower(), BrokerOrderStatus.UNKNOWN),
        raw_status=raw,
        filled=optional_decimal(row.get("filled_quantity")) or Decimal(0),
        quantity=decimal(row.get("quantity"), "order quantity", "Upstox"),
        average_price=optional_decimal(row.get("average_price")) or None,
        client_ref=str(row["tag"]) if row.get("tag") else None,
        exchange_order_id=str(row["exchange_order_id"]) if row.get("exchange_order_id") else None,
        message=str(row.get("status_message") or row.get("status_message_raw") or ""),
        symbol=symbol,
        side=OrderSide(side) if side in ("BUY", "SELL") else None,
    )
