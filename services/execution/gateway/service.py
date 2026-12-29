"""The order gateway: from a person's wish to a broker's answer.

An order takes two steps. It is prepared, which gathers the facts, runs every check, and stores the result with the
exact price that would be sent. Then the owner confirms what they were shown, and every check runs again on fresh
facts. The order is stored as "sending" before the request leaves, and a request that got no clear answer is never
repeated. It is looked up instead, and until its fate is known the account takes no new order.
"""

from __future__ import annotations

import hmac
import secrets
import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.contracts.broker import (
    BrokerOrderRequest,
    Capability,
    OrderAck,
    OrderChange,
    OrderOrigin,
    OrderTicket,
)
from core.contracts.schemas import OrderType
from core.exceptions import (
    ApexError,
    BrokerCannotError,
    BrokerNotSentError,
    BrokerRejectedError,
    BrokerSignInError,
    ConflictError,
    InvalidRequestError,
    OrderRefusedError,
    PermissionDeniedError,
)
from core.observability import get_logger
from infrastructure.database.models import (
    BrokerAccountRecord,
    BrokerFillRecord,
    OrderIntentRecord,
    RiskLimitVersionRecord,
)
from infrastructure.database.session import DatabaseManager
from services.brokers.accounts import BrokerAccounts
from services.brokers.adapter import BrokerAdapter
from services.brokers.permits import PermitOffice, digest
from services.execution.gateway.book import OrderBook, describe
from services.execution.gateway.facts import FactDesk, OrderFacts
from services.execution.gateway.judge import Judge, Verdict, Wanted, wanted_from
from services.execution.gateway.locks import AccountLocks
from services.execution.gateway.pricing import PricePlan, exact
from services.execution.gateway.states import FINAL, OPEN, UNRESOLVED, OrderState
from services.execution.gateway.switches import KillSwitches, Stop
from services.execution.gateway.sync import REFERENCE_PREFIX, AccountSync
from services.execution.gateway.views import full_view, order_digest, order_view
from services.markets.instruments import get_instrument
from services.risk.authority import IndependentRiskAuthority, order_fingerprint
from services.risk.policy import RiskPolicy

log = get_logger(__name__)

#: Prices move, so a prepared order can only be confirmed for a short while.
CONFIRM_WITHIN = timedelta(minutes=5)
_WORKING = frozenset({OrderState.ACCEPTED, OrderState.WORKING, OrderState.PARTIALLY_FILLED})


