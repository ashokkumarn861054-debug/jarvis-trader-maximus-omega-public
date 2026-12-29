"""Comparing the application's records with a broker's, and finding out what became of each order.

The broker's record is the truth about what an account holds. The application only knows what it was told, so it asks
again: after every order, every few seconds while an order is open, and every few minutes otherwise. A difference that
it cannot explain blocks new orders until the owner has looked at it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.contracts.broker import BrokerOrder, Capability
from core.exceptions import ApexError, BrokerError, BrokerSignInError
from core.money import plain
from core.observability import METRICS, get_logger
from infrastructure.database.models import BrokerAccountRecord, OrderEventRecord, OrderIntentRecord
from infrastructure.database.session import DatabaseManager
from services.brokers.accounts import BrokerAccounts
from services.brokers.adapter import BrokerAdapter
from services.execution.gateway.book import OrderBook, describe, signed
from services.execution.gateway.facts import FactDesk, Picture
from services.execution.gateway.locks import AccountLocks
from services.execution.gateway.standing import Standing
from services.execution.gateway.states import FINAL, OPEN, UNRESOLVED, OrderState
from services.markets.instruments import find_instrument
from services.monitoring.notifications import notify

log = get_logger(__name__)

#: A request that is this old without an answer in the database was cut off, for example by a restart.
SENDING_LIMIT = timedelta(seconds=60)
#: "Not found" only counts after this many answers over at least this long.
LOOKUPS_NEEDED, LOOKUP_SPAN = 3, timedelta(seconds=60)
_LOOKUP_PAUSE = timedelta(seconds=15)
_QUIET_SYNC = timedelta(minutes=5)
#: Our own order names, as the brokers keep them.
REFERENCE_PREFIX = "AQ"


@dataclass
class SyncReport:
    account_id: str
    ok: bool = True
    detail: str = ""
    orders_changed: int = 0
    differences: list[str] = field(default_factory=list)


class AccountSync:
    def __init__(
        self,
        db: DatabaseManager,
        accounts: BrokerAccounts,
        book: OrderBook,
        desk: FactDesk,
        standing: Standing,
        locks: AccountLocks,
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._accounts = accounts
        self._book = book
        self._desk = desk
        self._standing = standing
        self._locks = locks
        self._clock = clock

    # One order ------------------------------------------------------------------------------------------

    def look(self, adapter: BrokerAdapter, order_id: str, *, keep_cancel: bool = False) -> OrderState:
        """Ask the broker about one order and note the answer. A broker that does not answer changes nothing."""
        with self._db.read_session() as db:
            order = db.get(OrderIntentRecord, order_id)
            if order is None:
                raise RuntimeError("The order disappeared.")
            state, number = OrderState(order.state), order.broker_order_id
        if number is None or not adapter.can(Capability.ORDER_STATUS):
            return state
        try:
            report = adapter.order(number)
        except BrokerSignInError:
            raise
        except BrokerError as exc:
            log.info("broker_order_state_unavailable", extra={"order": order_id, "reason": exc.message})
            return state
        return self._hear(adapter, order_id, report, keep_cancel=keep_cancel)

    def _hear(
        self, adapter: BrokerAdapter, order_id: str, report: BrokerOrder, *, keep_cancel: bool = False
    ) -> OrderState:
        with self._db.session() as db:
            order = db.execute(
                select(OrderIntentRecord).where(OrderIntentRecord.id == order_id).with_for_update()
            ).scalar_one()
            before = order.filled_quantity
            self._book.heard(db, order, report, keep_cancel=keep_cancel)
            state, filled, number = OrderState(order.state), order.filled_quantity, order.broker_order_id
        if filled > before and number is not None and adapter.can(Capability.FILLS):
            try:
                fills = adapter.fills(number)
            except BrokerError as exc:
                log.info("broker_fills_unavailable", extra={"order": order_id, "reason": exc.message})
            else:
                with self._db.session() as db:
                    self._book.add_fills(db, db.get_one(OrderIntentRecord, order_id), fills)
        return state

    def find_lost(self, adapter: BrokerAdapter, order_id: str) -> OrderState:
        """Look for an order that got no clear answer, by our own name for it.

        The order is only written off after the broker has answered several times, over a while, that it does not have
        it. A broker that cannot be asked leaves the order as it is.
        """
        with self._db.read_session() as db:
            order = db.get_one(OrderIntentRecord, order_id)
            state, reference = OrderState(order.state), order.client_ref
        if state not in UNRESOLVED or not adapter.can(Capability.FIND_BY_REFERENCE):
            return state
        try:
            report = adapter.find(reference)
        except BrokerSignInError:
            raise
        except BrokerError as exc:
            log.warning("lost_order_lookup_failed", extra={"order": order_id, "reason": exc.message})
            return state
        if report is not None:
            return self._hear(adapter, order_id, report)
        now = self._clock()
        with self._db.session() as db:
            order = db.execute(
                select(OrderIntentRecord).where(OrderIntentRecord.id == order_id).with_for_update()
            ).scalar_one()
            order.checks_made += 1
            order.next_check_at = now + _LOOKUP_PAUSE
            sent = order.sent_at or order.confirmed_at or order.created_at
            if order.checks_made >= LOOKUPS_NEEDED and now - sent >= LOOKUP_SPAN:
                if order.state == OrderState.SENDING.value:
                    self._book.move(db, order, OrderState.UNCERTAIN, "No answer was stored.", "reconciler")
                self._book.move(
                    db, order, OrderState.NOT_SENT,
                    f"The broker answered {order.checks_made} times that it does not have this order.", "reconciler",
                )  # fmt: skip
            else:
                self._book.event(db, order, "looked_up", "reconciler", {"found": False, "times": order.checks_made})
            return OrderState(order.state)

    def give_up_waiting(self, account_id: str, *, at_start: bool = False) -> int:
        """An order that is still "sending" long after the request must have ended has an unknown fate."""
        now, count = self._clock(), 0
        with self._db.session() as db:
            for order in self._book.in_states(db, account_id, {OrderState.SENDING}):
                since = order.confirmed_at or order.created_at
                if at_start or now - since >= SENDING_LIMIT:
                    reason = "The program stopped before the broker's answer was stored. The order is being looked up."
                    self._book.move(db, order, OrderState.UNCERTAIN, reason, "reconciler")
                    count += 1
        return count

    # One account ----------------------------------------------------------------------------------------

    def is_due(self, account: BrokerAccountRecord) -> bool:
        """Accounts with an open or unclear order are looked at every time, the others every few minutes."""
        if account.last_synced_at is None or self._clock() - account.last_synced_at >= _QUIET_SYNC:
            return True
        with self._db.read_session() as db:
            return bool(self._standing.waiting(db, account.id))

    def sync(self, account: BrokerAccountRecord) -> SyncReport:
        """Bring one account up to date. Never raises for a broker that cannot be reached."""
        report = SyncReport(account.id)
        try:
            with self._locks.hold(account.id), self._accounts.using(account) as adapter:
                self.give_up_waiting(account.id)
                report.orders_changed = self._update_orders(account, adapter)
                picture = self._desk.picture(adapter)
                differences = self._compare(account, adapter, picture)
                if differences:
                    # A fill between two questions looks like a difference. Ask both once more before saying so.
                    report.orders_changed += self._update_orders(account, adapter)
                    picture = self._desk.picture(adapter)
                    differences = self._compare(account, adapter, picture)
                self._store(account, picture, differences)
                report.differences = differences
        except ApexError as exc:
            report.ok, report.detail = False, exc.message
            METRICS.increment("broker_sync_total", outcome="failed")
        else:
            METRICS.increment("broker_sync_total", outcome="differences" if report.differences else "ok")
        return report

    def _update_orders(self, account: BrokerAccountRecord, adapter: BrokerAdapter) -> int:
        with self._db.read_session() as db:
            lost = [o.id for o in self._book.unresolved(db, account.id) if self._may_look(o)]
            open_orders = [(o.id, o.broker_order_id, o.state) for o in self._book.open_orders(db, account.id)]
        changed = 0
        for order_id in lost:
            changed += self.find_lost(adapter, order_id) not in UNRESOLVED
        if not open_orders:
            return changed
        if not adapter.can(Capability.ORDER_STATUS):
            return changed + self._end_silent_orders(account, adapter)
        listed: dict[str, BrokerOrder] = {}
        if adapter.can(Capability.ORDER_BOOK) and len(open_orders) > 1:
            listed = {o.broker_order_id: o for o in adapter.orders()}
        for order_id, number, state in open_orders:
            present = listed.get(number or "")
            after = self._hear(adapter, order_id, present) if present is not None else self.look(adapter, order_id)
            changed += after.value != state
        return changed

    def _may_look(self, order: OrderIntentRecord) -> bool:
        if order.state == OrderState.SENDING.value:
            return False
        return order.next_check_at is None or order.next_check_at <= self._clock()

    def _end_silent_orders(self, account: BrokerAccountRecord, adapter: BrokerAdapter) -> int:
        """A sandbox that cannot report on orders still ends day orders. Say so instead of waiting for ever."""
        now, count = self._clock(), 0
        with self._db.session() as db:
            for order in self._book.open_orders(db, account.id):
                known = find_instrument(order.instrument)
                session = known.calendar.current_session(order.confirmed_at or order.created_at) if known else None
                if order.time_in_force != "DAY" or session is None or now < session.close:
                    continue
                reason = f"The trading day ended. {adapter.title}'s sandbox cannot say whether the order was filled."
                self._book.move(db, order, OrderState.EXPIRED, reason, "reconciler")
                count += 1
        return count

    # Differences ----------------------------------------------------------------------------------------

    @staticmethod
    def own_fills(db: Session, account_id: str) -> dict[str, Decimal]:
        """What our own orders have added to and taken from the account, for each instrument."""
        found: dict[str, Decimal] = {}
        rows = db.execute(
            select(OrderIntentRecord.instrument, OrderIntentRecord.side, OrderIntentRecord.filled_quantity).where(
                OrderIntentRecord.account_id == account_id, OrderIntentRecord.broker_order_id.is_not(None)
            )
        ).all()
        for symbol, side, filled in rows:
            if filled:
                found[symbol] = found.get(symbol, Decimal(0)) + signed(side, filled)
        return found

    def _expected(self, db: Session, account: BrokerAccountRecord) -> dict[str, Decimal]:
        base = account.baseline_json
        held = {k: Decimal(v) for k, v in dict(base.get("held", {})).items()}
        then = {k: Decimal(v) for k, v in dict(base.get("own", {})).items()}
        for symbol, total in self.own_fills(db, account.id).items():
            held[symbol] = held.get(symbol, Decimal(0)) + total - then.get(symbol, Decimal(0))
        return held

    def _compare(self, account: BrokerAccountRecord, adapter: BrokerAdapter, picture: Picture) -> list[str]:
        found: list[str] = []
        with self._db.read_session() as db:
            row = db.get_one(BrokerAccountRecord, account.id)
            if picture.lists_holdings and row.baseline_json:
                expected, actual = self._expected(db, row), picture.quantities
                for symbol in sorted(expected.keys() | actual.keys()):
                    ours, theirs = expected.get(symbol, Decimal(0)), actual.get(symbol, Decimal(0))
                    if ours != theirs:
                        found.append(
                            f"{symbol}: the broker shows {plain(float(theirs))}, and this application expects "
                            f"{plain(float(ours))}."
                        )
            unclear = select(OrderIntentRecord).where(
                OrderIntentRecord.account_id == account.id, OrderIntentRecord.state.in_([s.value for s in OPEN])
            )
            for order in db.execute(unclear).scalars():
                if order.preview_json.get("change_unclear"):
                    found.append(f"{describe(order)}: it is not known whether the last change to this order arrived.")
        return found + self._strange_orders(account, adapter)

    def _strange_orders(self, account: BrokerAccountRecord, adapter: BrokerAdapter) -> list[str]:
        """Orders at the broker that carry our mark but do not fit our records."""
        if not adapter.can(Capability.ORDER_BOOK):
            return []
        marked = {
            o.client_ref: o
            for o in adapter.orders()
            if o.client_ref is not None and o.client_ref.startswith(REFERENCE_PREFIX)
        }
        if not marked:
            return []
        with self._db.read_session() as db:
            rows = db.execute(select(OrderIntentRecord).where(OrderIntentRecord.client_ref.in_(list(marked)))).scalars()
            ours = {row.client_ref: row for row in rows}
        found = []
        for reference, theirs in marked.items():
            order = ours.get(reference)
            if order is None or order.account_id != account.id:
                found.append(
                    f"The broker has an order {theirs.broker_order_id} with this application's mark on it that is not "
                    "in its records."
                )
            elif order.state == OrderState.NOT_SENT.value:
                found.append(
                    f"{describe(order)}: this order was written off as not sent, but the broker has it as "
                    f"{theirs.broker_order_id}."
                )
            elif wrong := _mismatch(order, theirs):
                found.append(f"{describe(order)}: the broker shows {wrong}.")
        return found

    def _store(self, account: BrokerAccountRecord, picture: Picture, differences: list[str]) -> None:
        now = self._clock()
        with self._db.session() as db:
            row = db.execute(
                select(BrokerAccountRecord).where(BrokerAccountRecord.id == account.id).with_for_update()
            ).scalar_one()
            if row.credentials_id != account.credentials_id:
                return
            if not row.baseline_json:
                # The first look at an account: what the broker shows is where the records begin.
                self._set_baseline(db, row, picture)
            row.balances_json = _balances(picture)
            row.holdings_json = _holdings(picture)
            was, row.reconciled = row.reconciled, not differences
            news = [text for text in differences if text not in row.differences_json]
            row.differences_json, row.last_synced_at = differences, now
            self._standing.record(db, row, picture)
            if news:
                self._db.append_audit_event(
                    db, "BROKER_DIFFERENCE", row.user_id, {"account_id": row.id, "differences": differences[:20]}
                )
                notify(
                    db, row.user_id, "alert", "broker", f"{row.label}: the records do not agree",
                    " ".join(differences[:5]) + " New orders wait until you have looked at this on the Brokers page.",
                )  # fmt: skip
            elif not was and not differences and account.last_synced_at is not None:
                self._db.append_audit_event(db, "BROKER_RECORDS_AGREE", row.user_id, {"account_id": row.id})

    def _set_baseline(self, db: Session, row: BrokerAccountRecord, picture: Picture) -> None:
        row.baseline_json = {
            "at": self._clock().isoformat(),
            "held": {k: format(v, "f") for k, v in picture.quantities.items()},
            "own": {k: format(v, "f") for k, v in self.own_fills(db, row.id).items()},
        }

    def accept_broker_record(self, user_id: str, account_id: str, *, restart_limits: bool) -> SyncReport:
        """The owner has looked at the differences and takes the broker's record as the new starting point."""
        account = self._accounts.get(user_id, account_id)
        with self._locks.hold(account.id), self._accounts.using(account) as adapter:
            self._update_orders(account, adapter)
            picture = self._desk.picture(adapter)
            for _ in range(3):
                # A fill between the two questions would be counted twice, so ask until nothing moves.
                if not self._update_orders(account, adapter):
                    break
                picture = self._desk.picture(adapter)
            with self._db.session() as db:
                row = BrokerAccounts.row(db, user_id, account_id, lock=True)
                before = list(row.differences_json)
                self._set_baseline(db, row, picture)
                for order in self._book.open_orders(db, account_id):
                    if order.preview_json.get("change_unclear"):
                        order.preview_json = {**order.preview_json, "change_unclear": False}
                worth = self._standing.worth(picture)
                if restart_limits and worth is not None:
                    self._standing.record(db, row, picture)
                    self._standing.restart_limits(db, row, worth)
                self._db.append_audit_event(
                    db, "BROKER_RECORD_ACCEPTED", user_id,
                    {"account_id": account_id, "differences": before[:20], "limits_restarted": restart_limits},
                )  # fmt: skip
        return self.sync(self._accounts.get(user_id, account_id))

    def events_of(self, db: Session, order_id: str) -> list[OrderEventRecord]:
        query = select(OrderEventRecord).where(OrderEventRecord.order_id == order_id).order_by(OrderEventRecord.id)
        return list(db.execute(query).scalars())


