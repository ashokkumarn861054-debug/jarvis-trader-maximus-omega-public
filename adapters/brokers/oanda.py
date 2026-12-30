"""OANDA's practice system for currency pairs, through its v20 interface.

Written from OANDA's v20 documentation, read on 29 December 2026 (links in ``docs/BROKERS.md``). Only the practice
address is in this file. Residents of India may not trade currencies with a foreign broker for real money, so there is
no adapter for OANDA's real system.

Quantities are in lots of 100,000 everywhere else in the application and in units here, so this file converts them.
"""

from __future__ import annotations

from collections.abc import Mapping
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
from core.contracts.schemas import MarketClass, OrderSide, OrderType
from core.exceptions import (
    BrokerCannotError,
    BrokerError,
    BrokerRejectedError,
    BrokerSignInError,
    BrokerUncertainError,
    LiveTradingDisabledError,
)
from services.brokers.adapter import BrokerAdapter
from services.brokers.permits import PermitOffice
from services.brokers.transport import BrokerTransport, Refusal, decimal, mapping, optional_decimal, rows
from services.market_data.providers.base import RateGate
from services.markets.instruments import Instrument, find_instrument

PRACTICE = "api-fxpractice.oanda.com"
UNITS_PER_LOT = Decimal(100_000)

CAPABILITIES = frozenset(
    {
        Capability.PROFILE,
        Capability.BALANCES,
        Capability.POSITIONS,
        Capability.QUOTES,
        Capability.PLACE,
        Capability.MODIFY,
        Capability.CANCEL,
        Capability.ORDER_STATUS,
        Capability.ORDER_BOOK,
        Capability.FIND_BY_REFERENCE,
        Capability.FILLS,
        Capability.ATTACHED_STOPS,
        Capability.SHORT_SALES,
    }
)
_STATUS: Mapping[str, BrokerOrderStatus] = {
    "PENDING": BrokerOrderStatus.WORKING,
    "TRIGGERED": BrokerOrderStatus.WORKING,
    "FILLED": BrokerOrderStatus.FILLED,
    "CANCELLED": BrokerOrderStatus.CANCELLED,
}


def read_refusal(status: int, body: Any) -> Refusal:
    data = body if isinstance(body, dict) else {}
    rejected = data.get("orderRejectTransaction") or data.get("orderCancelRejectTransaction")
    reason = str(rejected.get("rejectReason") or "") if isinstance(rejected, dict) else ""
    code = str(data.get("errorCode") or reason)
    return Refusal(code, str(data.get("errorMessage") or reason), sign_in=status in (401, 403))


def transport(client: httpx.Client | None = None, secrets: tuple[str, ...] = ()) -> BrokerTransport:
    return BrokerTransport(
        "OANDA",
        (PRACTICE,),
        read_refusal=read_refusal,
        read_gate=RateGate(((20, 1.0),)),
        order_gate=RateGate(((5, 1.0), (60, 60.0))),
        client=client,
        secrets=secrets,
    )


