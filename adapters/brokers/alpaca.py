"""Alpaca, a broker in the United States: listed shares, on its practice and its real system.

Written from Alpaca's API documentation, read on 29 December 2026 (links in ``docs/BROKERS.md``). Anyone can open a
practice account with an email address. Practice keys work only on ``paper-api.alpaca.markets`` and real keys only on
``api.alpaca.markets``, so the address that accepts the keys shows which system it is.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

from adapters.brokers.common import exact_time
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
    OrderTicket,
)
from core.contracts.schemas import OrderSide, OrderType
from core.exceptions import (
    BrokerCannotError,
    BrokerError,
    BrokerRejectedError,
    BrokerSignInError,
    BrokerUncertainError,
    InvalidRequestError,
)
from services.brokers.adapter import BrokerAdapter
from services.brokers.permits import PermitOffice
from services.brokers.transport import BrokerTransport, Refusal, decimal, mapping, optional_decimal, rows
from services.market_data.providers.base import RateGate
from services.markets.instruments import Instrument, get_instrument

PAPER, LIVE, DATA = "paper-api.alpaca.markets", "api.alpaca.markets", "data.alpaca.markets"

CAPABILITIES = frozenset(
    {
        Capability.PROFILE,
        Capability.BALANCES,
        Capability.POSITIONS,
        Capability.HOLDINGS,
        Capability.QUOTES,
        Capability.PLACE,
        Capability.MODIFY,
        Capability.CANCEL,
        Capability.ORDER_STATUS,
        Capability.ORDER_BOOK,
        Capability.FIND_BY_REFERENCE,
        Capability.FILLS,
        Capability.ATTACHED_STOPS,
    }
)
#: How the instrument list names the listed shares and funds of the United States.
_EXCHANGE = "US"

_STATUS: Mapping[str, BrokerOrderStatus] = {
    "accepted": BrokerOrderStatus.PENDING,
    "pending_new": BrokerOrderStatus.PENDING,
    "accepted_for_bidding": BrokerOrderStatus.PENDING,
    "held": BrokerOrderStatus.PENDING,
    "new": BrokerOrderStatus.WORKING,
    "done_for_day": BrokerOrderStatus.WORKING,
    "pending_replace": BrokerOrderStatus.WORKING,
    "stopped": BrokerOrderStatus.WORKING,
    "suspended": BrokerOrderStatus.WORKING,
    "calculated": BrokerOrderStatus.WORKING,
    "partially_filled": BrokerOrderStatus.PARTIALLY_FILLED,
    "filled": BrokerOrderStatus.FILLED,
    "pending_cancel": BrokerOrderStatus.CANCEL_PENDING,
    "canceled": BrokerOrderStatus.CANCELLED,
    "expired": BrokerOrderStatus.EXPIRED,
    "rejected": BrokerOrderStatus.REJECTED,
}


def read_refusal(status: int, body: Any) -> Refusal:
    code = str(body.get("code") or "") if isinstance(body, dict) else ""
    message = str(body.get("message") or "") if isinstance(body, dict) else ""
    # 403 is also used for "not enough buying power", so only 401 means that the keys are wrong.
    return Refusal(code, message, sign_in=status == 401)


def transport(client: httpx.Client | None = None, secrets: tuple[str, ...] = ()) -> BrokerTransport:
    return BrokerTransport(
        "Alpaca",
        (PAPER, LIVE, DATA),
        read_refusal=read_refusal,
        read_gate=RateGate(((100, 60.0),)),
        order_gate=RateGate(((5, 1.0), (60, 60.0))),
        client=client,
        secrets=secrets,
    )


class AlpacaAdapter(BrokerAdapter):
    broker = "alpaca"
    title = "Alpaca"
    validities = frozenset({"DAY", "GTC"})

    def __init__(
        self,
        account_id: str,
        environment: Environment,
        credentials: Mapping[str, str],
        office: PermitOffice,
        client: httpx.Client | None = None,
    ) -> None:
        self._key, self._secret = credentials.get("key_id", ""), credentials.get("secret_key", "")
        super().__init__(
            account_id, environment, CAPABILITIES, office, transport(client, (self._key, self._secret))
        )  # fmt: skip
        self._host = LIVE if environment is Environment.LIVE else PAPER

    def symbol_for(self, instrument: Instrument) -> str:
        if instrument.exchange != _EXCHANGE or "." in instrument.symbol:
            raise BrokerCannotError(f"Alpaca orders are available for shares listed in the United States, not for "
                                    f"{instrument.symbol}.")  # fmt: skip
        return instrument.symbol

    def _headers(self) -> dict[str, str]:
        if not self._key or not self._secret:
            raise BrokerSignInError("Enter the Alpaca keys first.")
        return {"APCA-API-KEY-ID": self._key, "APCA-API-SECRET-KEY": self._secret}

    def _get(self, path: str, params: Mapping[str, Any] | None = None, host: str | None = None) -> Any:
        return self._http.call("GET", f"https://{host or self._host}{path}", headers=self._headers(), params=params)

    # Reading --------------------------------------------------------------------------------------------

    def _account(self) -> dict[str, Any]:
        return mapping(self._get("/v2/account"), "Alpaca")

    def profile(self) -> BrokerProfile:
        data = self._account()
        number = str(data.get("account_number") or "")
        if not number:
            raise BrokerError("Alpaca's answer had no account number.")
        blocked = any(bool(data.get(k)) for k in ("trading_blocked", "account_blocked", "trade_suspended_by_user"))
        return BrokerProfile(
            account_number=number,
            environment=self.environment,
            evidence=f"{self._host} accepted the keys. Practice and real keys each work on their own address only.",
            currency=str(data.get("currency") or "USD"),
            active=str(data.get("status")) == "ACTIVE" and not blocked,
            exchanges=frozenset({"US"}),
            products=frozenset({"delivery"}),
            order_types=frozenset({"limit", "stop_limit"}),
        )

    def balances(self) -> Balances:
        self._need(Capability.BALANCES)
        data = self._account()
        return Balances(
            currency=str(data.get("currency") or "USD"),
            cash=decimal(data.get("cash"), "cash balance", "Alpaca"),
            # Buying power can be four times the money. Only cash that is not borrowed counts as available here.
            available=max(Decimal(0), decimal(data.get("cash"), "cash balance", "Alpaca")),
            equity=decimal(data.get("equity"), "account value", "Alpaca"),
            margin_used=optional_decimal(data.get("initial_margin")) or Decimal(0),
            opening=optional_decimal(data.get("last_equity")) or None,
        )

    def holdings(self) -> list[BrokerHolding]:
        self._need(Capability.POSITIONS)
        found = []
        for row in rows(self._get("/v2/positions"), "Alpaca"):
            name = str(row.get("symbol") or "")
            quantity = abs(decimal(row.get("qty"), "quantity", "Alpaca"))
            found.append(
                BrokerHolding(
                    symbol=name,
                    broker_symbol=name,
                    quantity=-quantity if row.get("side") == "short" else quantity,
                    average_price=optional_decimal(row.get("avg_entry_price")) or Decimal(0),
                    last_price=optional_decimal(row.get("current_price")),
                    previous_close=optional_decimal(row.get("lastday_price")),
                    recognised=row.get("asset_class") == "us_equity" and _is_known(name),
                    unrealized=optional_decimal(row.get("unrealized_pl")),
                )
            )
        return found

    def quote(self, instrument: Instrument) -> BrokerQuote:
        self._need(Capability.QUOTES)
        name = quote(self.symbol_for(instrument), safe="")
        body = mapping(self._get(f"/v2/stocks/{name}/quotes/latest", {"feed": "iex"}, DATA), "Alpaca")
        row = mapping(body.get("quote"), "Alpaca")
        bid, ask = decimal(row.get("bp"), "bid", "Alpaca"), decimal(row.get("ap"), "ask", "Alpaca")
        if bid <= 0 or ask <= 0:
            raise BrokerError(f"Alpaca has no current price for {instrument.symbol}.")
        return BrokerQuote(bid=bid, ask=ask, last=(bid + ask) / 2, time=exact_time(row.get("t")) or datetime.now(UTC))

    def order(self, broker_order_id: str) -> BrokerOrder:
        self._need(Capability.ORDER_STATUS)
        row = mapping(self._get(f"/v2/orders/{quote(broker_order_id, safe='')}"), "Alpaca")
        # A changed order gets a new number, and the old one points to it.
        for _ in range(5):
            if row.get("status") != "replaced" or not row.get("replaced_by"):
                break
            row = mapping(self._get(f"/v2/orders/{quote(str(row['replaced_by']), safe='')}"), "Alpaca")
        return _order(row)

    def orders(self) -> list[BrokerOrder]:
        self._need(Capability.ORDER_BOOK)
        found = rows(self._get("/v2/orders", {"status": "all", "limit": 100}), "Alpaca")
        return [_order(row) for row in found if row.get("status") != "replaced"]

    def find(self, client_ref: str) -> BrokerOrder | None:
        self._need(Capability.FIND_BY_REFERENCE)
        try:
            row = self._get("/v2/orders:by_client_order_id", {"client_order_id": client_ref})
        except BrokerRejectedError:
            # Alpaca answers 404 when it has no such order.
            return None
        return _order(mapping(row, "Alpaca"))

    def fills(self, broker_order_id: str) -> list[BrokerFill]:
        self._need(Capability.FILLS)
        found = rows(self._get("/v2/account/activities/FILL", {"page_size": 100}), "Alpaca")
        return [
            BrokerFill(
                trade_id=str(row.get("id") or ""),
                quantity=decimal(row.get("qty"), "traded quantity", "Alpaca"),
                price=decimal(row.get("price"), "traded price", "Alpaca"),
                time=exact_time(row.get("transaction_time")),
            )
            for row in found
            if row.get("order_id") == broker_order_id
        ]

    # Ordering -------------------------------------------------------------------------------------------

    def _place(self, ticket: OrderTicket) -> OrderAck:
        body: dict[str, Any] = {
            "symbol": ticket.broker_symbol,
            "qty": format(ticket.quantity, "f"),
            "side": ticket.side.value.lower(),
            "type": _order_type(ticket.order_type),
            "time_in_force": ticket.time_in_force.lower(),
            "limit_price": format(ticket.limit_price or Decimal(0), "f"),
            "client_order_id": ticket.client_ref,
        }
        if ticket.trigger_price is not None:
            body["stop_price"] = format(ticket.trigger_price, "f")
        if ticket.stop_loss is not None or ticket.take_profit is not None:
            both = ticket.stop_loss is not None and ticket.take_profit is not None
            body["order_class"] = "bracket" if both else "oto"
            if ticket.stop_loss is not None:
                body["stop_loss"] = {"stop_price": format(ticket.stop_loss, "f")}
            if ticket.take_profit is not None:
                body["take_profit"] = {"limit_price": format(ticket.take_profit, "f")}
        reply = self._http.call(
            "POST", f"https://{self._host}/v2/orders", is_order=True, headers=self._headers(), json_body=body
        )
        return _ack(reply)

    def _modify(self, change: OrderChange) -> OrderAck:
        body = {
            "qty": format(change.quantity, "f"),
            "time_in_force": change.time_in_force.lower(),
            "limit_price": format(change.limit_price or Decimal(0), "f"),
        }
        if change.trigger_price is not None:
            body["stop_price"] = format(change.trigger_price, "f")
        url = f"https://{self._host}/v2/orders/{quote(change.broker_order_id, safe='')}"
        return _ack(self._http.call("PATCH", url, is_order=True, headers=self._headers(), json_body=body))

    def _cancel(self, broker_order_id: str) -> OrderAck:
        url = f"https://{self._host}/v2/orders/{quote(broker_order_id, safe='')}"
        self._http.call("DELETE", url, is_order=True, headers=self._headers())
        # The answer is empty: it says that the request was taken, not that the order has ended.
        return OrderAck(broker_order_id, "cancel requested")


def _ack(reply: Any) -> OrderAck:
    number = reply.get("id") if isinstance(reply, dict) else None
    if not number:
        raise BrokerUncertainError("Alpaca answered without an order number.")
    return OrderAck(str(number), str(reply.get("status") or ""))


def _order_type(kind: OrderType) -> str:
    """A stop leaves as a stop-limit. Orders without a price limit are never sent."""
    if kind is OrderType.MARKET:
        raise BrokerCannotError("Orders without a price limit are not sent to Alpaca.")
    return "stop_limit" if kind is OrderType.STOP else "limit"


def _is_known(symbol: str) -> bool:
    try:
        return get_instrument(symbol).exchange == _EXCHANGE
    except InvalidRequestError:
        return False


def _order(row: Mapping[str, Any]) -> BrokerOrder:
    raw, side = str(row.get("status") or ""), str(row.get("side") or "").upper()
    return BrokerOrder(
        broker_order_id=str(row.get("id") or ""),
        status=_STATUS.get(raw, BrokerOrderStatus.UNKNOWN),
        raw_status=raw,
        filled=optional_decimal(row.get("filled_qty")) or Decimal(0),
        quantity=decimal(row.get("qty"), "order quantity", "Alpaca"),
        average_price=optional_decimal(row.get("filled_avg_price")) or None,
        client_ref=str(row["client_order_id"]) if row.get("client_order_id") else None,
        symbol=str(row.get("symbol") or ""),
        side=OrderSide(side) if side in ("BUY", "SELL") else None,
    )
