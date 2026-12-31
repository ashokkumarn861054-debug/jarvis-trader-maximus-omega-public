"""The life of an order that goes to a broker.

An order is stored before anything is sent, and each step it takes is stored as an event. The table below is the only
place that says which steps exist. A broker's messages can arrive late, twice, or in the wrong order, so
:func:`follow` decides what each one still means: a finished order never opens again, and the filled quantity never
falls.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from core.contracts.broker import BrokerOrder, BrokerOrderStatus
from core.exceptions import ConflictError


class OrderState(StrEnum):
    #: Checked and stored, waiting for the owner's confirmation. Nothing has been sent.
    DRAFT = "draft"
    #: A check failed. Final.
    REFUSED = "refused"
    #: The owner did not confirm in time, or withdrew it. Final.
    WITHDRAWN = "withdrawn"
    #: Confirmed and approved. The request is about to leave, or has left without an answer yet.
    SENDING = "sending"
    #: The request left and no clear answer came. The account takes no new orders until this is resolved.
    UNCERTAIN = "uncertain"
    #: The request certainly never reached the broker. Final.
    NOT_SENT = "not_sent"
    #: The broker has it and has not said that it is open yet.
    ACCEPTED = "accepted"
    WORKING = "working"
    PARTIALLY_FILLED = "partially_filled"
    CANCEL_PENDING = "cancel_pending"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


FINAL = frozenset(
    {
        OrderState.REFUSED,
        OrderState.WITHDRAWN,
        OrderState.NOT_SENT,
        OrderState.FILLED,
        OrderState.CANCELLED,
        OrderState.REJECTED,
        OrderState.EXPIRED,
    }
)
#: At the broker and not finished.
OPEN = frozenset({OrderState.ACCEPTED, OrderState.WORKING, OrderState.PARTIALLY_FILLED, OrderState.CANCEL_PENDING})
#: Might exist at the broker. While there is one, nobody knows what the account holds.
UNRESOLVED = frozenset({OrderState.SENDING, OrderState.UNCERTAIN})

_AT_BROKER = frozenset(
    {
        OrderState.ACCEPTED,
        OrderState.WORKING,
        OrderState.PARTIALLY_FILLED,
        OrderState.CANCEL_PENDING,
        OrderState.FILLED,
        OrderState.CANCELLED,
        OrderState.REJECTED,
        OrderState.EXPIRED,
    }
)

_STEPS: dict[OrderState, frozenset[OrderState]] = {
    OrderState.DRAFT: frozenset({OrderState.SENDING, OrderState.REFUSED, OrderState.WITHDRAWN}),
    OrderState.SENDING: _AT_BROKER | {OrderState.UNCERTAIN, OrderState.NOT_SENT},
    OrderState.UNCERTAIN: _AT_BROKER | {OrderState.NOT_SENT},
    OrderState.ACCEPTED: _AT_BROKER - {OrderState.ACCEPTED},
    OrderState.WORKING: _AT_BROKER - {OrderState.ACCEPTED, OrderState.WORKING},
    OrderState.PARTIALLY_FILLED: _AT_BROKER - {OrderState.ACCEPTED, OrderState.PARTIALLY_FILLED},
    # A cancel can lose the race: the order may fill, or the exchange may refuse the cancel and keep it open.
    OrderState.CANCEL_PENDING: _AT_BROKER - {OrderState.ACCEPTED, OrderState.CANCEL_PENDING},
    **{state: frozenset() for state in FINAL},
}


def can_step(start: OrderState, end: OrderState) -> bool:
    return end in _STEPS[start]


def require_step(start: OrderState, end: OrderState) -> None:
    if not can_step(start, end):
        raise ConflictError(f"An order that is {start.value.replace('_', ' ')} cannot become {end.value}.")


_FROM_BROKER: dict[BrokerOrderStatus, OrderState] = {
    BrokerOrderStatus.PENDING: OrderState.ACCEPTED,
    BrokerOrderStatus.WORKING: OrderState.WORKING,
    BrokerOrderStatus.PARTIALLY_FILLED: OrderState.PARTIALLY_FILLED,
    BrokerOrderStatus.FILLED: OrderState.FILLED,
    BrokerOrderStatus.CANCEL_PENDING: OrderState.CANCEL_PENDING,
    BrokerOrderStatus.CANCELLED: OrderState.CANCELLED,
    BrokerOrderStatus.REJECTED: OrderState.REJECTED,
    BrokerOrderStatus.EXPIRED: OrderState.EXPIRED,
}


@dataclass(frozen=True)
class Step:
    """What one broker message changes. ``note`` says why it changed nothing, or what was odd about it."""

    state: OrderState
    filled: Decimal
    changed: bool
    note: str = ""


def follow(state: OrderState, filled: Decimal, quantity: Decimal, report: BrokerOrder) -> Step:
    """Apply what the broker says about an order to what is known."""
    known = max(filled, report.filled)
    more = known > filled
    if report.status is BrokerOrderStatus.UNKNOWN:
        note = f"The broker used a status this version does not know: {report.raw_status[:40]}."
        return Step(state, known, more, note)
    target = _FROM_BROKER[report.status]
    if target in (OrderState.ACCEPTED, OrderState.WORKING) and known > 0:
        target = OrderState.PARTIALLY_FILLED
    if state in FINAL:
        # Cancelled and expired orders can still have had fills that are reported afterwards.
        if more:
            return Step(state, known, True, "A fill was reported after the order had ended.")
        late = "" if target is state else f"A late message said {report.raw_status[:40]}, which was ignored."
        return Step(state, filled, False, late)
    if target is OrderState.FILLED and known < quantity:
        # "Complete" with less than the ordered quantity: trust the numbers, and look again.
        return Step(
            OrderState.PARTIALLY_FILLED, known, more or state is not OrderState.PARTIALLY_FILLED,
            "The broker says complete, but its filled quantity is lower than the order.",
        )  # fmt: skip
    if report.filled < filled:
        return Step(state, filled, False, "An older message with a smaller filled quantity was ignored.")
    if target is state:
        return Step(state, known, more)
    if not can_step(state, target):
        return Step(state, known, more, f"A message said {report.raw_status[:40]}, which cannot follow {state.value}.")
    return Step(target, known, True)