def _mismatch(order: OrderIntentRecord, theirs: BrokerOrder) -> str:
    """How the broker's copy of an order differs from ours."""
    if theirs.symbol and theirs.symbol != order.instrument:
        return f"another instrument, {theirs.symbol}"
    if theirs.side is not None and theirs.side.value != order.side:
        return f"the other side, {theirs.side.value}"
    if OrderState(order.state) not in FINAL and theirs.quantity > 0 and theirs.quantity != order.quantity:
        return f"a quantity of {plain(float(theirs.quantity))}"
    return ""


def _balances(picture: Picture) -> dict[str, Any]:
    balances, worth = picture.balances, picture.worth
    if balances is None:
        return {}
    return {
        "currency": balances.currency,
        "cash": format(balances.cash, "f"),
        "available": format(balances.available, "f"),
        "margin_used": format(balances.margin_used, "f"),
        "worth": format(worth, "f") if worth is not None else None,
        "at": picture.at.isoformat(),
    }


def _holdings(picture: Picture) -> list[dict[str, Any]]:
    def number(value: Decimal | None) -> str | None:
        return None if value is None else format(value, "f")

    rows: list[Mapping[str, Any]] = [
        {
            "symbol": h.symbol,
            "quantity": number(h.quantity),
            "average_price": number(h.average_price),
            "last_price": number(h.last_price),
            "unrealized": number(h.unrealized),
            "kind": h.kind,
            "recognised": h.recognised,
        }
        for h in picture.holdings
    ]
    return [dict(row) for row in rows]