class OrderGateway:
    def __init__(
        self,
        db: DatabaseManager,
        clock: Callable[[], datetime],
        accounts: BrokerAccounts,
        office: PermitOffice,
        authority: IndependentRiskAuthority,
        switches: KillSwitches,
        book: OrderBook,
        desk: FactDesk,
        judge: Judge,
        sync: AccountSync,
        locks: AccountLocks,
        limits: Callable[[str], RiskPolicy],
    ) -> None:
        self._db = db
        self._clock = clock
        self._accounts = accounts
        self._office = office
        self._authority = authority
        self._switches = switches
        self._book = book
        self._desk = desk
        self._judge = judge
        self._sync = sync
        self._locks = locks
        self._limits = limits

    # Reading --------------------------------------------------------------------------------------------

    def listed(
        self, user_id: str, *, account_id: str | None = None, only_open: bool = False, limit: int = 100
    ) -> list[dict[str, Any]]:
        query = select(OrderIntentRecord).where(OrderIntentRecord.user_id == user_id)
        if account_id is not None:
            query = query.where(OrderIntentRecord.account_id == account_id)
        if only_open:
            query = query.where(OrderIntentRecord.state.in_([s.value for s in OPEN | UNRESOLVED]))
        newest = (OrderIntentRecord.created_at.desc(), OrderIntentRecord.id)
        with self._db.read_session() as db:
            rows = list(db.execute(query.order_by(*newest).limit(min(500, max(1, limit)))).scalars())
            names = {row.account_id for row in rows}
            found = db.execute(select(BrokerAccountRecord).where(BrokerAccountRecord.id.in_(names))).scalars()
            accounts = {account.id: account for account in found}
        return [order_view(row, accounts.get(row.account_id)) for row in rows]

    def detail(self, user_id: str, order_id: str) -> dict[str, Any]:
        with self._db.read_session() as db:
            order = self._book.own(db, user_id, order_id)
            fills = db.execute(
                select(BrokerFillRecord)
                .where(BrokerFillRecord.order_id == order_id)
                .order_by(BrokerFillRecord.created_at, BrokerFillRecord.id)
            ).scalars()
            account = db.get(BrokerAccountRecord, order.account_id)
            view = full_view(order, account, self._sync.events_of(db, order_id), list(fills))
            if order.state == OrderState.DRAFT.value and order.confirm_by is not None:
                # Counted here, because the clock of the person's own device may be minutes off.
                view["seconds_left"] = max(0, int((order.confirm_by - self._clock()).total_seconds()))
            return view

    # Preparing ------------------------------------------------------------------------------------------

    def _earlier(self, db: Session, user_id: str, key: str, fingerprint: str) -> OrderIntentRecord | None:
        """The order that this key already stands for. The same key for a different order is refused."""
        found = db.execute(
            select(OrderIntentRecord).where(
                OrderIntentRecord.user_id == user_id, OrderIntentRecord.idempotency_key == key
            )
        ).scalar_one_or_none()
        if found is not None and not hmac.compare_digest(found.request_hash, fingerprint):
            raise ConflictError("This idempotency key was already used for a different order.")
        return found

    @staticmethod
    def _wanted(user_id: str, request: BrokerOrderRequest, order_id: str, desk: FactDesk) -> Wanted:
        def number(value: float | None) -> Decimal | None:
            return None if value is None else exact(value)

        if request.expires_at is not None:
            raise InvalidRequestError("Broker orders end with the day, or stay until cancelled. Choose one of these.")
        if request.signal_timestamp is not None and request.signal_timestamp.tzinfo is None:
            raise InvalidRequestError("The signal's time needs a time zone.")
        return Wanted(
            user_id=user_id,
            account_id=request.account_id,
            instrument=desk.resolve(request.instrument),
            side=request.side,
            asked_type=request.order_type,
            quantity=exact(request.quantity_lots),
            limit=number(request.limit_price),
            trigger=number(request.stop_price),
            stop_loss=number(request.stop_loss),
            take_profit=number(request.take_profit),
            product=request.product,
            time_in_force=request.time_in_force,
            key=request.idempotency_key,
            strategy_tag=request.strategy_tag,
            signal_timestamp=request.signal_timestamp,
            analysis_id=request.analysis_id,
            order_id=order_id,
        )

    def prepare(
        self, user_id: str, request: BrokerOrderRequest, origin: OrderOrigin = OrderOrigin.PERSON
    ) -> dict[str, Any]:
        """Check an order and store it for confirmation. Nothing is sent, whatever the origin."""
        account = self._accounts.get(user_id, request.account_id)
        wanted = self._wanted(user_id, request, f"ord_{uuid.uuid4().hex[:18]}", self._desk)
        request = request.model_copy(update={"instrument": wanted.instrument.symbol})
        fingerprint = order_fingerprint(user_id, request)
        with self._db.read_session() as db:
            earlier = self._earlier(db, user_id, request.idempotency_key, fingerprint)
        if earlier is None:
            earlier = self._prepare_new(account, wanted, request, origin, fingerprint)
        if earlier.state == OrderState.REFUSED.value:
            raise _refusal(earlier)
        return self.detail(user_id, earlier.id)

    def _prepare_new(
        self, account: BrokerAccountRecord, wanted: Wanted, request: BrokerOrderRequest, origin: OrderOrigin,
        fingerprint: str,
    ) -> OrderIntentRecord:  # fmt: skip
        limits = self._limits(wanted.user_id)
        with self._accounts.using(account) as adapter:
            facts = self._desk.gather(adapter, account, wanted.instrument)
            try:
                with self._db.session() as db:
                    row = BrokerAccounts.row(db, wanted.user_id, account.id, lock=True)
                    earlier = self._earlier(db, wanted.user_id, wanted.key, fingerprint)
                    if earlier is not None:
                        return earlier
                    self._same_sign_in(row, account)
                    verdict = self._judge.judge(db, row, wanted, facts, adapter, limits)
                    order = self._record(db, row, wanted, request, origin, fingerprint, verdict)
            except IntegrityError:
                raise ConflictError("This idempotency key was already used for a different order.") from None
            if order.state == OrderState.DRAFT.value and verdict.plan is not None:
                self._add_estimate(adapter, order.id, wanted, verdict.plan, facts)
        return order

    @staticmethod
    def _same_sign_in(now: BrokerAccountRecord, then: BrokerAccountRecord) -> None:
        if now.credentials_id != then.credentials_id:
            raise ConflictError("The account was signed in to again while this order was being checked. Try again.")

    def _record(
        self, db: Session, account: BrokerAccountRecord, wanted: Wanted, request: BrokerOrderRequest,
        origin: OrderOrigin, fingerprint: str, verdict: Verdict,
    ) -> OrderIntentRecord:  # fmt: skip
        now, plan = self._clock(), verdict.plan
        version = db.execute(
            select(func.max(RiskLimitVersionRecord.version)).where(RiskLimitVersionRecord.user_id == wanted.user_id)
        ).scalar()
        order = OrderIntentRecord(
            id=wanted.order_id,
            user_id=wanted.user_id,
            account_id=account.id,
            broker=account.broker,
            mode=verdict.mode.value,
            idempotency_key=wanted.key,
            request_hash=fingerprint,
            client_ref=f"{REFERENCE_PREFIX}{secrets.token_hex(8)}",
            origin=origin.value,
            strategy_tag=wanted.strategy_tag,
            instrument=wanted.instrument.symbol,
            side=wanted.side.value,
            order_type=(plan.order_type if plan is not None else wanted.asked_type).value,
            product=wanted.product,
            time_in_force=wanted.time_in_force,
            quantity=wanted.quantity,
            limit_price=plan.limit if plan is not None else wanted.limit,
            trigger_price=wanted.trigger,
            stop_loss=wanted.stop_loss,
            take_profit=wanted.take_profit,
            state=OrderState.DRAFT.value,
            request_json=request.model_dump(mode="json"),
            limits_version=int(version or 0),
            confirm_by=now + CONFIRM_WITHIN,
            filled_quantity=Decimal(0),
            created_at=now,
            updated_at=now,
        )
        self._write_verdict(order, verdict)
        db.add(order)
        db.flush()
        self._book.event(db, order, "prepared", origin.value, {"mode": order.mode}, after=OrderState.DRAFT)
        self._db.append_audit_event(
            db, "BROKER_ORDER_PREPARED", wanted.user_id,
            {"order_id": order.id, "account_id": account.id, "origin": origin.value, "passed": verdict.passed},
        )  # fmt: skip
        if not verdict.passed:
            self._refuse(db, order, verdict)
        return order

    @staticmethod
    def _write_verdict(order: OrderIntentRecord, verdict: Verdict) -> None:
        order.mode = verdict.mode.value
        order.reduces = verdict.reduces
        order.checks_json = [check.as_dict() for check in verdict.report.checks]
        order.preview_json = {**order.preview_json, **verdict.preview} if order.preview_json else verdict.preview
        order.order_value, order.account_value = verdict.value, verdict.account_value

    def _refuse(self, db: Session, order: OrderIntentRecord, verdict: Verdict) -> None:
        failed = verdict.report.failed
        self._book.move(
            db, order, OrderState.REFUSED, " ".join(check.detail for check in failed), "gateway",
            {"codes": [check.code for check in failed]},
        )  # fmt: skip

    def _add_estimate(
        self, adapter: BrokerAdapter, order_id: str, wanted: Wanted, plan: PricePlan, facts: OrderFacts
    ) -> None:
        """Add the broker's own figures for charges and margin. Without them the published rates are shown."""
        ticket = wanted.ticket(plan, facts.broker_symbol, "", attach=False)
        found = self._desk.estimate(adapter, ticket)
        if found is None:
            return
        with self._db.session() as db:
            order = db.get_one(OrderIntentRecord, order_id)
            charges = order.preview_json.get("charges")
            if found.charges is not None:
                source = f"{adapter.title}'s own estimate"
                charges = {"total": float(found.charges), "currency": found.currency, "source": source}
            margin = format(found.margin, "f") if found.margin is not None else None
            order.preview_json = {**order.preview_json, "charges": charges, "margin": margin}

    # Confirming -----------------------------------------------------------------------------------------

    def confirm(self, user_id: str, order_id: str, shown: str) -> dict[str, Any]:
        """Send a prepared order. ``shown`` proves which order the owner was looking at."""
        with self._db.read_session() as db:
            account_id = self._book.own(db, user_id, order_id).account_id
        with self._locks.hold(account_id):
            account = self._accounts.get(user_id, account_id)
            with self._db.read_session() as db:
                order = self._book.own(db, user_id, order_id)
            state = OrderState(order.state)
            if state in (OrderState.REFUSED, OrderState.WITHDRAWN):
                raise ConflictError(f"This order was {state.value}. {order.state_reason}")
            if state is not OrderState.DRAFT:
                # The same click twice. The order has gone out once, and this is what became of it.
                return self.detail(user_id, order_id)
            if order.confirm_by is None or self._clock() > order.confirm_by:
                self._withdraw(user_id, order_id, "It was not confirmed in time.")
                raise ConflictError("This order was not confirmed in time, and prices move. Check it again.")
            if not hmac.compare_digest(shown, order_digest(order)):
                raise ConflictError("This is not the order that was shown. Check it again.")
            with self._accounts.using(account) as adapter:
                ticket = self._approve(account, order, adapter)
                self._send(account, order_id, ticket, adapter)
        return self.detail(user_id, order_id)

    def _approve(self, account: BrokerAccountRecord, order: OrderIntentRecord, adapter: BrokerAdapter) -> OrderTicket:
        """Run every check again on fresh facts, and store the order as "sending" in the same transaction."""
        wanted = wanted_from(order, self._desk.resolve(order.instrument))
        if order.limit_price is None:
            raise ConflictError("This order has no price limit, so it cannot be sent.")
        plan = PricePlan(OrderType(order.order_type), order.limit_price, order.trigger_price)
        limits = self._limits(order.user_id)
        facts = self._desk.gather(adapter, account, wanted.instrument)
        refused: OrderRefusedError | None = None
        with self._db.session() as db:
            row = BrokerAccounts.row(db, order.user_id, account.id, lock=True)
            fresh = self._book.own(db, order.user_id, order.id, lock=True)
            if fresh.state != OrderState.DRAFT.value:
                raise ConflictError("This order was confirmed at the same moment somewhere else.")
            self._same_sign_in(row, account)
            verdict = self._judge.judge(db, row, wanted, facts, adapter, limits, shown=plan)
            self._write_verdict(fresh, verdict)
            if not verdict.passed:
                self._refuse(db, fresh, verdict)
                refused = _refusal(fresh)
            else:
                if verdict.decision is not None:
                    terms = wanted.terms(plan)
                    self._authority.verify_approval(verdict.decision, order.user_id, terms, self._clock())
                elif not verdict.reduces:
                    raise PermissionDeniedError("The order has no risk approval.")
                fresh.confirmed_at = fresh.sent_at = self._clock()
                fresh.authorization_id = verdict.authorization_id
                self._book.move(db, fresh, OrderState.SENDING, "Confirmed by you. The request is on its way.", "person")
        if refused is not None:
            raise refused
        attach = adapter.can(Capability.ATTACHED_STOPS) and not verdict.reduces
        return wanted.ticket(plan, facts.broker_symbol, order.client_ref, attach=attach)

    def _send(self, account: BrokerAccountRecord, order_id: str, ticket: OrderTicket, adapter: BrokerAdapter) -> None:
        """One request, and never a second one. Whatever happens is stored."""
        try:
            permit = self._office.issue("place", account.id, order_id, ticket)
            ack = adapter.place(ticket, permit)
        except (BrokerNotSentError, BrokerCannotError, PermissionDeniedError) as exc:
            self._answer(order_id, OrderState.NOT_SENT, exc.message)
        except BrokerSignInError as exc:
            self._answer(order_id, OrderState.NOT_SENT, exc.message)
            raise
        except BrokerRejectedError as exc:
            self._answer(order_id, OrderState.REJECTED, exc.message, {"broker_code": exc.broker_code[:40]})
        except Exception as exc:
            # Anything else may have happened after the request left, so it says nothing about the order.
            detail = exc.message if isinstance(exc, ApexError) else "The broker's answer could not be read."
            if not isinstance(exc, ApexError):
                log.exception("order_send_failed_unexpectedly", extra={"order": order_id})
            reason = f"{detail} The order is being looked up at the broker, and it will not be sent again."
            self._answer(order_id, OrderState.UNCERTAIN, reason)
        else:
            self._acknowledged(order_id, ack, adapter)
            self._sync.look(adapter, order_id)

    def _answer(self, order_id: str, state: OrderState, reason: str, detail: dict[str, Any] | None = None) -> None:
        with self._db.session() as db:
            order = db.execute(
                select(OrderIntentRecord).where(OrderIntentRecord.id == order_id).with_for_update()
            ).scalar_one()
            if state is OrderState.UNCERTAIN:
                order.next_check_at = self._clock() + timedelta(seconds=5)
            self._book.move(db, order, state, reason, "broker" if state is OrderState.REJECTED else "gateway", detail)

    def _acknowledged(self, order_id: str, ack: OrderAck, adapter: BrokerAdapter) -> None:
        reason = "The broker has the order."
        if not adapter.can(Capability.ORDER_STATUS):
            reason += " This sandbox has no way to say what happens to it afterwards."
        with self._db.session() as db:
            order = db.execute(
                select(OrderIntentRecord).where(OrderIntentRecord.id == order_id).with_for_update()
            ).scalar_one()
            order.broker_order_id = ack.broker_order_id
            detail = {"number": ack.broker_order_id, "said": ack.status_text}
            self._book.move(db, order, OrderState.ACCEPTED, reason, "broker", detail)

    # Withdrawing and cancelling -------------------------------------------------------------------------

    def _withdraw(self, user_id: str, order_id: str, reason: str) -> None:
        with self._db.session() as db:
            order = self._book.own(db, user_id, order_id, lock=True)
            if order.state == OrderState.DRAFT.value:
                self._book.move(db, order, OrderState.WITHDRAWN, reason, "person")

    def cancel(self, user_id: str, order_id: str, *, source: str = "person") -> dict[str, Any]:
        """Withdraw an order. This is always possible, also while an emergency stop is on."""
        with self._db.read_session() as db:
            order = self._book.own(db, user_id, order_id)
        if order.state == OrderState.DRAFT.value:
            self._withdraw(user_id, order_id, "You withdrew it.")
            return self.detail(user_id, order_id)
        with self._locks.hold(order.account_id):
            account = self._accounts.get(user_id, order.account_id)
            with self._accounts.using(account) as adapter:
                self._cancel(user_id, order_id, account, adapter, source)
        return self.detail(user_id, order_id)

    def _cancel(
        self, user_id: str, order_id: str, account: BrokerAccountRecord, adapter: BrokerAdapter, source: str
    ) -> None:
        with self._db.read_session() as db:
            order = self._book.own(db, user_id, order_id)
        state = OrderState(order.state)
        if state in UNRESOLVED:
            state = self._sync.find_lost(adapter, order_id)
            if state in UNRESOLVED:
                raise ConflictError(
                    "It is not known yet whether the broker has this order, so there is nothing to cancel. It is being "
                    "looked up every few seconds."
                )
            with self._db.read_session() as db:
                order = self._book.own(db, user_id, order_id)
        if state in FINAL:
            raise ConflictError(f"This order has ended already. {order.state_reason}")
        number = order.broker_order_id
        if number is None:
            raise ConflictError("The broker's number for this order is not known.")
        permit = self._office.issue("cancel", account.id, order_id, number)
        try:
            adapter.cancel(number, permit)
        except (BrokerNotSentError, BrokerCannotError, BrokerSignInError):
            raise
        except BrokerRejectedError as exc:
            # Often the order filled or ended a moment before. Ask, and only complain when it is still open.
            after = self._sync.look(adapter, order_id)
            with self._db.session() as db:
                fresh = self._book.own(db, user_id, order_id)
                self._book.event(db, fresh, "cancel_refused", "broker", {"reason": exc.message})
            if after not in FINAL:
                raise
            return
        except Exception as exc:
            detail = exc.message if isinstance(exc, ApexError) else "The broker's answer could not be read."
            reason = f"{detail} The order is being looked at again."
        else:
            reason = "The broker is cancelling it."
        with self._db.session() as db:
            fresh = self._book.own(db, user_id, order_id, lock=True)
            if OrderState(fresh.state) in _WORKING:
                self._book.move(db, fresh, OrderState.CANCEL_PENDING, reason, source)
            if not adapter.can(Capability.ORDER_STATUS) and fresh.state == OrderState.CANCEL_PENDING.value:
                self._book.move(db, fresh, OrderState.CANCELLED, "The sandbox confirmed the cancellation.", "broker")
        self._sync.look(adapter, order_id, keep_cancel=True)

    # Changing -------------------------------------------------------------------------------------------

    def change(
        self,
        user_id: str,
        order_id: str,
        *,
        limit: float | None = None,
        trigger: float | None = None,
        quantity: float | None = None,
        shown: str | None = None,
    ) -> dict[str, Any]:
        """Change the price or quantity of an open order, in the same two steps as a new one.

        Without ``shown`` the change is checked and described. With it, the change that was described is sent.
        """
        with self._db.read_session() as db:
            account_id = self._book.own(db, user_id, order_id).account_id
        with self._locks.hold(account_id):
            account = self._accounts.get(user_id, account_id)
            with self._accounts.using(account) as adapter:
                self._sync.look(adapter, order_id)
                with self._db.read_session() as db:
                    order = self._book.own(db, user_id, order_id)
                if OrderState(order.state) not in _WORKING or order.broker_order_id is None:
                    raise ConflictError("Only an open order can be changed.")
                if not adapter.can(Capability.MODIFY):
                    raise BrokerCannotError(f"{adapter.title} cannot change an order here. Cancel it instead.")
                wanted, plan = self._changed(order, limit, trigger, quantity)
                verdict, facts = self._judge_change(account, order, wanted, plan, adapter)
                change = OrderChange(
                    broker_order_id=order.broker_order_id, client_ref=order.client_ref, symbol=order.instrument,
                    broker_symbol=facts.broker_symbol, side=wanted.side, order_type=plan.order_type,
                    quantity=wanted.quantity, limit_price=plan.limit, trigger_price=plan.trigger,
                    time_in_force=wanted.time_in_force, product=wanted.product,
                )  # fmt: skip
                mark = digest(f"change:{verdict.mode.value}", account.id, change)
                if not verdict.passed:
                    failed = verdict.report.failed
                    raise OrderRefusedError(
                        " ".join(c.detail for c in failed), codes=[c.code for c in failed],
                        reasons=[c.detail for c in failed], order_id=order_id,
                    )  # fmt: skip
                if shown is None:
                    return {
                        "order": order_view(order, account),
                        "change": {
                            "limit_price": format(plan.limit, "f"),
                            "trigger_price": format(plan.trigger, "f") if plan.trigger is not None else None,
                            "quantity": format(wanted.quantity, "f"),
                            "account_value": format(verdict.account_value or Decimal(0), "f"),
                        },
                        "checks": [c.as_dict() for c in verdict.report.checks],
                        "digest": mark,
                    }
                if not hmac.compare_digest(shown, mark):
                    raise ConflictError("This is not the change that was shown. Check it again.")
                self._send_change(user_id, account, order, wanted, plan, verdict, change, adapter)
        return self.detail(user_id, order_id)

    @staticmethod
    def _changed(
        order: OrderIntentRecord, limit: float | None, trigger: float | None, quantity: float | None
    ) -> tuple[Wanted, PricePlan]:
        wanted = wanted_from(order, get_instrument(order.instrument))
        if limit is None and trigger is None and quantity is None:
            raise InvalidRequestError("Say what should change: the limit, the stop price, or the quantity.")
        if trigger is not None and order.trigger_price is None:
            raise InvalidRequestError("This order has no stop price to change.")
        new_limit = exact(limit) if limit is not None else order.limit_price
        if new_limit is None:
            raise InvalidRequestError("The order needs a limit price.")
        plan = PricePlan(
            OrderType(order.order_type), new_limit, exact(trigger) if trigger is not None else order.trigger_price
        )
        changed = replace(
            wanted,
            # Whatever it was at first, it is judged by its own price now.
            asked_type=OrderType(order.order_type),
            quantity=exact(quantity) if quantity is not None else order.quantity,
            limit=plan.limit,
            trigger=plan.trigger,
        )
        return changed, plan

    def _judge_change(
        self, account: BrokerAccountRecord, order: OrderIntentRecord, wanted: Wanted, plan: PricePlan,
        adapter: BrokerAdapter,
    ) -> tuple[Verdict, OrderFacts]:  # fmt: skip
        limits = self._limits(order.user_id)
        facts = self._desk.gather(adapter, account, wanted.instrument)
        with self._db.read_session() as db:
            row = BrokerAccounts.row(db, order.user_id, account.id)
            verdict = self._judge.judge(db, row, wanted, facts, adapter, limits, shown=plan, changing=True)
        return verdict, facts

    def _send_change(
        self, user_id: str, account: BrokerAccountRecord, order: OrderIntentRecord, wanted: Wanted, plan: PricePlan,
        verdict: Verdict, change: OrderChange, adapter: BrokerAdapter,
    ) -> None:  # fmt: skip
        if verdict.decision is not None:
            self._authority.verify_approval(verdict.decision, user_id, wanted.terms(plan), self._clock())
        asked = {
            "limit": format(plan.limit, "f"), "quantity": format(wanted.quantity, "f"),
            "trigger": format(plan.trigger, "f") if plan.trigger is not None else None,
        }  # fmt: skip
        with self._db.session() as db:
            fresh = self._book.own(db, user_id, order.id, lock=True)
            self._book.event(db, fresh, "change_asked", "person", asked)
            self._db.append_audit_event(
                db, "BROKER_ORDER_CHANGE", user_id, {"order_id": order.id, "account_id": account.id, **asked}
            )
        permit = self._office.issue("modify", account.id, order.id, change)
        unclear = ""
        try:
            ack = adapter.modify(change, permit)
        except (BrokerNotSentError, BrokerCannotError, BrokerSignInError, BrokerRejectedError) as exc:
            with self._db.session() as db:
                fresh = self._book.own(db, user_id, order.id)
                self._book.event(db, fresh, "change_refused", "broker", {"reason": exc.message})
            raise
        except Exception as exc:
            unclear = exc.message if isinstance(exc, ApexError) else "The broker's answer could not be read."
        with self._db.session() as db:
            fresh = self._book.own(db, user_id, order.id, lock=True)
            if unclear:
                # The price at the broker is unknown now. New orders wait until someone has looked at this one.
                fresh.preview_json = {**fresh.preview_json, "change_unclear": True}
                self._book.note(db, fresh, f"{unclear} It is not known whether the change arrived.", "gateway")
                row = BrokerAccounts.row(db, user_id, account.id, lock=True)
                row.reconciled = False
                row.differences_json = [
                    *row.differences_json,
                    f"{describe(fresh)}: it is not known whether the last change to this order arrived.",
                ]
            else:
                fresh.limit_price, fresh.trigger_price = plan.limit, plan.trigger
                fresh.quantity, fresh.order_value = wanted.quantity, verdict.value
                fresh.account_value, fresh.broker_order_id = verdict.account_value, ack.broker_order_id
                fresh.updated_at = self._clock()
                self._book.event(db, fresh, "changed", "broker", {**asked, "number": ack.broker_order_id})
        self._sync.look(adapter, order.id)

    # Orders whose fate a person has to find out ---------------------------------------------------------

    def resolve(self, user_id: str, order_id: str, *, found: bool, broker_order_id: str = "") -> dict[str, Any]:
        """For a sandbox that cannot be asked: the owner has looked at the broker's own page and says what is there."""
        with self._db.read_session() as db:
            order = self._book.own(db, user_id, order_id)
        with self._locks.hold(order.account_id):
            account = self._accounts.get(user_id, order.account_id)
            with self._accounts.using(account) as adapter:
                if adapter.can(Capability.FIND_BY_REFERENCE):
                    raise ConflictError(
                        f"{adapter.title} is asked about this order every few seconds, so there is nothing to decide."
                    )
            number = broker_order_id.strip()[:80]
            if found and not number:
                raise InvalidRequestError("Enter the order number that the broker shows.")
            with self._db.session() as db:
                fresh = self._book.own(db, user_id, order_id, lock=True)
                if OrderState(fresh.state) not in UNRESOLVED:
                    raise ConflictError("This order has a clear answer already.")
                if fresh.state == OrderState.SENDING.value:
                    self._book.move(db, fresh, OrderState.UNCERTAIN, "No answer was stored.", "gateway")
                if found:
                    fresh.broker_order_id = number
                    self._book.move(db, fresh, OrderState.ACCEPTED, "You found it on the broker's page.", "person")
                else:
                    self._book.move(
                        db, fresh, OrderState.NOT_SENT, "You saw that the broker does not have it.", "person"
                    )
        return self.detail(user_id, order_id)

    # Emergency stops ------------------------------------------------------------------------------------

    def stop(self, user_id: str, scope: str, target: str = "", reason: str = "", *, is_admin: bool = False) -> Stop:
        """Turn a stop on. New orders are blocked before anything is cancelled."""
        if scope == "account":
            self._accounts.get(user_id, target)
        return self._switches.set(user_id, scope, target, reason, is_admin=is_admin)

    def enforce_stops(self, account: BrokerAccountRecord) -> dict[str, Any]:
        """Cancel what is still open and would add risk, where a stop is on. Orders that only close stay."""
        report: dict[str, Any] = {"account_id": account.id, "cancelled": [], "failed": []}
        with self._db.read_session() as db:
            drafts = self._book.in_states(db, account.id, {OrderState.DRAFT})
            stopped = [
                order
                for order in [*drafts, *self._book.open_orders(db, account.id)]
                if not order.reduces
                and order.state != OrderState.CANCEL_PENDING.value
                and self._switches.active(db, account.user_id, account_id=account.id, strategy=order.strategy_tag)
            ]
        for order in stopped:
            if order.state == OrderState.DRAFT.value:
                self._withdraw(account.user_id, order.id, "An emergency stop was turned on.")
                continue
            try:
                self.cancel(account.user_id, order.id, source="gateway")
                report["cancelled"].append(order.id)
            except ApexError as exc:
                report["failed"].append({"order": describe(order), "reason": exc.message})
        return report

    def accounts_stopped_by(self, stop: Stop, user_id: str) -> Sequence[BrokerAccountRecord]:
        """The person's connected accounts that a stop applies to."""
        rows = [a for a in self._accounts.connected() if stop.scope == "server" or a.user_id == user_id]
        return [a for a in rows if stop.scope != "account" or a.id == stop.target]


def _refusal(order: OrderIntentRecord) -> OrderRefusedError:
    failed = [check for check in order.checks_json if not check["passed"]]
    return OrderRefusedError(
        order.state_reason or "The order was refused.",
        codes=[check["code"] for check in failed],
        reasons=[check["detail"] for check in failed],
        order_id=order.id,
    )
