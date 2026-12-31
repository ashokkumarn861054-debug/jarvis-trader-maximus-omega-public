"""Placing, filling, changing, and closing paper orders."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NoReturn
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.contracts.schemas import DemoOrderRequest, MarketClass, OrderSide, OrderStatus, OrderType, RiskDecision
from core.exceptions import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    ProviderUnavailableError,
    RiskRejectionError,
)
from core.money import plain, round_money, sum_money
from core.observability import METRICS
from infrastructure.database.models import (
    DemoAccountRecord,
    DemoOrderRecord,
    NotificationRecord,
    PaperFillRecord,
    RiskSettingsRecord,
)
from infrastructure.database.session import DatabaseManager
from services.execution.fills import (
    Slippage,
    entry_on_bar,
    estimate_slippage,
    exit_on_bar,
    reward_to_risk,
)
from services.execution.paper.ledger import (
    CLOSED,
    OPEN,
    PENDING,
    SUPPORTED_ACCOUNT_CURRENCIES,
    AccountBook,
    PreviousClose,
    direction,
    new_id,
)
from services.execution.paper.pricing import BarWalk, Mark, PriceDesk, SharedMoves, TimedBar, is_simulated
from services.execution.paper.reports import PaperReports, account_dict, order_dict
from services.execution.reference import ReferenceStats
from services.execution.venue import Execution, ExecutionVenue, PaperVenue, simulate_execution
from services.market_data.service import MarketDataService
from services.markets.instruments import Instrument
from services.risk.authority import (
    TEMPORARY_CONTROLS,
    AccountState,
    IndependentRiskAuthority,
    MarketState,
    expected_entry,
    order_fingerprint,
)
from services.risk.policy import RiskPolicy

_ZONES = {"IN": "Asia/Kolkata", "US": "America/New_York", "GB": "Europe/London", "JP": "Asia/Tokyo"}
#: A share price that opens this far from the previous close is more likely a split or bonus issue than a move.
_SPLIT_SUSPECT_GAP = 0.35
_EXIT_LABELS = {
    "stop_loss": "Stop-loss reached",
    "stop_loss_gap": "Price opened past the stop-loss",
    "take_profit": "Target reached",
    "take_profit_gap": "Price opened past the target",
    "manual": "Closed as requested",
}


@dataclass(frozen=True)
class OrderResult:
    order: dict[str, Any]
    decision: RiskDecision | None
    #: True when the same request was sent before and this is the earlier result.
    replayed: bool = False


@dataclass(frozen=True)
class _Prices:
    """Market facts gathered before a transaction, for one order's instrument."""

    mark: Mark
    stats: ReferenceStats
    #: Marks for everything the account holds, used to value it.
    account_marks: Mapping[str, Mark]
    #: What the daily history now says the price was on the day the position was opened.
    entry_day_close: float | None = None
    #: How everything the account holds has moved, for the limits on shared risk.
    moves: SharedMoves = field(default_factory=SharedMoves)