class OandaAdapter(BrokerAdapter):
    broker = "oanda"
    title = "OANDA"
    validities = frozenset({"DAY", "GTC"})
    products = frozenset({"delivery", "intraday"})

    def __init__(
        self,
        account_id: str,
        environment: Environment,
        credentials: Mapping[str, str],
        office: PermitOffice,
        client: httpx.Client | None = None,
    ) -> None:
        if environment is not Environment.PRACTICE:
            raise LiveTradingDisabledError("Only OANDA's practice system can be used.")
        self._token = credentials.get("access_token", "")
        self._number = credentials.get("account_number", "")
        super().__init__(
            account_id, environment, CAPABILITIES, office, transport(client, (self._token, self._number))
        )  # fmt: skip

    def symbol_for(self, instrument: Instrument) -> str:
        # A currency future is a contract of an exchange with a last day. It must never become the pair itself.
        if instrument.market is not MarketClass.FOREX or not instrument.base_currency or instrument.expiry is not None:
            raise BrokerCannotError(f"OANDA's practice system is used for currency pairs, not for {instrument.symbol}.")
        return f"{instrument.base_currency}_{instrument.quote_currency}"

    def quantity_error(self, instrument: Instrument, quantity: Decimal) -> str:
        units = quantity * UNITS_PER_LOT
        if units < 1 or units != units.to_integral_value():
            return "OANDA trades whole units. Choose a quantity that gives a whole number of units."
        return ""

    def _headers(self) -> dict[str, str]:
        if not self._token or not self._number:
            raise BrokerSignInError("Enter the OANDA practice token and account number first.")
        return {"Authorization": f"Bearer {self._token}", "Accept-Datetime-Format": "RFC3339"}

    def _url(self, path: str) -> str:
        return f"https://{PRACTICE}/v3/accounts/{quote(self._number, safe='')}{path}"

    def _get(self, path: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return mapping(self._http.call("GET", self._url(path), headers=self._headers(), params=params), "OANDA")

    # Reading --------------------------------------------------------------------------------------------

    def _summary(self) -> dict[str, Any]:
        return mapping(self._get("/summary").get("account"), "OANDA")

    def profile(self) -> BrokerProfile:
        data = self._summary()
        number = str(data.get("id") or "")
        if not number:
            raise BrokerError("OANDA's answer had no account number.")
        return BrokerProfile(
            account_number=number,
            environment=Environment.PRACTICE,
            evidence=f"{PRACTICE} accepted the token. Practice tokens do not work on OANDA's real system.",
            currency=str(data.get("currency") or ""),
            exchanges=frozenset({"FX"}),
            products=frozenset({"margin"}),
            order_types=frozenset({"LIMIT", "STOP"}),
        )

    def balances(self) -> Balances:
        self._need(Capability.BALANCES)
        data = self._summary()
        return Balances(
            currency=str(data.get("currency") or ""),
            cash=decimal(data.get("balance"), "balance", "OANDA"),
            available=decimal(data.get("marginAvailable"), "available margin", "OANDA"),
            equity=decimal(data.get("NAV"), "account value", "OANDA"),
            margin_used=optional_decimal(data.get("marginUsed")) or Decimal(0),
        )

    def holdings(self) -> list[BrokerHolding]:
        self._need(Capability.POSITIONS)
        found = []
        for row in rows(self._get("/openPositions").get("positions"), "OANDA"):
            name = str(row.get("instrument") or "")
            for part in ("long", "short"):
                side = row.get(part)
                units = optional_decimal(side.get("units")) if isinstance(side, dict) else None
                if not isinstance(side, dict) or not units:
                    continue
                symbol = name.replace("_", "")
                found.append(
                    BrokerHolding(
                        symbol=symbol,
                        broker_symbol=name,
                        quantity=units / UNITS_PER_LOT,
                        average_price=optional_decimal(side.get("averagePrice")) or Decimal(0),
                        last_price=None,
                        is_margin=True,
                        recognised=find_instrument(symbol) is not None,
                        unrealized=optional_decimal(side.get("unrealizedPL")),
                    )
                )
        return found

    def quote(self, instrument: Instrument) -> BrokerQuote:
        self._need(Capability.QUOTES)
        name = self.symbol_for(instrument)
        found = rows(self._get("/pricing", {"instruments": name}).get("prices"), "OANDA")
        row = next((r for r in found if r.get("instrument") == name), None)
        if row is None or row.get("tradeable") is False:
            raise BrokerError(f"OANDA has no tradeable price for {instrument.symbol}.")
        bid, ask = _best(row.get("bids")), _best(row.get("asks"))
        at = exact_time(row.get("time"))
        if bid is None or ask is None or at is None:
            raise BrokerError(f"OANDA has no complete price for {instrument.symbol}.")
        return BrokerQuote(bid=bid, ask=ask, last=(bid + ask) / 2, time=at)

    def order(self, broker_order_id: str) -> BrokerOrder:
        self._need(Capability.ORDER_STATUS)
        row = self._raw_order(broker_order_id)
        # A changed order gets a new number, and the old one points to it.
        for _ in range(5):
            if not row.get("replacedByOrderID"):
                break
            row = self._raw_order(str(row["replacedByOrderID"]))
        return self._order(row)

    def _raw_order(self, specifier: str) -> dict[str, Any]:
        return mapping(self._get(f"/orders/{quote(specifier, safe='@')}").get("order"), "OANDA")

    def orders(self) -> list[BrokerOrder]:
        self._need(Capability.ORDER_BOOK)
        found = rows(self._get("/orders", {"state": "ALL", "count": 100}).get("orders"), "OANDA")
        # Stop-loss and take-profit orders belong to a position, and replaced orders live on under a new number.
        return [
            self._order(row)
            for row in found
            if row.get("type") in ("LIMIT", "STOP", "MARKET") and not row.get("replacedByOrderID")
        ]

    def find(self, client_ref: str) -> BrokerOrder | None:
        self._need(Capability.FIND_BY_REFERENCE)
        try:
            return self._order(self._raw_order(f"@{client_ref}"))
        except BrokerRejectedError:
            # OANDA answers 404 when it has no such order.
            return None

    def _order(self, row: Mapping[str, Any]) -> BrokerOrder:
        raw = str(row.get("state") or "")
        units = decimal(row.get("units"), "order units", "OANDA")
        filled = row.get("fillingTransactionID")
        price = self._fill(str(filled))[0].price if raw == "FILLED" and filled else None
        reason = ""
        status = _STATUS.get(raw, BrokerOrderStatus.UNKNOWN)
        if raw == "CANCELLED" and row.get("cancellingTransactionID"):
            reason = self._why_cancelled(str(row["cancellingTransactionID"]))
            if reason == "TIME_IN_FORCE_EXPIRED":
                status = BrokerOrderStatus.EXPIRED
        extensions = row.get("clientExtensions")
        return BrokerOrder(
            broker_order_id=str(row.get("id") or ""),
            status=status,
            raw_status=raw,
            # OANDA fills an order completely or not at all.
            filled=abs(units) / UNITS_PER_LOT if raw == "FILLED" else Decimal(0),
            quantity=abs(units) / UNITS_PER_LOT,
            average_price=price,
            client_ref=str(extensions.get("id") or "") or None if isinstance(extensions, dict) else None,
            message=reason.replace("_", " ").lower(),
            symbol=str(row.get("instrument") or "").replace("_", ""),
            side=OrderSide.BUY if units > 0 else OrderSide.SELL,
        )

    def _transaction(self, number: str) -> dict[str, Any]:
        return mapping(self._get(f"/transactions/{quote(number, safe='')}").get("transaction"), "OANDA")

    def _why_cancelled(self, number: str) -> str:
        return str(self._transaction(number).get("reason") or "")

    def _fill(self, number: str) -> list[BrokerFill]:
        row = self._transaction(number)
        return [
            BrokerFill(
                trade_id=str(row.get("id") or number),
                quantity=abs(decimal(row.get("units"), "traded units", "OANDA")) / UNITS_PER_LOT,
                price=decimal(row.get("price"), "traded price", "OANDA"),
                time=exact_time(row.get("time")),
                fee=optional_decimal(row.get("commission")),
            )
        ]

    def fills(self, broker_order_id: str) -> list[BrokerFill]:
        self._need(Capability.FILLS)
        number = self._raw_order(broker_order_id).get("fillingTransactionID")
        return self._fill(str(number)) if number else []

    # Ordering -------------------------------------------------------------------------------------------

    def _place(self, ticket: OrderTicket) -> OrderAck:
        body = self._body(ticket)
        body["clientExtensions"] = {"id": ticket.client_ref}
        if ticket.stop_loss is not None:
            body["stopLossOnFill"] = {"price": format(ticket.stop_loss, "f"), "timeInForce": "GTC"}
        if ticket.take_profit is not None:
            body["takeProfitOnFill"] = {"price": format(ticket.take_profit, "f"), "timeInForce": "GTC"}
        return self._send("POST", "/orders", body)

    def _modify(self, change: OrderChange) -> OrderAck:
        return self._send("PUT", f"/orders/{quote(change.broker_order_id, safe='')}", self._body(change))

    @staticmethod
    def _body(order: OrderTicket | OrderChange) -> dict[str, Any]:
        """A stop has a bound: the worst price it may fill at. Orders without a price limit are never sent."""
        if order.limit_price is None or order.order_type is OrderType.MARKET:
            raise BrokerCannotError("Orders without a price limit are not sent to OANDA.")
        units = order.quantity * UNITS_PER_LOT
        body: dict[str, Any] = {
            "type": "LIMIT",
            "instrument": order.broker_symbol,
            "units": format((units if order.side is OrderSide.BUY else -units).to_integral_value(), "f"),
            "price": format(order.limit_price, "f"),
            "timeInForce": "GFD" if order.time_in_force == "DAY" else "GTC",
            "positionFill": "DEFAULT",
        }
        if order.order_type is OrderType.STOP and order.trigger_price is not None:
            body |= {
                "type": "STOP", "price": format(order.trigger_price, "f"), "priceBound": format(order.limit_price, "f")
            }  # fmt: skip
        return body

    def _send(self, method: str, path: str, order: Mapping[str, Any]) -> OrderAck:
        reply = self._http.call(
            method, self._url(path), is_order=True, headers=self._headers(), json_body={"order": dict(order)}
        )
        data = reply if isinstance(reply, dict) else {}
        made = data.get("orderCreateTransaction")
        number = made.get("id") if isinstance(made, dict) else None
        if not number:
            raise BrokerUncertainError("OANDA answered without an order number.")
        ended = data.get("orderCancelTransaction")
        if method == "POST" and isinstance(ended, dict) and not data.get("orderFillTransaction"):
            return OrderAck(str(number), f"cancelled at once: {str(ended.get('reason') or 'no reason given')[:80]}")
        return OrderAck(str(number), "filled" if data.get("orderFillTransaction") else "created")

    def _cancel(self, broker_order_id: str) -> OrderAck:
        url = self._url(f"/orders/{quote(broker_order_id, safe='')}/cancel")
        self._http.call("PUT", url, is_order=True, headers=self._headers())
        return OrderAck(broker_order_id, "cancel requested")


def _best(levels: Any) -> Decimal | None:
    first = levels[0] if isinstance(levels, list) and levels and isinstance(levels[0], dict) else {}
    return optional_decimal(first.get("price")) or None
