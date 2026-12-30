"""The contract every broker adapter fulfils.

An adapter translates between one broker and this application. It decides nothing: no limits, no retries, no
judgement. It lists what the broker can do in ``capabilities``, and calling anything else is an error rather than a
guess. Placing, changing, and cancelling go through the methods here, which check the gateway's permit first, so no
adapter can forget to.
"""

from __future__ import annotations

from decimal import Decimal
from typing import ClassVar, final

from core.contracts.broker import (
    Balances,
    BrokerFill,
    BrokerHolding,
    BrokerOrder,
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
from core.exceptions import BrokerCannotError, BrokerUncertainError
from services.brokers.permits import Permit, PermitOffice
from services.brokers.transport import BrokerTransport
from services.markets.instruments import Instrument


class BrokerAdapter:
    broker: ClassVar[str]
    title: ClassVar[str]
    #: How long an order may wait, and how shares may be held. Anything else is refused and never silently changed.
    validities: ClassVar[frozenset[str]] = frozenset({"DAY"})
    products: ClassVar[frozenset[str]] = frozenset({"delivery"})

    def __init__(
        self,
        account_id: str,
        environment: Environment,
        capabilities: frozenset[Capability],
        office: PermitOffice,
        transport: BrokerTransport,
    ) -> None:
        self.account_id = account_id
        self.environment = environment
        self.capabilities = capabilities
        self._office = office
        self._http = transport

    @final
    def can(self, capability: Capability) -> bool:
        return capability in self.capabilities

    def _need(self, capability: Capability) -> None:
        if capability not in self.capabilities:
            what = capability.value.replace("_", " ")
            raise BrokerCannotError(f"{self.title} has no way to do this through its interface: {what}.")

    def close(self) -> None:
        self._http.close()

    # Instruments ----------------------------------------------------------------------------------------

    def symbol_for(self, instrument: Instrument) -> str:
        """The broker's name for an instrument. Raises :class:`BrokerCannotError` when it does not trade it."""
        raise NotImplementedError

    def quantity_error(self, instrument: Instrument, quantity: Decimal) -> str:
        """Why this broker would not take a quantity, or nothing. Shares are sold in whole numbers."""
        return "" if quantity == quantity.to_integral_value() else f"{self.title} takes whole numbers only."

    def terms_error(self, product: str, time_in_force: str) -> str:
        """Why this broker would not take an order's conditions, or nothing."""
        if time_in_force not in self.validities:
            return f"{self.title} orders end with the day." if time_in_force == "GTC" else "Choose another validity."
        if product not in self.products:
            return f"{self.title} orders cannot be {product} orders here."
        return ""

    # Reading --------------------------------------------------------------------------------------------

    def profile(self) -> BrokerProfile:
        """Who the sign-in belongs to, and proof of which system it is for."""
        raise NotImplementedError

    def balances(self) -> Balances:
        self._need(Capability.BALANCES)
        raise NotImplementedError

    def holdings(self) -> list[BrokerHolding]:
        """Everything the account owns or owes: long-term holdings and open positions."""
        self._need(Capability.POSITIONS)
        raise NotImplementedError

    def quote(self, instrument: Instrument) -> BrokerQuote:
        self._need(Capability.QUOTES)
        raise NotImplementedError

    def estimate(self, ticket: OrderTicket) -> OrderEstimate:
        """The broker's own figures for an order that has not been placed."""
        self._need(Capability.PREVIEW)
        raise NotImplementedError

    def order(self, broker_order_id: str) -> BrokerOrder:
        self._need(Capability.ORDER_STATUS)
        raise NotImplementedError

    def orders(self) -> list[BrokerOrder]:
        """Today's orders at the broker, including those placed elsewhere."""
        self._need(Capability.ORDER_BOOK)
        raise NotImplementedError

    def find(self, client_ref: str) -> BrokerOrder | None:
        """Our order by our own name for it. ``None`` means the broker answered and does not have it."""
        self._need(Capability.FIND_BY_REFERENCE)
        raise NotImplementedError

    def fills(self, broker_order_id: str) -> list[BrokerFill]:
        self._need(Capability.FILLS)
        raise NotImplementedError

    def news(self, instrument: Instrument) -> list[MediaReport]:
        """Reports of the last days about an instrument, from the broker's own news service."""
        self._need(Capability.NEWS)
        raise NotImplementedError

    def company_dates(self, instrument: Instrument) -> list[CompanyDate]:
        """Dividends, bonus issues, splits, and rights issues of a company."""
        self._need(Capability.COMPANY_DATES)
        raise NotImplementedError

    # Ordering -------------------------------------------------------------------------------------------

    @final
    def place(self, ticket: OrderTicket, permit: Permit | None) -> OrderAck:
        """Send an order. Raises :class:`BrokerUncertainError` when it is unknown whether it arrived."""
        self._need(Capability.PLACE)
        self._office.spend(permit, "place", self.account_id, ticket)
        return self._checked(self._place(ticket))

    @final
    def modify(self, change: OrderChange, permit: Permit | None) -> OrderAck:
        self._need(Capability.MODIFY)
        self._office.spend(permit, "modify", self.account_id, change)
        return self._checked(self._modify(change))

    @final
    def cancel(self, broker_order_id: str, permit: Permit | None) -> OrderAck:
        self._need(Capability.CANCEL)
        self._office.spend(permit, "cancel", self.account_id, broker_order_id)
        return self._checked(self._cancel(broker_order_id))

    def _checked(self, ack: OrderAck) -> OrderAck:
        """A receipt without an order number proves nothing."""
        if not ack.broker_order_id.strip() or len(ack.broker_order_id) > 80:
            raise BrokerUncertainError(f"{self.title} accepted the request without giving an order number.")
        return ack

    def _place(self, ticket: OrderTicket) -> OrderAck:
        raise NotImplementedError

    def _modify(self, change: OrderChange) -> OrderAck:
        raise NotImplementedError

    def _cancel(self, broker_order_id: str) -> OrderAck:
        raise NotImplementedError


def whole(quantity: Decimal, title: str) -> int:
    if quantity != quantity.to_integral_value():
        raise BrokerCannotError(f"{title} takes whole numbers only.")
    return int(quantity)