class PaperTradingEngine:
    def __init__(
        self,
        db: DatabaseManager,
        market_data: MarketDataService,
        authority: IndependentRiskAuthority,
        *,
        venue: ExecutionVenue | None = None,
        currency: str = "INR",
        starting_balance: float = 1_000_000.0,
        clock: Callable[[], datetime] | None = None,
        stopped: Callable[[Session, str, str | None], bool] = lambda db, user_id, strategy: False,
    ) -> None:
        """``stopped`` says whether an emergency stop outside the paper account covers a person and a strategy."""
        self._db = db
        self._authority = authority
        self._venue: ExecutionVenue = venue or PaperVenue(authority)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._desk = PriceDesk(market_data, self._clock)
        zone = ZoneInfo(_ZONES.get(authority.jurisdiction, "UTC"))
        self._book = AccountBook(
            currency=currency, starting_balance=starting_balance, zone=zone, clock=self._clock, stopped=stopped
        )
        self.reports = PaperReports(db, self._book, self._desk, self._clock)

    # Accounts -------------------------------------------------------------------------------------------

    def ensure_account(self, user_id: str) -> dict[str, Any]:
        with self._db.session() as db:
            return account_dict(self._book.get(db, user_id))

    def reset_account(
        self, user_id: str, starting_balance: float, *, currency: str | None = None, void_open: bool = False
    ) -> dict[str, Any]:
        """Start again with a new balance. Earlier trades stay in the history."""
        code = (currency or "").upper()
        if code and code not in SUPPORTED_ACCOUNT_CURRENCIES:
            raise InvalidRequestError(f"The account currency must be one of {', '.join(SUPPORTED_ACCOUNT_CURRENCIES)}.")
        if not (math.isfinite(starting_balance) and 100.0 <= starting_balance <= 10_000_000_000.0):
            raise InvalidRequestError("The starting balance must be between 100 and 10,000,000,000.")
        with self._db.session() as db:
            account = self._book.get(db, user_id, lock=True)
            active = self._book.active_orders(db, account)
            if active and not void_open:
                raise ConflictError(
                    f"{len(active)} positions or orders are still open. Close them first, or choose to void them."
                )
            for order in active:
                self._cancel(order, "account_reset")
            self._book.open_epoch(db, account, starting_balance, code or account.currency)
            self._db.append_audit_event(
                db,
                "PAPER_ACCOUNT_RESET",
                user_id,
                {
                    "account_id": account.id,
                    "currency": account.currency,
                    "starting_balance": account.balance,
                    "voided_orders": [o.id for o in active],
                },
            )
            return account_dict(account)

    def set_emergency_stop(self, user_id: str, active: bool, reason: str = "") -> dict[str, Any]:
        """Block or allow new positions. Turning it on also cancels every waiting order."""
        with self._db.session() as db:
            account = self._book.get(db, user_id, lock=True)
            cancelled: list[str] = []
            if active:
                for order in self._book.active_orders(db, account):
                    if order.status == PENDING:
                        self._cancel(order, "emergency_stop")
                        cancelled.append(order.id)
            account.emergency_stop = active
            account.updated_at = self._clock()
            self._db.append_audit_event(
                db,
                "EMERGENCY_STOP_UPDATED",
                user_id,
                {"account_id": account.id, "active": active, "reason": reason[:300], "cancelled_orders": cancelled},
            )
            return {**account_dict(account), "cancelled_orders": cancelled}

    def _cancel(self, order: DemoOrderRecord, reason: str) -> None:
        order.status = OrderStatus.CANCELLED.value
        order.close_reason = reason
        order.closed_at = self._clock()

    def user_limits(self, user_id: str) -> RiskPolicy:
        """The policy that applies to a user: the platform's, made stricter by their own settings."""
        with self._db.read_session() as db:
            row = db.get(RiskSettingsRecord, user_id)
            overrides = dict(row.limits_json) if row is not None else {}
        return self._authority.policy.tightened(overrides)

    # Placing orders -------------------------------------------------------------------------------------

    def _normalize(self, request: DemoOrderRequest) -> tuple[DemoOrderRequest, Instrument]:
        if request.expires_at is not None and request.expires_at.tzinfo is None:
            raise InvalidRequestError("The expiry time needs a time zone.")
        instrument = self._desk.resolve(request.instrument)
        return request.model_copy(update={"instrument": instrument.symbol}), instrument

    def _snapshot(self, user_id: str) -> tuple[str, list[DemoOrderRecord]]:
        with self._db.session() as db:
            account = self._book.get(db, user_id)
            return account.currency, self._book.active_orders(db, account)

    def _account_state(
        self,
        db: Session,
        account: DemoAccountRecord,
        marks: Mapping[str, Mark],
        exclude: str | None = None,
        moves: SharedMoves | None = None,
        strategy: str | None = None,
    ) -> AccountState:
        return self._book.state(
            db, account, marks, venue_connected=self._venue.connected(), exclude=exclude, strategy=strategy,
            shocks=moves.shocks if moves is not None else None,
        )  # fmt: skip

    def _moves(self, instrument: Instrument, active: Sequence[DemoOrderRecord], simulated: bool) -> SharedMoves:
        return self._desk.shared_moves(instrument, (o.instrument for o in active), simulated=simulated)

    @staticmethod
    def _market_state(mark: Mark, stats: ReferenceStats, moves: SharedMoves) -> MarketState:
        return MarketState(
            quote=mark.quote,
            fx_rate=mark.fx_rate,
            average_daily_quantity=stats.average_daily_quantity,
            annual_volatility=stats.annual_volatility,
            volatility_ratio=stats.volatility_ratio,
            previous_close=stats.previous_close,
            daily_volatility=stats.daily_volatility,
            one_day_shock=stats.one_day_shock,
            correlations=moves.correlations,
        )

    def preview_order(self, user_id: str, request: DemoOrderRequest) -> dict[str, Any]:
        """Run the risk check and estimate the fill and charges without placing anything."""
        order, instrument = self._normalize(request)
        limits = self.user_limits(user_id)
        currency, active = self._snapshot(user_id)
        mark = self._desk.mark(order.instrument, currency)
        stats = self._desk.reference(instrument, simulated=mark.is_simulated)
        marks, _ = self._desk.marks(active, currency)
        moves = self._moves(instrument, active, mark.is_simulated)
        with self._db.read_session() as db:
            state = self._account_state(
                db, self._book.get(db, user_id), marks, moves=moves, strategy=order.strategy_tag
            )
        decision = self._authority.evaluate_order(
            user_id, order, instrument, self._market_state(mark, stats, moves), state, limits=limits, now=self._clock()
        )
        slippage = self._slippage(mark, stats, order.quantity_lots)
        limit = order.limit_price if order.order_type is OrderType.LIMIT else None
        execution = simulate_execution(
            order.side, order.quantity_lots, instrument, expected_entry(order, mark.quote), slippage, limit
        )
        return {
            # A preview can never be used as an approval.
            "decision": decision.model_copy(update={"approval_token": None}).model_dump(mode="json"),  # nosec B105
            "estimated_fill_price": execution.fill_price,
            "reward_to_risk": reward_to_risk(execution.fill_price, order.stop_loss, order.take_profit),
            "estimated_costs": execution.costs.as_dict(),
            "estimated_cost_in_account": self._charges(execution, currency, mark),
            "quote": mark.quote.model_dump(mode="json"),
            "would_fill_now": order.order_type is OrderType.MARKET and mark.can_trade_now,
            "account_currency": currency,
        }

    def _find_replay(self, db: Session, user_id: str, order: DemoOrderRequest) -> OrderResult | None:
        existing = db.execute(
            select(DemoOrderRecord).where(
                DemoOrderRecord.user_id == user_id, DemoOrderRecord.idempotency_key == order.idempotency_key
            )
        ).scalar_one_or_none()
        if existing is None:
            return None
        if existing.request_hash != order_fingerprint(user_id, order):
            raise ConflictError("This idempotency key was already used for a different order.")
        if existing.status == OrderStatus.REJECTED.value:
            raise RiskRejectionError(existing.rejection_reason or "The order was rejected.", order_id=existing.id)
        return OrderResult(order_dict(existing), None, replayed=True)

    def submit_order(self, user_id: str, request: DemoOrderRequest) -> OrderResult:
        """Check and place a paper order. Raises :class:`RiskRejectionError` when it is refused."""
        order, instrument = self._normalize(request)
        with self._db.read_session() as db:
            replay = self._find_replay(db, user_id, order)
        if replay is not None:
            return replay
        if order.expires_at is not None and order.expires_at <= self._clock():
            raise InvalidRequestError("The expiry time has already passed.")
        # Stops that were reached since the last look must count before new risk is added.
        self.process_account(user_id)
        limits = self.user_limits(user_id)
        currency, active = self._snapshot(user_id)
        try:
            mark = self._desk.mark(order.instrument, currency)
        except ProviderUnavailableError as exc:
            self._reject_unpriced(user_id, order, exc.message)
        stats = self._desk.reference(instrument, simulated=mark.is_simulated)
        marks, _ = self._desk.marks(active, currency)
        moves = self._moves(instrument, active, mark.is_simulated)
        prices = _Prices(mark, stats, marks, moves=moves)

        rejected: RiskRejectionError | None = None
        result: OrderResult | None = None
        with self._db.session() as db:
            account = self._book.get(db, user_id, lock=True)
            replay = self._find_replay(db, user_id, order)
            if replay is not None:
                return replay
            if account.currency != currency:
                raise ConflictError("The account was reset while this order was being checked. Send it again.")
            now = self._clock()
            state = self._account_state(db, account, marks, moves=moves, strategy=order.strategy_tag)
            decision = self._authority.evaluate_order(
                user_id, order, instrument, self._market_state(mark, stats, moves), state, limits=limits, now=now
            )
            record = self._new_record(user_id, account, order, mark)
            record.risk_amount = decision.computed_risk_amount
            db.add(record)
            if decision.approved:
                self._place(db, account, record, order, decision, prices, now)
                result = OrderResult(order_dict(record), decision)
            else:
                self._mark_rejected(db, record, decision.reasons)
                rejected = RiskRejectionError(" ".join(decision.reasons), reasons=decision.reasons, order_id=record.id)
        # The rejection is raised only after the transaction that recorded it has been saved.
        if result is None:
            METRICS.increment("paper_orders_total", outcome="rejected")
            if rejected is None:
                raise RuntimeError("A refused order has no reason recorded.")
            raise rejected
        METRICS.increment("paper_orders_total", outcome=str(result.order["status"]).lower())
        return result

    def _new_record(
        self, user_id: str, account: DemoAccountRecord, order: DemoOrderRequest, mark: Mark | None
    ) -> DemoOrderRecord:
        reference = order.limit_price or order.stop_price or 0.0
        if mark is not None and order.order_type is OrderType.MARKET:
            reference = mark.entry_price(order.side)
        return DemoOrderRecord(
            id=new_id("ord"),
            user_id=user_id,
            account_id=account.id,
            account_epoch=account.epoch,
            idempotency_key=order.idempotency_key,
            request_hash=order_fingerprint(user_id, order),
            instrument=order.instrument,
            side=order.side.value,
            order_type=order.order_type.value,
            quantity_lots=order.quantity_lots,
            initial_quantity=order.quantity_lots,
            limit_price=order.limit_price,
            stop_price=order.stop_price,
            requested_price=reference,
            stop_loss=order.stop_loss,
            take_profit=order.take_profit,
            status=PENDING,
            spread_cost=0.0,
            slippage_cost=0.0,
            commission_cost=0.0,
            price_source=mark.quote.provider if mark is not None else None,
            data_class=mark.quote.data_class.value if mark is not None else None,
            strategy_tag=order.strategy_tag,
            analysis_id=order.analysis_id,
            expires_at=order.expires_at,
            created_at=self._clock(),
        )

    def _mark_rejected(self, db: Session, record: DemoOrderRecord, reasons: Sequence[str]) -> None:
        record.status = OrderStatus.REJECTED.value
        record.rejection_reason = " ".join(reasons)
        record.closed_at = self._clock()
        db.flush()
        self._db.append_audit_event(
            db,
            "PAPER_ORDER_REJECTED",
            record.user_id,
            {
                "order_id": record.id,
                "instrument": record.instrument,
                "side": record.side,
                "quantity": record.quantity_lots,
                "reasons": list(reasons),
            },
        )

    def _reject_unpriced(self, user_id: str, order: DemoOrderRequest, message: str) -> NoReturn:
        """No price is a reason to refuse, and it is recorded like any other."""
        with self._db.session() as db:
            account = self._book.get(db, user_id, lock=True)
            self._find_replay(db, user_id, order)
            record = self._new_record(user_id, account, order, None)
            db.add(record)
            self._mark_rejected(db, record, [message])
            order_id = record.id
        METRICS.increment("paper_orders_total", outcome="rejected")
        raise RiskRejectionError(message, order_id=order_id)

    def _place(
        self,
        db: Session,
        account: DemoAccountRecord,
        record: DemoOrderRecord,
        order: DemoOrderRequest,
        decision: RiskDecision,
        prices: _Prices,
        now: datetime,
    ) -> None:
        """Fill an approved order now if the market allows it, otherwise leave it waiting."""
        mark = prices.mark
        touch = mark.entry_price(order.side)
        if mark.can_trade_now and _reached(record, touch):
            self._fill_entry(db, account, record, order, decision, prices, touch, reason="quote", at=now)
            return
        db.flush()
        self._db.append_audit_event(
            db,
            "PAPER_ORDER_ACCEPTED",
            record.user_id,
            {
                "order_id": record.id,
                "instrument": record.instrument,
                "side": record.side,
                "type": record.order_type,
                "quantity": record.quantity_lots,
                "waiting_for": "market open" if order.order_type is OrderType.MARKET else "price",
            },
        )

    # Fills ----------------------------------------------------------------------------------------------

    @staticmethod
    def _slippage(mark: Mark, stats: ReferenceStats, quantity: float) -> Slippage:
        return estimate_slippage(
            mark.quote.mid,
            2.0 * mark.half_spread,
            quantity,
            average_daily_quantity=stats.average_daily_quantity,
            daily_volatility=stats.daily_volatility,
        )

    @staticmethod
    def _charges(execution: Execution, account_currency: str, mark: Mark) -> float:
        return round_money(execution.costs.total * mark.cost_fx_rate, account_currency)

    def _fill_entry(
        self,
        db: Session,
        account: DemoAccountRecord,
        record: DemoOrderRecord,
        order: DemoOrderRequest,
        decision: RiskDecision,
        prices: _Prices,
        reference_price: float,
        *,
        reason: str,
        at: datetime,
    ) -> None:
        mark = prices.mark
        limit = order.limit_price if order.order_type is OrderType.LIMIT else None
        execution = self._venue.open_position(
            record.user_id,
            order,
            decision,
            mark.instrument,
            reference_price,
            self._slippage(mark, prices.stats, order.quantity_lots),
            price_limit=limit,
            now=self._clock(),
        )
        commission = self._charges(execution, account.currency, mark)
        unit = mark.instrument.contract_size * mark.fx_rate * order.quantity_lots
        record.status = OPEN
        record.requested_price = reference_price
        record.fill_price = execution.fill_price
        record.filled_at = at
        record.evaluated_until = at
        record.price_source = mark.quote.provider
        record.data_class = mark.quote.data_class.value
        record.commission_cost = commission
        record.spread_cost = round_money(mark.half_spread * unit, account.currency)
        record.slippage_cost = round_money(execution.slippage_per_unit * unit, account.currency)
        db.flush()
        self._add_fill(db, record, "open", execution, commission, mark, 0.0, reason, at)
        self._book.book(db, account, "commission", -commission, record.id, at)
        self._db.append_audit_event(
            db,
            "PAPER_ORDER_FILLED",
            record.user_id,
            {
                "order_id": record.id,
                "instrument": record.instrument,
                "side": record.side,
                "quantity": record.quantity_lots,
                "fill_price": record.fill_price,
                "commission": commission,
                "currency": account.currency,
                "price_source": record.price_source,
                "data_class": record.data_class,
            },
        )

    def _add_fill(
        self,
        db: Session,
        record: DemoOrderRecord,
        kind: str,
        execution: Execution,
        commission: float,
        mark: Mark,
        gross: float,
        reason: str,
        at: datetime,
    ) -> None:
        db.add(
            PaperFillRecord(
                id=new_id("fill"),
                order_id=record.id,
                user_id=record.user_id,
                kind=kind,
                side=execution.side.value,
                quantity=execution.quantity,
                reference_price=execution.reference_price,
                fill_price=execution.fill_price,
                commission=commission,
                fx_rate=mark.fx_rate,
                gross_pnl=gross,
                reason=reason,
                price_source=mark.quote.provider,
                data_class=mark.quote.data_class.value,
                quote_time=mark.quote.timestamp,
                created_at=at,
            )
        )
        db.flush()

    def _fill_exit(
        self,
        db: Session,
        account: DemoAccountRecord,
        record: DemoOrderRecord,
        quantity: float,
        prices: _Prices,
        reference_price: float,
        *,
        reason: str,
        at: datetime,
        price_limit: float | None = None,
    ) -> float:
        """Close all or part of a position and book the result. Returns the net amount for this part."""
        mark = prices.mark
        quantity = min(quantity, record.quantity_lots)
        execution = self._venue.close_position(
            OrderSide(record.side),
            quantity,
            mark.instrument,
            reference_price,
            self._slippage(mark, prices.stats, quantity),
            price_limit=price_limit,
        )
        entry = record.fill_price if record.fill_price is not None else record.requested_price
        unit = quantity * mark.instrument.contract_size * mark.fx_rate
        gross = round_money((execution.fill_price - entry) * direction(record) * unit, account.currency)
        commission = self._charges(execution, account.currency, mark)
        before = record.realized_pnl or 0.0
        remaining = round(record.quantity_lots - quantity, 10)
        self._add_fill(db, record, "close", execution, commission, mark, gross, reason, at)
        self._book.book(db, account, "realized_pnl", gross, record.id, at)
        self._book.book(db, account, "commission", -commission, record.id, at)
        record.commission_cost = round_money(record.commission_cost + commission, account.currency)
        record.realized_pnl = self._net_result(db, record, remaining, account.currency)
        record.pending_close_quantity = None
        record.close_requested_at = None
        if remaining <= 0:
            record.status = CLOSED
            record.close_price = execution.fill_price
            record.close_reason = reason
            record.closed_at = at
        else:
            record.quantity_lots = remaining
        db.flush()
        self._db.append_audit_event(
            db,
            "PAPER_POSITION_CLOSED" if remaining <= 0 else "PAPER_POSITION_REDUCED",
            record.user_id,
            {
                "order_id": record.id,
                "instrument": record.instrument,
                "quantity": quantity,
                "remaining": max(0.0, remaining),
                "close_price": execution.fill_price,
                "reason": reason,
                "realized_pnl": record.realized_pnl,
                "currency": account.currency,
            },
        )
        return round_money(record.realized_pnl - before, account.currency)

    @staticmethod
    def _net_result(db: Session, record: DemoOrderRecord, remaining: float, currency: str) -> float:
        """Result of the closed part after all its charges. The opening charge is shared out by quantity."""
        fills = db.execute(select(PaperFillRecord).where(PaperFillRecord.order_id == record.id)).scalars().all()
        closing = [f for f in fills if f.kind == "close"]
        opened = sum_money((f.commission for f in fills if f.kind == "open"), currency)
        closed_quantity = sum(f.quantity for f in closing)
        share = 1.0 if remaining <= 0 else closed_quantity / (closed_quantity + remaining)
        return round_money(
            sum_money((f.gross_pnl for f in closing), currency)
            - sum_money((f.commission for f in closing), currency)
            - round_money(opened * share, currency),
            currency,
        )

    # Closing and changing -------------------------------------------------------------------------------

    @staticmethod
    def _get_order(db: Session, user_id: str, order_id: str) -> DemoOrderRecord:
        record = db.execute(
            select(DemoOrderRecord).where(DemoOrderRecord.id == order_id, DemoOrderRecord.user_id == user_id)
        ).scalar_one_or_none()
        if record is None:
            raise NotFoundError(f"Order '{order_id[:64]}' was not found.")
        return record

    def _open_position(self, db: Session, user_id: str, order_id: str) -> DemoOrderRecord:
        record = self._get_order(db, user_id, order_id)
        if record.status == CLOSED:
            reason = _EXIT_LABELS.get(record.close_reason or "", "Closed").lower()
            raise ConflictError(f"This position is already closed ({reason}).")
        if record.status != OPEN:
            raise ConflictError(f"This order is {record.status.lower()}, so it has no open position.")
        return record

    def _prepare(self, user_id: str, order_id: str) -> _Prices:
        """Bring the account up to date, then price one open position."""
        with self._db.read_session() as db:
            self._open_position(db, user_id, order_id)
        # A stop reached earlier must close the position at its own price, not at the current one.
        self.process_account(user_id)
        with self._db.read_session() as db:
            record = self._open_position(db, user_id, order_id)
            currency = self._book.get(db, user_id).currency
        mark = self._desk.mark(record.instrument, currency, simulated=is_simulated(record))
        stats = self._desk.reference(mark.instrument, simulated=mark.is_simulated)
        return _Prices(mark, stats, {record.instrument: mark})

    def close_position(self, user_id: str, order_id: str, quantity: float | None = None) -> dict[str, Any]:
        """Close all or part of a position. Allowed even while the emergency stop is on."""
        prices = self._prepare(user_id, order_id)
        mark = prices.mark
        now = self._clock()
        with self._db.session() as db:
            account = self._book.get(db, user_id, lock=True)
            record = self._open_position(db, user_id, order_id)
            wanted = record.quantity_lots if quantity is None else quantity
            if not math.isfinite(wanted) or not 0 < wanted <= record.quantity_lots + 1e-12:
                raise InvalidRequestError(f"The quantity must be above 0 and at most {plain(record.quantity_lots)}.")
            if wanted < record.quantity_lots:
                left = round(record.quantity_lots - wanted, 10)
                errors = mark.instrument.quantity_errors(wanted) or mark.instrument.quantity_errors(left)
                if errors:
                    raise InvalidRequestError(errors[0])
            if mark.can_trade_now:
                price = mark.exit_price(OrderSide(record.side))
                net = self._fill_exit(db, account, record, wanted, prices, price, reason="manual", at=now)
                return {**order_dict(record), "slice_realized_pnl": net, "queued": False}
            if mark.is_waiting_for_data:
                raise ConflictError(
                    f"The {record.instrument} price is not current: {mark.quote.stale_reason}. Try again shortly."
                )
            record.pending_close_quantity = wanted
            record.close_requested_at = now
            db.flush()
            self._db.append_audit_event(db, "PAPER_CLOSE_QUEUED", user_id, {"order_id": record.id, "quantity": wanted})
            opens = mark.instrument.calendar.next_open(now)
            return {
                **order_dict(record),
                "slice_realized_pnl": None,
                "queued": True,
                "expected_at": opens.isoformat() if opens else None,
            }

    def cancel_order(self, user_id: str, order_id: str) -> dict[str, Any]:
        """Cancel a waiting order, or a close that is waiting for the market to open."""
        with self._db.session() as db:
            self._book.get(db, user_id, lock=True)
            record = self._get_order(db, user_id, order_id)
            if record.status == PENDING:
                self._cancel(record, "user")
            elif record.status == OPEN and record.pending_close_quantity is not None:
                record.pending_close_quantity = None
                record.close_requested_at = None
            else:
                raise ConflictError(f"This order is {record.status.lower()}, so there is nothing to cancel.")
            db.flush()
            self._db.append_audit_event(db, "PAPER_ORDER_CANCELLED", user_id, {"order_id": record.id})
            return order_dict(record)

    def change_protection(
        self, user_id: str, order_id: str, *, stop_loss: float | None = None, take_profit: float | None = None
    ) -> dict[str, Any]:
        """Move a stop or target. A stop can move towards the price, never away from it."""
        if stop_loss is None and take_profit is None:
            raise InvalidRequestError("Give a new stop-loss, a new take-profit, or both.")
        for value in (stop_loss, take_profit):
            if value is not None and not (math.isfinite(value) and value > 0):
                raise InvalidRequestError("Price levels must be positive numbers.")
        prices = self._prepare(user_id, order_id)
        with self._db.session() as db:
            self._book.get(db, user_id, lock=True)
            record = self._open_position(db, user_id, order_id)
            sign = direction(record)
            price = prices.mark.exit_price(OrderSide(record.side))
            if stop_loss is not None:
                if (price - stop_loss) * sign <= 0:
                    raise InvalidRequestError(f"The stop-loss is on the wrong side of the price ({plain(price)}).")
                if record.stop_loss is not None and (stop_loss - record.stop_loss) * sign < 0:
                    raise InvalidRequestError("A stop-loss can be moved closer to the price, not further away.")
                record.stop_loss = stop_loss
            if take_profit is not None:
                if (take_profit - price) * sign <= 0:
                    raise InvalidRequestError(f"The take-profit is on the wrong side of the price ({plain(price)}).")
                record.take_profit = take_profit
            # The new levels apply from now on, not to bars from before the change.
            record.evaluated_until = self._clock()
            db.flush()
            self._db.append_audit_event(
                db,
                "PAPER_PROTECTION_CHANGED",
                user_id,
                {"order_id": record.id, "stop_loss": record.stop_loss, "take_profit": record.take_profit},
            )
            return order_dict(record)

    def apply_split(self, user_id: str, order_id: str, ratio: float) -> dict[str, Any]:
        """Adjust a position for a share split or bonus issue. ``ratio`` is new shares per old share."""
        if not (math.isfinite(ratio) and 0.01 <= ratio <= 100.0) or math.isclose(ratio, 1.0):
            raise InvalidRequestError("The ratio must be between 0.01 and 100, and not 1.")
        with self._db.read_session() as db:
            symbol = self._open_position(db, user_id, order_id).instrument
        instrument = self._desk.resolve(symbol)
        if instrument.market not in (MarketClass.STOCKS, MarketClass.ETFS):
            raise InvalidRequestError("Only shares and funds can split.")
        with self._db.session() as db:
            self._book.get(db, user_id, lock=True)
            record = self._open_position(db, user_id, order_id)
            quantity = round(record.quantity_lots * ratio, 10)
            if errors := instrument.quantity_errors(quantity):
                raise InvalidRequestError(errors[0])
            record.quantity_lots = quantity
            record.initial_quantity = round((record.initial_quantity or quantity) * ratio, 10)
            record.fill_price = (record.fill_price or record.requested_price) / ratio
            for name in ("stop_loss", "take_profit"):
                level = getattr(record, name)
                if level is not None:
                    setattr(record, name, instrument.round_price(level / ratio))
            for fill in db.execute(select(PaperFillRecord).where(PaperFillRecord.order_id == record.id)).scalars():
                fill.quantity = round(fill.quantity * ratio, 10)
                fill.fill_price /= ratio
                fill.reference_price /= ratio
            record.hold_reason = None
            db.flush()
            self._db.append_audit_event(
                db, "PAPER_POSITION_SPLIT", user_id, {"order_id": record.id, "ratio": ratio, "quantity": quantity}
            )
            return order_dict(record)

    def release_hold(self, user_id: str, order_id: str) -> dict[str, Any]:
        """Turn automatic stops back on after a price change that was real, not a split."""
        with self._db.session() as db:
            self._book.get(db, user_id, lock=True)
            record = self._open_position(db, user_id, order_id)
            if record.hold_reason is None:
                raise ConflictError("Automatic stops are not paused for this position.")
            record.hold_reason = "released"
            db.flush()
            self._db.append_audit_event(db, "PAPER_HOLD_RELEASED", user_id, {"order_id": record.id})
            return order_dict(record)

    # Bringing accounts up to date -----------------------------------------------------------------------

    def users_with_active_orders(self) -> list[str]:
        with self._db.read_session() as db:
            return list(
                db.execute(
                    select(DemoOrderRecord.user_id)
                    .where(DemoOrderRecord.status.in_((OPEN, PENDING)))
                    .distinct()
                    .order_by(DemoOrderRecord.user_id)
                ).scalars()
            )

    def process_account(self, user_id: str) -> dict[str, Any]:
        """Fill waiting orders, apply stops and targets, run queued closes, and revalue the account."""
        currency, active = self._snapshot(user_id)
        limits = self.user_limits(user_id)
        marks, problems = self._desk.marks(active, currency)
        events: list[dict[str, Any]] = []
        for order in active:
            mark = marks.get(order.instrument)
            if mark is None:
                continue
            since = order.evaluated_until or order.filled_at or order.created_at
            walk = self._desk.bars_since(mark.instrument, since, simulated=mark.is_simulated)
            if walk.unchecked_from is not None and order.status == OPEN:
                problems[order.instrument] = (
                    f"No price history from {walk.unchecked_from:%d %b %H:%M} UTC, so stops in that time "
                    "could not be checked."
                )
            stats = self._desk.reference(mark.instrument, simulated=mark.is_simulated)
            entry_day = (
                self._desk.close_on(mark.instrument, order.filled_at, simulated=mark.is_simulated)
                if order.filled_at is not None
                else None
            )
            # Only a waiting order can add risk, so only it needs to know how the holdings move together.
            others = [o for o in active if o.id != order.id] if order.status == PENDING else []
            moves = self._moves(mark.instrument, others, mark.is_simulated) if others else SharedMoves()
            prices = _Prices(mark, stats, marks, entry_day, moves)
            events.extend(self._process_order(user_id, order.id, prices, walk, limits))

        day_start = self._book.day_start(self._clock())
        closes: dict[str, PreviousClose] = {}
        for symbol, mark in marks.items():
            price = self._desk.close_before(mark.instrument, day_start, simulated=mark.is_simulated)
            if price is not None:
                closes[symbol] = PreviousClose(price, mark.instrument.contract_size * mark.fx_rate)
        with self._db.session() as db:
            account = self._book.get(db, user_id, lock=True)
            state = self._account_state(db, account, marks)
            self._book.revalue(db, account, state, closes)
        return {
            "events": events,
            "filled_order_ids": [e["order_id"] for e in events if e["event"] == "filled"],
            "closed_order_ids": [e["order_id"] for e in events if e["event"] == "closed"],
            "closed_count": sum(1 for e in events if e["event"] == "closed"),
            "problems": problems,
            "equity": None if state.unpriced_symbols else round_money(state.equity, currency),
        }

    def _process_order(
        self, user_id: str, order_id: str, prices: _Prices, walk: BarWalk, limits: RiskPolicy
    ) -> list[dict[str, Any]]:
        """Walk one order through completed bars, then through the current price."""
        events: list[dict[str, Any]] = []
        mark = prices.mark
        with self._db.session() as db:
            account = self._book.get(db, user_id, lock=True)
            record = self._get_order(db, user_id, order_id)
            if record.status not in (OPEN, PENDING):
                return events
            # Another request may have moved the order on since the bars were chosen.
            floor = record.evaluated_until or record.filled_at or record.created_at
            previous_close: float | None = None
            for bar in walk.bars:
                if bar.start < floor:
                    previous_close = bar.candle.close
                    continue
                if not self._process_bar(db, account, record, bar, previous_close, prices, limits, events):
                    break
                previous_close = bar.candle.close
                record.evaluated_until = bar.end
            if record.status in (OPEN, PENDING) and mark.can_trade_now:
                self._process_quote(db, account, record, prices, limits, events)
            if record.status == PENDING and record.expires_at is not None and self._clock() >= record.expires_at:
                self._cancel(record, "expired")
                db.flush()
                self._db.append_audit_event(db, "PAPER_ORDER_EXPIRED", user_id, {"order_id": record.id})
                events.append({"event": "expired", "order_id": record.id, "instrument": record.instrument})
        return events

    def _process_bar(
        self,
        db: Session,
        account: DemoAccountRecord,
        record: DemoOrderRecord,
        bar: TimedBar,
        previous_close: float | None,
        prices: _Prices,
        limits: RiskPolicy,
        events: list[dict[str, Any]],
    ) -> bool:
        """Apply one completed bar. Returns whether to go on to the next one."""
        side = OrderSide(record.side)
        against = prices.mark.half_spread * direction(record)
        entered_inside_bar = False
        if record.status == PENDING:
            if record.expires_at is not None and bar.start >= record.expires_at:
                return False
            fill = entry_on_bar(OrderType(record.order_type), side, bar.candle, record.limit_price, record.stop_price)
            if fill is None:
                return True
            # Bars hold trade prices, so an order that crosses the spread pays half of it on top.
            crosses = record.order_type != OrderType.LIMIT.value
            price = fill.price + (against if crosses else 0.0)
            event = self._enter_waiting(db, account, record, prices, limits, price, fill.reason, bar.start)
            if event is None:
                return False
            events.append(event)
            if record.status != OPEN:
                return False
            entered_inside_bar = not fill.at_open
        queued = record.pending_close_quantity
        if queued is not None and record.close_requested_at is not None and bar.start >= record.close_requested_at:
            price = bar.candle.open - against
            self._fill_exit(db, account, record, queued, prices, price, reason="manual", at=bar.start)
            events.append(self._closed_event(db, record, account.currency))
            if record.status != OPEN:
                return False
        if record.hold_reason not in (None, "released"):
            return True
        hit = exit_on_bar(side, bar.candle, record.stop_loss, record.take_profit, entered_inside_bar=entered_inside_bar)
        if hit is None:
            return True
        if self._hold_for_split(db, record, bar.candle.open, previous_close, prices, events):
            return True
        is_target = hit.reason.startswith("take_profit")
        self._fill_exit(
            db,
            account,
            record,
            record.quantity_lots,
            prices,
            hit.price if is_target else hit.price - against,
            reason=hit.reason,
            at=bar.start,
            price_limit=hit.price if is_target else None,
        )
        events.append(self._closed_event(db, record, account.currency))
        return False

    def _hold_for_split(
        self,
        db: Session,
        record: DemoOrderRecord,
        price: float,
        previous_close: float | None,
        prices: _Prices,
        events: list[dict[str, Any]],
    ) -> bool:
        """Pause automatic exits when a share split or bonus issue is the likely cause of the price change.

        There are two signs. The price opens far from the previous close, or the source has already adjusted its
        history, so the day the position was opened now shows a very different price from the one it filled at.
        """
        entry = record.fill_price
        if prices.mark.instrument.market not in (MarketClass.STOCKS, MarketClass.ETFS) or not entry:
            return False
        if record.hold_reason == "released":
            return False
        before = previous_close if previous_close is not None else prices.stats.previous_close
        gap = abs(price / before - 1.0) if before else 0.0
        adjusted = abs(prices.entry_day_close / entry - 1.0) if prices.entry_day_close else 0.0
        if max(gap, adjusted) < _SPLIT_SUSPECT_GAP:
            return False
        record.hold_reason = (
            f"{record.instrument} is now at {plain(price)}, and the position was opened at {plain(entry)}. That looks "
            "like a share split or bonus issue, so the stop-loss was not applied. Adjust the position for the split, "
            "or turn automatic stops back on if the price change is real."
        )
        db.flush()
        self._db.append_audit_event(
            db, "PAPER_POSITION_HELD", record.user_id, {"order_id": record.id, "reason": record.hold_reason}
        )
        self._notify(db, record.user_id, "alert", f"Check your {record.instrument} position", record.hold_reason)
        events.append({"event": "held", "order_id": record.id, "instrument": record.instrument})
        return True

    def _process_quote(
        self,
        db: Session,
        account: DemoAccountRecord,
        record: DemoOrderRecord,
        prices: _Prices,
        limits: RiskPolicy,
        events: list[dict[str, Any]],
    ) -> None:
        """Act on the current price."""
        now = self._clock()
        side = OrderSide(record.side)
        if record.status == PENDING:
            touch = prices.mark.entry_price(side)
            expired = record.expires_at is not None and now >= record.expires_at
            if not expired and _reached(record, touch):
                event = self._enter_waiting(db, account, record, prices, limits, touch, "quote", now)
                if event is not None:
                    events.append(event)
            return
        price = prices.mark.exit_price(side)
        sign = direction(record)
        quantity = record.quantity_lots
        limit: float | None = None
        if record.pending_close_quantity is not None:
            reason, quantity = "manual", record.pending_close_quantity
        elif record.hold_reason not in (None, "released"):
            return
        elif record.stop_loss is not None and (price - record.stop_loss) * sign <= 0:
            reason = "stop_loss"
        elif record.take_profit is not None and (price - record.take_profit) * sign >= 0:
            reason, limit = "take_profit", record.take_profit
        else:
            return
        if reason != "manual" and self._hold_for_split(db, record, price, None, prices, events):
            return
        self._fill_exit(db, account, record, quantity, prices, price, reason=reason, at=now, price_limit=limit)
        events.append(self._closed_event(db, record, account.currency))

    def _enter_waiting(
        self,
        db: Session,
        account: DemoAccountRecord,
        record: DemoOrderRecord,
        prices: _Prices,
        limits: RiskPolicy,
        price: float,
        reason: str,
        at: datetime,
    ) -> dict[str, Any] | None:
        """A waiting order's price has come. Check the risk again with the account as it is now.

        Returns ``None`` when the check could not be completed for a passing reason, such as an outdated price.
        The order then stays as it is and the same bar is looked at again next time.
        """
        mark = prices.mark
        if mark.is_waiting_for_data:
            return None
        kind = OrderType(record.order_type)
        # A stop order that has been reached behaves as a market order.
        market = kind is not OrderType.LIMIT
        order = DemoOrderRequest(
            instrument=record.instrument,
            side=OrderSide(record.side),
            quantity_lots=record.quantity_lots,
            order_type=OrderType.MARKET if market else OrderType.LIMIT,
            limit_price=None if market else record.limit_price,
            stop_loss=record.stop_loss,
            take_profit=record.take_profit,
            idempotency_key=record.idempotency_key,
        )
        # The risk check should see the price the order fills at, which may be from earlier today.
        shift = price - mark.entry_price(order.side)
        quote = mark.quote.model_copy(
            update={
                "bid": mark.quote.bid + shift,
                "ask": mark.quote.ask + shift,
                # Freshness of the current price was settled above. A completed bar cannot go stale.
                "is_stale": False,
            }
        )
        market_state = self._market_state(
            Mark(mark.instrument, quote, mark.fx_rate, mark.cost_currency, mark.cost_fx_rate),
            prices.stats,
            prices.moves,
        )
        db.flush()
        decision = self._authority.evaluate_order(
            record.user_id,
            order,
            mark.instrument,
            market_state,
            self._account_state(
                db, account, prices.account_marks, exclude=record.id, moves=prices.moves, strategy=record.strategy_tag
            ),
            limits=limits,
            now=self._clock(),
            triggered=True,
        )
        if not decision.approved:
            failed = {c.control for c in decision.checks if not c.passed}
            if failed <= TEMPORARY_CONTROLS:
                return None
            self._mark_rejected(db, record, decision.reasons)
            self._notify(
                db,
                record.user_id,
                "warning",
                f"{record.instrument} order not filled",
                "Its price was reached, but the risk check failed. " + " ".join(decision.reasons),
            )
            return {"event": "rejected", "order_id": record.id, "instrument": record.instrument}
        self._fill_entry(db, account, record, order, decision, prices, price, reason=reason, at=at)
        record.risk_amount = decision.computed_risk_amount
        db.flush()
        self._notify(
            db,
            record.user_id,
            "info",
            f"{record.instrument} order filled",
            f"{record.side} {plain(record.quantity_lots)} at {plain(record.fill_price or 0.0)}.",
        )
        return {"event": "filled", "order_id": record.id, "instrument": record.instrument}

    def _closed_event(self, db: Session, record: DemoOrderRecord, currency: str) -> dict[str, Any]:
        closed = record.status == CLOSED
        if closed:
            label = _EXIT_LABELS.get(record.close_reason or "", "Closed")
            self._notify(
                db,
                record.user_id,
                "alert" if (record.close_reason or "").startswith("stop") else "info",
                f"{record.instrument} position closed",
                f"{label} at {plain(record.close_price or 0.0)}. Result: {record.realized_pnl or 0.0:,.2f} {currency}.",
            )
        return {
            "event": "closed" if closed else "reduced",
            "order_id": record.id,
            "instrument": record.instrument,
            "reason": record.close_reason,
            "realized_pnl": record.realized_pnl,
        }

    def _notify(self, db: Session, user_id: str, severity: str, title: str, message: str) -> None:
        db.add(
            NotificationRecord(
                id=new_id("ntf"),
                user_id=user_id,
                severity=severity,
                category="paper_trading",
                title=title[:200],
                message=message,
                created_at=self._clock(),
            )
        )


def _reached(record: DemoOrderRecord, touch: float) -> bool:
    """Whether a waiting order would fill at the price ``touch``."""
    kind = OrderType(record.order_type)
    if kind is OrderType.MARKET:
        return True
    sign = direction(record)
    if kind is OrderType.LIMIT:
        return record.limit_price is not None and (record.limit_price - touch) * sign >= 0
    return record.stop_price is not None and (touch - record.stop_price) * sign >= 0
