"""The order book: the only place that changes a stored broker order.

Each change adds an event that is never edited, and the important ones also go into the signed audit log, in the same
transaction as the change itself.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.contracts.broker import BrokerFill, BrokerOrder
from core.contracts.schemas import OrderSide
from core.exceptions import NotFoundError
from core.money import plain
from core.observability import METRICS, TRACE
from infrastructure.database.models import BrokerFillRecord, OrderEventRecord, OrderIntentRecord
from infrastructure.database.session import DatabaseManager
from services.execution.gateway.states import FINAL, OPEN, UNRESOLVED, OrderState, Step, follow, require_step
from services.monitoring.notifications import Severity, notify

#: Steps that the owner should hear about even when the page is closed.
_WORTH_TELLING: dict[OrderState, tuple[Severity, str]] = {
    OrderState.UNCERTAIN: ("alert", "An order got no clear answer"),
    OrderState.REJECTED: ("warning", "The broker refused an order"),
    OrderState.FILLED: ("info", "An order was filled"),
    OrderState.EXPIRED: ("info", "An order ended without filling completely"),
}


class OrderBook:
    def __init__(self, db: DatabaseManager, clock: Callable[[], datetime]) -> None:
        self._db = db
        self._clock = clock

    # Reading --------------------------------------------------------------------------------------------

    @staticmethod
    def own(db: Session, user_id: str, order_id: str, *, lock: bool = False) -> OrderIntentRecord:
        """One of the person's own orders. Someone else's looks exactly like one that does not exist."""
        query = select(OrderIntentRecord).where(OrderIntentRecord.id == order_id, OrderIntentRecord.user_id == user_id)
        found = db.execute(query.with_for_update() if lock else query).scalar_one_or_none()
        if found is None:
            raise NotFoundError("There is no such order.")
        return found

    @staticmethod
    def in_states(db: Session, account_id: str, states: Iterable[OrderState]) -> list[OrderIntentRecord]:
        names = [state.value for state in states]
        return list(
            db.execute(
                select(OrderIntentRecord)
                .where(OrderIntentRecord.account_id == account_id, OrderIntentRecord.state.in_(names))
                .order_by(OrderIntentRecord.created_at, OrderIntentRecord.id)
            ).scalars()
        )

    def open_orders(self, db: Session, account_id: str) -> list[OrderIntentRecord]:
        return self.in_states(db, account_id, OPEN)

    def unresolved(self, db: Session, account_id: str) -> list[OrderIntentRecord]:
        return self.in_states(db, account_id, UNRESOLVED)

    # Writing --------------------------------------------------------------------------------------------

    def event(
        self,
        db: Session,
        order: OrderIntentRecord,
        kind: str,
        source: str,
        detail: dict[str, Any] | None = None,
        *,
        before: OrderState | None = None,
        after: OrderState | None = None,
    ) -> None:
        db.add(
            OrderEventRecord(
                order_id=order.id,
                user_id=order.user_id,
                kind=kind,
                source=source,
                from_state=before.value if before else None,
                to_state=after.value if after else None,
                detail_json=detail or {},
                created_at=self._clock(),
            )
        )
        db.flush()

    def note(self, db: Session, order: OrderIntentRecord, text: str, source: str) -> None:
        """Remember something odd once, however often it is noticed."""
        last = db.execute(
            select(OrderEventRecord.detail_json)
            .where(OrderEventRecord.order_id == order.id, OrderEventRecord.kind == "note")
            .order_by(OrderEventRecord.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if last is None or last.get("text") != text:
            self.event(db, order, "note", source, {"text": text})

    def move(
        self,
        db: Session,
        order: OrderIntentRecord,
        state: OrderState,
        reason: str,
        source: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Take one step in the order's life. A step that the table does not know raises."""
        before, now = OrderState(order.state), self._clock()
        require_step(before, state)
        order.state, order.state_reason, order.updated_at = state.value, reason, now
        if state in FINAL:
            order.ended_at = now
        self.event(db, order, "state", source, {"reason": reason, **(detail or {})}, before=before, after=state)
        self._db.append_audit_event(
            db,
            "BROKER_ORDER_STATE",
            order.user_id,
            {
                "order_id": order.id, "account_id": order.account_id, "mode": order.mode, "from": before.value,
                "to": state.value, "source": source, "filled": format(order.filled_quantity, "f"),
                "reason": reason[:300],
            },
        )  # fmt: skip
        METRICS.increment("broker_orders_total", mode=order.mode, state=state.value)
        TRACE.add("order", order.id, state.value, is_problem=state is OrderState.UNCERTAIN, detail=reason)
        if state in _WORTH_TELLING:
            severity, title = _WORTH_TELLING[state]
            notify(db, order.user_id, severity, "order", title, f"{describe(order)}. {reason}".strip())

    def heard(self, db: Session, order: OrderIntentRecord, report: BrokerOrder, *, keep_cancel: bool = False) -> Step:
        """Apply what the broker says about an order.

        ``keep_cancel`` is for the look straight after a cancellation, when a broker may still call the order open.
        """
        before = OrderState(order.state)
        step = follow(before, order.filled_quantity, order.quantity, report)
        if keep_cancel and before is OrderState.CANCEL_PENDING and step.state in (
            OrderState.WORKING, OrderState.PARTIALLY_FILLED
        ):  # fmt: skip
            step = Step(before, step.filled, step.filled > order.filled_quantity, step.note)
        if report.broker_order_id and report.broker_order_id != order.broker_order_id:
            detail = {"number": report.broker_order_id, "earlier": order.broker_order_id}
            order.broker_order_id = report.broker_order_id
            self.event(db, order, "broker_number", "broker", detail)
        if report.exchange_order_id:
            order.exchange_order_id = report.exchange_order_id[:80]
        more = step.filled > order.filled_quantity
        if more:
            order.filled_quantity = step.filled
            if report.average_price is not None and report.average_price > 0:
                order.average_price = report.average_price
            order.updated_at = self._clock()
        if step.state is not before:
            self.move(db, order, step.state, _reason(order, step, report), "broker", {"said": report.raw_status[:80]})
        elif more:
            price = format(order.average_price, "f") if order.average_price is not None else None
            self.event(db, order, "fill", "broker", {"filled": format(step.filled, "f"), "average_price": price})
        if step.note:
            self.note(db, order, step.note, "broker")
        return step

    def add_fills(self, db: Session, order: OrderIntentRecord, fills: Iterable[BrokerFill]) -> int:
        """Store the broker's trades for an order. One that was already stored is skipped."""
        known = set(
            db.execute(
                select(BrokerFillRecord.trade_id).where(BrokerFillRecord.account_id == order.account_id)
            ).scalars()
        )  # fmt: skip
        added = 0
        for fill in fills:
            if not fill.trade_id or fill.trade_id in known or fill.quantity <= 0 or fill.price <= 0:
                continue
            known.add(fill.trade_id)
            added += 1
            db.add(
                BrokerFillRecord(
                    id=f"fil_{uuid.uuid4().hex[:18]}",
                    order_id=order.id,
                    account_id=order.account_id,
                    user_id=order.user_id,
                    trade_id=fill.trade_id[:80],
                    quantity=fill.quantity,
                    price=fill.price,
                    fee=fill.fee,
                    traded_at=fill.time,
                    created_at=self._clock(),
                )
            )
        db.flush()
        return added


def describe(order: OrderIntentRecord) -> str:
    """ "Buy 10 RELIANCE.NS" """
    verb = "Buy" if order.side == OrderSide.BUY.value else "Sell"
    return f"{verb} {plain(float(order.quantity))} {order.instrument}"


def _reason(order: OrderIntentRecord, step: Step, report: BrokerOrder) -> str:
    said = report.message.strip()
    filled = plain(float(step.filled))
    if step.state is OrderState.FILLED:
        price = f" at an average of {plain(float(order.average_price))}" if order.average_price else ""
        return f"Filled completely{price}."
    if step.state in (OrderState.CANCELLED, OrderState.EXPIRED):
        what = "Cancelled" if step.state is OrderState.CANCELLED else "Ended by the broker"
        return (
            f"{what} after {filled} had been filled. {said}".strip() if step.filled > 0 else f"{what}. {said}".strip()
        )
    if step.state is OrderState.REJECTED:
        return said or "The broker refused it without giving a reason."
    if step.state is OrderState.PARTIALLY_FILLED:
        return f"{filled} of {plain(float(order.quantity))} filled so far."
    return said


def signed(side: str, quantity: Decimal) -> Decimal:
    return quantity if side == OrderSide.BUY.value else -quantity
