"""Zerodha, a SEBI-registered broker in India, through its Kite Connect interface: shares on NSE and BSE.

Written from the Kite Connect 3 documentation, read on 29 December 2026 (links in ``docs/BROKERS.md``). Zerodha has no
sandbox, so there is only the real system. The person signs in on Zerodha's own page, and the sign-in ends at 6:00 the
next morning, Indian time. The free plan has no prices, so this adapter does not offer them.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import quote, urlencode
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
    Capability,
    Environment,
    OrderAck,
    OrderChange,
    OrderEstimate,
    OrderTicket,
)
from core.contracts.schemas import OrderSide, OrderType
from core.exceptions import BrokerCannotError, BrokerError, BrokerRejectedError, BrokerSignInError, BrokerUncertainError
from services.brokers.adapter import BrokerAdapter, whole
from services.brokers.permits import PermitOffice
from services.brokers.transport import BrokerTransport, Refusal, decimal, mapping, optional_decimal, rows
from services.market_data.providers.base import RateGate
from services.markets.instruments import Instrument

API = "api.kite.trade"
_IST = ZoneInfo("Asia/Kolkata")

CAPABILITIES = frozenset(
    {
        Capability.PROFILE,
        Capability.BALANCES,
        Capability.POSITIONS,
        Capability.HOLDINGS,
        Capability.PREVIEW,
        Capability.FEES,
        Capability.PLACE,
        Capability.MODIFY,
        Capability.CANCEL,
        Capability.ORDER_STATUS,
        Capability.ORDER_BOOK,
        Capability.FIND_BY_REFERENCE,
        Capability.FILLS,
    }
)

_STATUS: Mapping[str, BrokerOrderStatus] = {
    "PUT ORDER REQ RECEIVED": BrokerOrderStatus.PENDING,
    "AMO REQ RECEIVED": BrokerOrderStatus.PENDING,
    "VALIDATION PENDING": BrokerOrderStatus.PENDING,
    "OPEN PENDING": BrokerOrderStatus.PENDING,
    "OPEN": BrokerOrderStatus.WORKING,
    "TRIGGER PENDING": BrokerOrderStatus.WORKING,
    "MODIFY PENDING": BrokerOrderStatus.WORKING,
    "MODIFY VALIDATION PENDING": BrokerOrderStatus.WORKING,
    "CANCEL PENDING": BrokerOrderStatus.CANCEL_PENDING,
    "COMPLETE": BrokerOrderStatus.FILLED,
    "CANCELLED": BrokerOrderStatus.CANCELLED,
    "REJECTED": BrokerOrderStatus.REJECTED,
}


def read_refusal(status: int, body: Any) -> Refusal:
    code = str(body.get("error_type") or "") if isinstance(body, dict) else ""
    message = str(body.get("message") or "") if isinstance(body, dict) else ""
    return Refusal(code, message, sign_in=code == "TokenException")


def transport(client: httpx.Client | None = None, secrets: tuple[str, ...] = ()) -> BrokerTransport:
    return BrokerTransport(
        "Zerodha",
        (API,),
        read_refusal=read_refusal,
        read_gate=RateGate(((5, 1.0), (200, 60.0))),
        order_gate=RateGate(((5, 1.0), (100, 60.0), (1_000, 86_400.0))),
        client=client,
        secrets=secrets,
    )


def token_expiry(now: datetime) -> datetime:
    """A sign-in ends at the next 6:00 in the morning, Indian time."""
    local = now.astimezone(_IST)
    end = datetime.combine(local.date(), time(6, 0), tzinfo=_IST)
    return (end if local < end else end + timedelta(days=1)).astimezone(UTC)


class ZerodhaSignIn:
    """The sign-in page is Zerodha's own. This application never sees the person's password or code."""

    @staticmethod
    def address(credentials: Mapping[str, str], redirect_uri: str, state: str) -> str:
        query = {"v": "3", "api_key": credentials["api_key"], "redirect_params": urlencode({"state": state})}
        return f"https://kite.zerodha.com/connect/login?{urlencode(query)}"

    @staticmethod
    def finish(
        http: BrokerTransport,
        credentials: Mapping[str, str],
        redirect_uri: str,
        answer: Mapping[str, str],
        now: datetime,
    ) -> dict[str, str]:
        request_token = answer.get("request_token", "")
        if not request_token:
            raise BrokerRejectedError("Zerodha did not confirm the sign-in.")
        key, secret = credentials["api_key"], credentials["api_secret"]
        checksum = hashlib.sha256(f"{key}{request_token}{secret}".encode()).hexdigest()
        body = http.call(
            "POST",
            f"https://{API}/session/token",
            headers={"X-Kite-Version": "3"},
            form={"api_key": key, "request_token": request_token, "checksum": checksum},
        )
        token = mapping(mapping(body, "Zerodha").get("data"), "Zerodha").get("access_token")
        if not isinstance(token, str) or not token:
            raise BrokerError("Zerodha confirmed the sign-in without giving a token.")
        return {"access_token": token, "expires_at": token_expiry(now).isoformat()}


class ZerodhaAdapter(BrokerAdapter):
    broker = "zerodha"
    title = "Zerodha"
    products = frozenset({"delivery", "intraday"})

    def __init__(
        self,
        account_id: str,
        environment: Environment,
        credentials: Mapping[str, str],
        office: PermitOffice,
        client: httpx.Client | None = None,
    ) -> None:
        if environment is not Environment.LIVE:
            raise BrokerCannotError("Zerodha has no practice accounts.")
        self._key, self._token = credentials.get("api_key", ""), credentials.get("access_token", "")
        secrets = (self._token, credentials.get("api_secret", ""))
        super().__init__(account_id, environment, CAPABILITIES, office, transport(client, secrets))

    def symbol_for(self, instrument: Instrument) -> str:
        if instrument.exchange not in ("XNSE", "XBOM") or not instrument.symbol.endswith((".NS", ".BO")):
            raise BrokerCannotError(
                f"Zerodha orders are available for NSE and BSE shares, not for {instrument.symbol}."
            )
        if instrument.exchange == "XNSE" and instrument.series not in (None, "EQ"):
            raise BrokerCannotError(
                f"{instrument.symbol} trades in the series {instrument.series}, and Zerodha gives such shares another "
                "name. Orders for them are not built yet, so place them in Kite."
            )
        exchange = "NSE" if instrument.exchange == "XNSE" else "BSE"
        return f"{exchange}:{instrument.symbol.rsplit('.', 1)[0]}"

    def _headers(self) -> dict[str, str]:
        if not self._token:
            raise BrokerSignInError("Sign in to Zerodha first.")
        return {"X-Kite-Version": "3", "Authorization": f"token {self._key}:{self._token}"}

    def _get(self, path: str) -> Any:
        return mapping(self._http.call("GET", f"https://{API}{path}", headers=self._headers()), "Zerodha").get("data")

    # Reading --------------------------------------------------------------------------------------------

    def profile(self) -> BrokerProfile:
        data = mapping(self._get("/user/profile"), "Zerodha")
        user = str(data.get("user_id") or "")
        if not user:
            raise BrokerError("Zerodha's answer had no account number.")
        return BrokerProfile(
            account_number=user,
            environment=Environment.LIVE,
            evidence=f"{API} accepted the sign-in and named the account. Zerodha has no practice system.",
            currency="INR",
            exchanges=frozenset(str(v) for v in data.get("exchanges") or ()),
            products=frozenset(str(v) for v in data.get("products") or ()),
            order_types=frozenset(str(v) for v in data.get("order_types") or ()),
        )

    def balances(self) -> Balances:
        self._need(Capability.BALANCES)
        equity = mapping(mapping(self._get("/user/margins"), "Zerodha").get("equity"), "Zerodha")
        available = mapping(equity.get("available"), "Zerodha")
        used = mapping(equity.get("utilised"), "Zerodha")
        blocked = sum((optional_decimal(used.get(k)) or Decimal(0) for k in ("span", "exposure")), Decimal(0))
        free = decimal(equity.get("net"), "available balance", "Zerodha")
        # Pledged shares are counted with the holdings, so what they add to the balance is taken off here.
        pledged = optional_decimal(available.get("collateral")) or Decimal(0)
        return Balances(
            currency="INR", cash=free - pledged, available=free, margin_used=max(Decimal(0), blocked)
        )  # fmt: skip

    def holdings(self) -> list[BrokerHolding]:
        self._need(Capability.POSITIONS)
        found = [_holding(row, False) for row in rows(self._get("/portfolio/holdings"), "Zerodha")]
        net = mapping(self._get("/portfolio/positions"), "Zerodha").get("net")
        found += [_holding(row, True) for row in rows(net, "Zerodha")]
        return [h for h in found if h.quantity != 0]

    def estimate(self, ticket: OrderTicket) -> OrderEstimate:
        self._need(Capability.PREVIEW)
        exchange, _, name = ticket.broker_symbol.partition(":")
        line = {
            "exchange": exchange,
            "tradingsymbol": name,
            "transaction_type": ticket.side.value,
            "variety": "regular",
            "product": _product(ticket.product),
            "order_type": _order_type(ticket.order_type),
            "quantity": whole(ticket.quantity, "Zerodha"),
            "price": float(ticket.limit_price or 0),
            "trigger_price": float(ticket.trigger_price or 0),
        }
        body = self._http.call("POST", f"https://{API}/margins/orders", headers=self._headers(), json_body=[line])
        found = rows(mapping(body, "Zerodha").get("data"), "Zerodha")
        if not found:
            raise BrokerError("Zerodha gave no figures for this order.")
        charges = found[0].get("charges")
        return OrderEstimate(
            currency="INR",
            margin=optional_decimal(found[0].get("total")),
            charges=optional_decimal(charges.get("total")) if isinstance(charges, dict) else None,
        )

    def order(self, broker_order_id: str) -> BrokerOrder:
        self._need(Capability.ORDER_STATUS)
        # The answer is every step the order took. The last one is where it stands.
        steps = rows(self._get(f"/orders/{quote(broker_order_id, safe='')}"), "Zerodha")
        if not steps:
            raise BrokerError("Zerodha has no record of this order.")
        return _order(steps[-1])

    def orders(self) -> list[BrokerOrder]:
        self._need(Capability.ORDER_BOOK)
        return [_order(row) for row in rows(self._get("/orders"), "Zerodha")]

    def find(self, client_ref: str) -> BrokerOrder | None:
        self._need(Capability.FIND_BY_REFERENCE)
        return next((o for o in self.orders() if o.client_ref == client_ref), None)

    def fills(self, broker_order_id: str) -> list[BrokerFill]:
        self._need(Capability.FILLS)
        return [
            BrokerFill(
                trade_id=str(row.get("trade_id") or ""),
                quantity=decimal(row.get("quantity", row.get("filled")), "traded quantity", "Zerodha"),
                price=decimal(row.get("average_price"), "traded price", "Zerodha"),
                time=_time(row.get("fill_timestamp") or row.get("exchange_timestamp")),
            )
            for row in rows(self._get(f"/orders/{quote(broker_order_id, safe='')}/trades"), "Zerodha")
        ]

    # Ordering -------------------------------------------------------------------------------------------

    def _place(self, ticket: OrderTicket) -> OrderAck:
        exchange, _, name = ticket.broker_symbol.partition(":")
        form = {
            "exchange": exchange,
            "tradingsymbol": name,
            "transaction_type": ticket.side.value,
            "order_type": _order_type(ticket.order_type),
            "quantity": str(whole(ticket.quantity, "Zerodha")),
            "product": _product(ticket.product),
            "validity": "DAY",
            "price": format(ticket.limit_price or Decimal(0), "f"),
            "tag": ticket.client_ref,
        }
        if ticket.trigger_price is not None:
            form["trigger_price"] = format(ticket.trigger_price, "f")
        return self._send("POST", f"https://{API}/orders/regular", form)

    def _modify(self, change: OrderChange) -> OrderAck:
        form = {
            "order_type": _order_type(change.order_type),
            "quantity": str(whole(change.quantity, "Zerodha")),
            "price": format(change.limit_price or Decimal(0), "f"),
            "validity": "DAY",
        }
        if change.trigger_price is not None:
            form["trigger_price"] = format(change.trigger_price, "f")
        return self._send("PUT", f"https://{API}/orders/regular/{quote(change.broker_order_id, safe='')}", form)

    def _cancel(self, broker_order_id: str) -> OrderAck:
        return self._send("DELETE", f"https://{API}/orders/regular/{quote(broker_order_id, safe='')}", None)

    def _send(self, method: str, url: str, form: Mapping[str, str] | None) -> OrderAck:
        reply = self._http.call(method, url, is_order=True, headers=self._headers(), form=form)
        data = reply.get("data") if isinstance(reply, dict) else None
        number = data.get("order_id") if isinstance(data, dict) else None
        if not number:
            raise BrokerUncertainError("Zerodha answered without an order number.")
        return OrderAck(str(number))


def _product(product: str) -> str:
    return "CNC" if product == "delivery" else "MIS"


def _order_type(kind: OrderType) -> str:
    """A stop leaves as a stop-limit. Orders without a price limit are never sent."""
    if kind is OrderType.MARKET:
        raise BrokerCannotError("Orders without a price limit are not sent to Zerodha.")
    return "SL" if kind is OrderType.STOP else "LIMIT"


def _holding(row: Mapping[str, Any], position: bool) -> BrokerHolding:
    exchange, name = str(row.get("exchange") or ""), str(row.get("tradingsymbol") or "")
    symbol, known = india_symbol(exchange, name)
    quantity = decimal(row.get("quantity"), "quantity", "Zerodha")
    if not position:
        # ``quantity`` leaves out shares bought yesterday, shares sold today (which are also a negative position), and
        # shares bought with a loan.
        loan = row.get("mtf")
        parts = [
            row.get("t1_quantity"),
            row.get("used_quantity"),
            loan.get("quantity") if isinstance(loan, dict) else 0,
        ]
        quantity += sum((optional_decimal(part) or Decimal(0) for part in parts), Decimal(0))
    return BrokerHolding(
        symbol=symbol,
        broker_symbol=f"{exchange}:{name}",
        quantity=quantity,
        average_price=optional_decimal(row.get("average_price")) or Decimal(0),
        last_price=optional_decimal(row.get("last_price")) or None,
        kind="position" if position else "holding",
        previous_close=optional_decimal(row.get("close_price")) or None,
        is_margin=position and str(row.get("product")) not in ("CNC", "MTF"),
        recognised=known,
        unrealized=optional_decimal(row.get("pnl")),
    )


def _time(raw: Any) -> datetime | None:
    try:
        return datetime.strptime(str(raw), "%Y-%m-%d %H:%M:%S").replace(tzinfo=_IST).astimezone(UTC)
    except ValueError:
        return None


def _order(row: Mapping[str, Any]) -> BrokerOrder:
    raw = str(row.get("status") or "")
    symbol, _ = india_symbol(str(row.get("exchange") or ""), str(row.get("tradingsymbol") or ""))
    side = str(row.get("transaction_type") or "").upper()
    return BrokerOrder(
        broker_order_id=str(row.get("order_id") or ""),
        status=_STATUS.get(raw.upper(), BrokerOrderStatus.UNKNOWN),
        raw_status=raw,
        filled=optional_decimal(row.get("filled_quantity")) or Decimal(0),
        quantity=decimal(row.get("quantity"), "order quantity", "Zerodha"),
        average_price=optional_decimal(row.get("average_price")) or None,
        client_ref=str(row["tag"]) if row.get("tag") else None,
        exchange_order_id=str(row["exchange_order_id"]) if row.get("exchange_order_id") else None,
        message=str(row.get("status_message") or row.get("status_message_raw") or ""),
        symbol=symbol,
        side=OrderSide(side) if side in ("BUY", "SELL") else None,
    )
