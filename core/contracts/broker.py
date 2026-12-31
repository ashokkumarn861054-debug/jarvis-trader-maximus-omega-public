"""Types for orders that leave this computer: broker accounts, tickets, answers, and fills.

Quantities, prices, and money are :class:`~decimal.Decimal`, because a broker compares them digit by digit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import Field

from core.contracts.schemas import OrderSide, OrderTerms, OrderType


class AccountMode(StrEnum):
    """What an account can do. The four are never mixed, and every screen shows which one it is."""

    PAPER = "paper"
    #: A broker's own demo or sandbox. Orders are real requests with invented money.
    PRACTICE = "practice"
    LIVE_READ_ONLY = "live_read_only"
    LIVE_TRADING = "live_trading"


class Environment(StrEnum):
    """Which of a broker's systems an adapter talks to. The address decides it, never a label."""

    PRACTICE = "practice"
    LIVE = "live"


class OrderOrigin(StrEnum):
    """Who prepared an order. Only a person can confirm one, whoever prepared it."""

    PERSON = "person"
    VOICE = "voice"
    ASSISTANT = "assistant"
    AGENT = "agent"
    STRATEGY = "strategy"


class Capability(StrEnum):
    """One thing a broker's interface can do. An adapter lists what it has; nothing is assumed."""

    PROFILE = "profile"
    BALANCES = "balances"
    POSITIONS = "positions"
    HOLDINGS = "holdings"
    QUOTES = "quotes"
    PREVIEW = "preview"
    FEES = "fees"
    PLACE = "place_orders"
    MODIFY = "modify_orders"
    CANCEL = "cancel_orders"
    ORDER_STATUS = "order_status"
    ORDER_BOOK = "order_book"
    FIND_BY_REFERENCE = "find_by_reference"
    FILLS = "fills"
    ATTACHED_STOPS = "attached_stops"
    SHORT_SALES = "short_sales"
    NEWS = "news"
    COMPANY_DATES = "company_dates"


class BrokerOrderStatus(StrEnum):
    """A broker's many status words, reduced to the ones that matter."""

    PENDING = "pending"
    WORKING = "working"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCEL_PENDING = "cancel_pending"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"

    @property
    def is_final(self) -> bool:
        return self in (
            BrokerOrderStatus.FILLED,
            BrokerOrderStatus.CANCELLED,
            BrokerOrderStatus.REJECTED,
            BrokerOrderStatus.EXPIRED,
        )


Product = Literal["delivery", "intraday"]
TimeInForce = Literal["DAY", "GTC"]


class BrokerOrderRequest(OrderTerms):
    """An order for an account at a broker. The account decides the mode; a request cannot ask for one."""

    account_id: str = Field(min_length=4, max_length=64)
    product: Product = "delivery"
    time_in_force: TimeInForce = "DAY"


@dataclass(frozen=True)
class SessionHealth:
    ok: bool
    detail: str
    checked_at: datetime
    expires_at: datetime | None = None


@dataclass(frozen=True)
class BrokerProfile:
    """Who the token belongs to and what that person may trade."""

    account_number: str
    environment: Environment
    #: What the broker said that shows which system this is.
    evidence: str
    currency: str
    active: bool = True
    exchanges: frozenset[str] = frozenset()
    products: frozenset[str] = frozenset()
    order_types: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Balances:
    currency: str
    cash: Decimal
    #: Money free for new orders.
    available: Decimal
    #: Total worth, when the broker reports it. Otherwise it is worked out from cash and holdings.
    equity: Decimal | None = None
    margin_used: Decimal = Decimal(0)
    #: Worth at the end of the previous day, when the broker reports it.
    opening: Decimal | None = None


@dataclass(frozen=True)
class BrokerHolding:
    """Something the account owns or owes. ``quantity`` is negative for a short position."""

    symbol: str
    broker_symbol: str
    quantity: Decimal
    average_price: Decimal
    last_price: Decimal | None
    kind: Literal["position", "holding"] = "position"
    previous_close: Decimal | None = None
    #: Bought or sold on margin, so only its gain or loss counts towards the account's worth.
    is_margin: bool = False
    #: False when the application does not know the instrument, so it cannot be priced or checked.
    recognised: bool = True
    unrealized: Decimal | None = None


@dataclass(frozen=True)
class BrokerQuote:
    bid: Decimal
    ask: Decimal
    last: Decimal
    time: datetime
    lower_limit: Decimal | None = None
    upper_limit: Decimal | None = None


@dataclass(frozen=True)
class OrderTicket:
    """Exactly what is sent. The permit is signed over every field."""

    client_ref: str
    symbol: str
    broker_symbol: str
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    limit_price: Decimal | None
    trigger_price: Decimal | None
    time_in_force: TimeInForce
    product: Product
    #: Sent with the order where the broker can attach them.
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None


@dataclass(frozen=True)
class OrderChange:
    broker_order_id: str
    client_ref: str
    symbol: str
    broker_symbol: str
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    limit_price: Decimal | None
    trigger_price: Decimal | None
    time_in_force: TimeInForce
    product: Product


@dataclass(frozen=True)
class OrderAck:
    """The broker's receipt. It says that the order arrived, not that it was filled."""

    broker_order_id: str
    status_text: str = ""


@dataclass(frozen=True)
class OrderEstimate:
    """What the broker says an order would need and cost."""

    currency: str
    margin: Decimal | None = None
    charges: Decimal | None = None


@dataclass(frozen=True)
class BrokerOrder:
    broker_order_id: str
    status: BrokerOrderStatus
    raw_status: str
    filled: Decimal
    quantity: Decimal
    average_price: Decimal | None = None
    client_ref: str | None = None
    exchange_order_id: str | None = None
    message: str = ""
    symbol: str = ""
    side: OrderSide | None = None


@dataclass(frozen=True)
class BrokerFill:
    trade_id: str
    quantity: Decimal
    price: Decimal
    time: datetime | None = None
    fee: Decimal | None = None
