"""Paper accounts: the balance, its ledger, valuation, and reconciliation."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.contracts.schemas import OrderSide, OrderStatus
from core.contracts.vocabulary import DataClass
from core.money import money_equal, plain, round_money, sum_money
from infrastructure.database.models import (
    AccountLedgerRecord,
    DemoAccountRecord,
    DemoOrderRecord,
    PaperFillRecord,
)
from services.execution.paper.pricing import Mark
from services.risk.authority import AccountState, PositionState, RecentOrder

SUPPORTED_ACCOUNT_CURRENCIES = ("INR", "USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "SGD")

OPEN = OrderStatus.FILLED.value
PENDING = OrderStatus.PENDING.value
CLOSED = OrderStatus.CLOSED.value


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:18]}"


def direction(order: DemoOrderRecord) -> float:
    return 1.0 if order.side == OrderSide.BUY.value else -1.0


def unrealized(order: DemoOrderRecord, mark: Mark, *, price: float | None = None) -> float:
    """Open profit or loss in the account currency, before closing charges."""
    entry = order.fill_price if order.fill_price is not None else order.requested_price
    now = mark.exit_price(OrderSide(order.side)) if price is None else price
    return (now - entry) * direction(order) * order.quantity_lots * mark.instrument.contract_size * mark.fx_rate


@dataclass(frozen=True)
class PreviousClose:
    """Closing price before the current trading day, and what one unit of price is worth per lot or share."""

    price: float
    unit_value: float


class AccountBook:
    """The only place that changes a paper balance."""

    def __init__(
        self,
        *,
        currency: str,
        starting_balance: float,
        zone: ZoneInfo,
        clock: Callable[[], datetime],
        stopped: Callable[[Session, str, str | None], bool] = lambda db, user_id, strategy: False,
    ) -> None:
        self._stopped = stopped
        self._currency = currency
        self._starting_balance = starting_balance
        self._zone = zone
        self._clock = clock

    # Trading days ---------------------------------------------------------------------------------------

    def trading_day(self, now: datetime) -> str:
        return now.astimezone(self._zone).date().isoformat()

    def day_start(self, now: datetime) -> datetime:
        local = now.astimezone(self._zone).date()
        return datetime.combine(local, time(0, 0), tzinfo=self._zone).astimezone(UTC)

    # Accounts -------------------------------------------------------------------------------------------

    def get(self, db: Session, user_id: str, *, lock: bool = False) -> DemoAccountRecord:
        """The user's account, created on first use. ``lock`` holds it until the transaction ends."""
        query = select(DemoAccountRecord).where(DemoAccountRecord.user_id == user_id)
        if lock:
            query = query.with_for_update()
        account = db.execute(query).scalar_one_or_none()
        if account is not None:
            return account
        now = self._clock()
        balance = round_money(self._starting_balance, self._currency)
        account = DemoAccountRecord(
            id=new_id("acct"),
            user_id=user_id,
            currency=self._currency,
            balance=balance,
            equity=balance,
            starting_balance=balance,
            peak_equity=balance,
            trading_day=self.trading_day(now),
            day_start_equity=balance,
            daily_realized_pnl=0.0,
            emergency_stop=False,
            epoch=0,
            updated_at=now,
        )
        try:
            with db.begin_nested():
                db.add(account)
                db.flush()
                self._enter(db, account, "opening_balance", balance, None, now)
        except IntegrityError:
            # Another request created it first.
            return db.execute(query).scalar_one()
        return account

    def open_epoch(self, db: Session, account: DemoAccountRecord, balance: float, currency: str) -> None:
        """Start the account again. Earlier trades and ledger entries stay under their own epoch."""
        now = self._clock()
        value = round_money(balance, currency)
        account.epoch += 1
        account.currency = currency
        account.balance = account.equity = account.starting_balance = account.peak_equity = value
        account.day_start_equity = value
        account.trading_day = self.trading_day(now)
        account.daily_realized_pnl = 0.0
        account.updated_at = now
        self._enter(db, account, "opening_balance", value, None, now)

    # Ledger ---------------------------------------------------------------------------------------------

    def _enter(
        self, db: Session, account: DemoAccountRecord, kind: str, amount: float, order_id: str | None, at: datetime
    ) -> None:
        db.add(
            AccountLedgerRecord(
                account_id=account.id,
                user_id=account.user_id,
                epoch=account.epoch,
                kind=kind,
                amount=amount,
                balance_after=account.balance,
                order_id=order_id,
                effective_at=at,
                created_at=self._clock(),
            )
        )
        db.flush()

    def book(
        self, db: Session, account: DemoAccountRecord, kind: str, amount: float, order_id: str | None, at: datetime
    ) -> None:
        """Change the balance and record why."""
        value = round_money(amount, account.currency)
        if value == 0.0:
            return
        account.balance = round_money(account.balance + value, account.currency)
        self._enter(db, account, kind, value, order_id, at)

    def _entries(self, db: Session, account: DemoAccountRecord) -> list[tuple[str, float, datetime]]:
        rows = db.execute(
            select(AccountLedgerRecord.kind, AccountLedgerRecord.amount, AccountLedgerRecord.effective_at).where(
                AccountLedgerRecord.account_id == account.id, AccountLedgerRecord.epoch == account.epoch
            )
        ).all()
        return [(r[0], r[1], r[2]) for r in rows]

    def realized_since(self, db: Session, account: DemoAccountRecord, start: datetime) -> float:
        return sum_money(
            (amount for kind, amount, at in self._entries(db, account) if kind != "opening_balance" and at >= start),
            account.currency,
        )

    def discrepancies(self, db: Session, account: DemoAccountRecord) -> list[str]:
        """Differences between the balance and its ledger. An empty list means they agree."""
        found: list[str] = []
        entries = self._entries(db, account)
        total = sum_money((amount for _, amount, _ in entries), account.currency)
        if not money_equal(total, account.balance, account.currency):
            found.append(f"The balance is {account.balance:.2f} but the ledger adds up to {total:.2f}.")
        if sum(1 for kind, _, _ in entries if kind == "opening_balance") != 1:
            found.append("The ledger does not have exactly one opening balance.")
        return found

    # Valuation ------------------------------------------------------------------------------------------

    @staticmethod
    def active_orders(db: Session, account: DemoAccountRecord) -> list[DemoOrderRecord]:
        """Open positions and waiting orders, oldest first."""
        return list(
            db.execute(
                select(DemoOrderRecord)
                .where(
                    DemoOrderRecord.user_id == account.user_id,
                    DemoOrderRecord.account_epoch == account.epoch,
                    DemoOrderRecord.status.in_((OPEN, PENDING)),
                )
                .order_by(DemoOrderRecord.created_at.asc(), DemoOrderRecord.id.asc())
            ).scalars()
        )

    @staticmethod
    def position_state(order: DemoOrderRecord, mark: Mark, shock: float | None = None) -> PositionState:
        instrument = mark.instrument
        filled = order.status == OPEN
        waiting_price = order.limit_price or order.stop_price or mark.quote.mid
        price = mark.quote.mid if filled else waiting_price
        entry = order.fill_price if filled and order.fill_price is not None else price
        risk: float | None = None
        if order.stop_loss is not None:
            distance = (entry - order.stop_loss) * direction(order)
            # A stop moved past the entry locks in a gain, so nothing is at risk.
            risk = max(0.0, distance) * order.quantity_lots * instrument.contract_size * mark.fx_rate
        return PositionState(
            symbol=order.instrument,
            side=OrderSide(order.side),
            quantity=order.quantity_lots,
            market=instrument.market,
            notional=instrument.notional(order.quantity_lots, price) * mark.fx_rate,
            max_leverage=instrument.max_leverage,
            risk_to_stop=risk,
            base_currency=instrument.base_currency,
            quote_currency=instrument.quote_currency,
            sector=instrument.sector,
            issuer=instrument.issuer,
            filled=filled,
            unrealized=unrealized(order, mark) if filled else 0.0,
            country=instrument.country,
            one_day_shock=shock,
        )

    def losing_streak(self, db: Session, account: DemoAccountRecord, since: datetime) -> int:
        """Trades closed today with a loss, one after the other, counted back from the last one."""
        results = db.execute(
            select(DemoOrderRecord.realized_pnl)
            .where(
                DemoOrderRecord.user_id == account.user_id,
                DemoOrderRecord.account_epoch == account.epoch,
                DemoOrderRecord.status == CLOSED,
                DemoOrderRecord.closed_at >= since,
            )
            .order_by(DemoOrderRecord.closed_at.desc(), DemoOrderRecord.id.desc())
        ).scalars()
        count = 0
        for result in results:
            if result is None or result >= 0:
                break
            count += 1
        return count

    def state(
        self,
        db: Session,
        account: DemoAccountRecord,
        marks: Mapping[str, Mark],
        *,
        venue_connected: bool = True,
        exclude: str | None = None,
        shocks: Mapping[str, float] | None = None,
        strategy: str | None = None,
    ) -> AccountState:
        """The account as the risk authority sees it, valued inside the current transaction."""
        now = self._clock()
        today = self.day_start(now)
        positions: list[PositionState] = []
        unpriced: list[str] = []
        stale: list[str] = []
        for order in self.active_orders(db, account):
            if order.id == exclude:
                continue
            mark = marks.get(order.instrument)
            if mark is None:
                unpriced.append(order.instrument)
                continue
            if mark.quote.is_stale and order.status == OPEN:
                stale.append(order.instrument)
            positions.append(self.position_state(order, mark, (shocks or {}).get(order.instrument)))
        equity = account.balance + sum(p.unrealized for p in positions)
        recent = db.execute(
            select(
                DemoOrderRecord.instrument,
                DemoOrderRecord.side,
                DemoOrderRecord.quantity_lots,
                DemoOrderRecord.initial_quantity,
                DemoOrderRecord.created_at,
                DemoOrderRecord.strategy_tag,
            ).where(
                DemoOrderRecord.user_id == account.user_id,
                DemoOrderRecord.id != (exclude or ""),
                DemoOrderRecord.created_at > min(today, now - timedelta(hours=1)),
                DemoOrderRecord.status != OrderStatus.REJECTED.value,
            )
        ).all()
        kinds = db.execute(
            select(DemoOrderRecord.data_class)
            .where(
                DemoOrderRecord.user_id == account.user_id,
                DemoOrderRecord.account_epoch == account.epoch,
                DemoOrderRecord.id != (exclude or ""),
                DemoOrderRecord.status.in_((OPEN, PENDING, CLOSED)),
                DemoOrderRecord.data_class.is_not(None),
            )
            .distinct()
        ).scalars()
        day_start = account.day_start_equity
        return AccountState(
            currency=account.currency,
            equity=equity,
            peak_equity=account.peak_equity,
            day_start_equity=day_start if day_start is not None else float("nan"),
            emergency_stop=account.emergency_stop or self._stopped(db, account.user_id, strategy),
            reconciled=not self.discrepancies(db, account),
            venue_connected=venue_connected,
            positions=tuple(positions),
            recent_orders=tuple(RecentOrder(r[0], OrderSide(r[1]), r[3] or r[2], r[4], r[5]) for r in recent),
            unpriced_symbols=tuple(dict.fromkeys(unpriced)),
            stale_symbols=tuple(dict.fromkeys(stale)),
            price_kinds=frozenset(kind == DataClass.SIMULATED.value for kind in kinds),
            day_started_at=today,
            losing_streak=self.losing_streak(db, account, today),
        )

    def revalue(
        self,
        db: Session,
        account: DemoAccountRecord,
        state: AccountState,
        previous_closes: Mapping[str, PreviousClose],
    ) -> None:
        """Store the new equity, start a new trading day if one has begun, and update the peak."""
        now = self._clock()
        day = self.trading_day(now)
        if account.trading_day != day:
            # Unknown start-of-day equity stays unknown, which blocks new positions until it can be worked out.
            account.day_start_equity = self._equity_at(db, account, self.day_start(now), previous_closes)
            if account.day_start_equity is not None:
                account.trading_day = day
        account.daily_realized_pnl = self.realized_since(db, account, self.day_start(now))
        if not state.unpriced_symbols:
            account.equity = round_money(state.equity, account.currency)
            account.peak_equity = max(account.peak_equity, account.equity)
        account.updated_at = now
        db.flush()

    def _equity_at(
        self,
        db: Session,
        account: DemoAccountRecord,
        start: datetime,
        previous_closes: Mapping[str, PreviousClose],
    ) -> float | None:
        """Equity when the trading day began: cash then, plus positions held then at the previous close.

        Working it out from the records means the daily loss limit counts a loss made this morning even if
        nothing looked at the account until noon.
        """
        total = sum(
            amount for kind, amount, at in self._entries(db, account) if kind == "opening_balance" or at < start
        )
        held = db.execute(
            select(DemoOrderRecord).where(
                DemoOrderRecord.user_id == account.user_id,
                DemoOrderRecord.account_epoch == account.epoch,
                DemoOrderRecord.status.in_((OPEN, CLOSED)),
                DemoOrderRecord.filled_at < start,
                DemoOrderRecord.closed_at.is_(None) | (DemoOrderRecord.closed_at >= start),
            )
        ).scalars()
        for order in held:
            fills = db.execute(select(PaperFillRecord).where(PaperFillRecord.order_id == order.id)).scalars()
            closed_today = [f for f in fills if f.kind == "close" and f.created_at >= start]
            still_open = order.quantity_lots if order.status == OPEN else 0.0
            previous = previous_closes.get(order.instrument)
            if previous is None:
                if still_open:
                    return None
                # Fully closed today by an earlier call. Value it at the price it was closed at.
                total += sum(f.gross_pnl for f in closed_today)
                continue
            entry = order.fill_price if order.fill_price is not None else order.requested_price
            quantity = still_open + sum(f.quantity for f in closed_today)
            total += (previous.price - entry) * direction(order) * quantity * previous.unit_value
        return round_money(total, account.currency)

    def reconcile_orders(self, db: Session, account: DemoAccountRecord) -> tuple[list[str], int]:
        """Check each order in the current epoch against its own fills."""
        found: list[str] = []
        orders = list(
            db.execute(
                select(DemoOrderRecord).where(
                    DemoOrderRecord.user_id == account.user_id,
                    DemoOrderRecord.account_epoch == account.epoch,
                    DemoOrderRecord.status.in_((OPEN, CLOSED)),
                    # Trades from before fills were recorded have no request hash.
                    DemoOrderRecord.request_hash.is_not(None),
                )
            ).scalars()
        )
        for order in orders:
            fills = db.execute(select(PaperFillRecord).where(PaperFillRecord.order_id == order.id)).scalars().all()
            opened = sum(f.quantity for f in fills if f.kind == "open")
            closed = sum(f.quantity for f in fills if f.kind == "close")
            held = order.quantity_lots if order.status == OPEN else 0.0
            if abs(opened - closed - held) > 1e-8:
                found.append(
                    f"Order {order.id}: its fills leave {plain(opened - closed)} but the position is {plain(held)}."
                )
            commission = sum_money((f.commission for f in fills), account.currency)
            if not money_equal(commission, order.commission_cost, account.currency):
                found.append(f"Order {order.id}: its commission does not match its fills.")
        orphans = db.execute(
            select(func.count())
            .select_from(AccountLedgerRecord)
            .where(
                AccountLedgerRecord.account_id == account.id,
                AccountLedgerRecord.order_id.is_not(None),
                AccountLedgerRecord.order_id.not_in(
                    select(DemoOrderRecord.id).where(DemoOrderRecord.user_id == account.user_id)
                ),
            )
        ).scalar_one()
        if orphans:
            found.append(f"{orphans} ledger entries refer to orders that do not exist.")
        return found, len(orders)
