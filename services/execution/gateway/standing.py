"""How a broker account stands: its value today, its peak, its recent orders, and what is still waiting to fill."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.contracts.broker import Environment
from core.contracts.schemas import OrderSide
from core.exceptions import ApexError
from infrastructure.database.models import AccountSnapshotRecord, BrokerAccountRecord, OrderIntentRecord
from services.brokers.accounts import DISCONNECTED
from services.execution.gateway.facts import OrderFacts, Picture
from services.execution.gateway.states import OPEN, UNRESOLVED, OrderState
from services.markets.fx import CurrencyConverter
from services.markets.instruments import find_instrument
from services.risk.authority import AccountState, PositionState, RecentOrder

_ZONES = {"INR": "Asia/Kolkata", "USD": "America/New_York", "GBP": "Europe/London", "JPY": "Asia/Tokyo"}
#: Orders in these states were never at a broker, so they do not count as activity.
_NEVER_LEFT = (OrderState.DRAFT, OrderState.REFUSED, OrderState.WITHDRAWN, OrderState.NOT_SENT)


class Standing:
    def __init__(self, clock: Callable[[], datetime], practice_money: Decimal) -> None:
        self._clock = clock
        #: Stands in for the balance of a sandbox that has none, so that the limits still mean something.
        self._practice_money = practice_money

    # Days -----------------------------------------------------------------------------------------------

    @staticmethod
    def _zone(account: BrokerAccountRecord) -> ZoneInfo:
        return ZoneInfo(_ZONES.get(account.currency, "UTC"))

    def day(self, account: BrokerAccountRecord) -> str:
        return self._clock().astimezone(self._zone(account)).date().isoformat()

    def day_start(self, account: BrokerAccountRecord) -> datetime:
        zone = self._zone(account)
        return datetime.combine(self._clock().astimezone(zone).date(), time(0, 0), tzinfo=zone).astimezone(UTC)

    # Value ----------------------------------------------------------------------------------------------

    def worth(self, picture: Picture) -> Decimal | None:
        return picture.worth if picture.balances is not None else self._practice_money

    def _snapshot(
        self, db: Session, account: BrokerAccountRecord, day: str | None = None
    ) -> AccountSnapshotRecord | None:
        query = select(AccountSnapshotRecord).where(
            AccountSnapshotRecord.user_id == account.user_id, AccountSnapshotRecord.account_ref == account.id
        )
        if day is not None:
            query = query.where(AccountSnapshotRecord.day == day)
        return db.execute(query.order_by(AccountSnapshotRecord.day.desc()).limit(1)).scalar_one_or_none()

    def opening(self, picture: Picture) -> Decimal | None:
        """What the account was worth when the day began, as well as the broker's figures can tell."""
        if picture.balances is not None and picture.balances.opening is not None:
            return picture.balances.opening
        worth = self.worth(picture)
        return None if worth is None else worth - picture.change_today

    def day_and_peak(self, db: Session, account: BrokerAccountRecord, picture: Picture) -> tuple[float, float]:
        """Value at the start of the day, and the highest value on record. Unknown is not a number."""
        worth = self.worth(picture)
        today = self._snapshot(db, account, self.day(account))
        latest = today or self._snapshot(db, account)
        start = Decimal(repr(today.opening)) if today is not None else self.opening(picture)
        if start is None or worth is None:
            return float("nan"), float("nan")
        peak = max([worth, start] + ([Decimal(repr(latest.peak))] if latest is not None else []))
        return float(start), float(peak)

    def record(self, db: Session, account: BrokerAccountRecord, picture: Picture) -> None:
        """Keep the day's opening, latest, and highest value."""
        worth = self.worth(picture)
        if worth is None or picture.balances is None:
            return
        now, day = self._clock(), self.day(account)
        start, peak = self.day_and_peak(db, account, picture)
        row = self._snapshot(db, account, day)
        if row is None:
            row = AccountSnapshotRecord(
                user_id=account.user_id, account_ref=account.id, epoch=0, day=day, currency=account.currency,
                opening=start, equity=float(worth), peak=peak, created_at=now, updated_at=now,
            )  # fmt: skip
            db.add(row)
        row.equity, row.peak, row.updated_at = float(worth), peak, now
        db.flush()

    def restart_limits(self, db: Session, account: BrokerAccountRecord, worth: Decimal) -> None:
        """Measure losses from here, after money was added or taken out. The caller has asked for the password."""
        row = self._snapshot(db, account, self.day(account))
        if row is not None:
            row.opening = row.equity = row.peak = float(worth)
            row.updated_at = self._clock()
            db.flush()

    # Orders ---------------------------------------------------------------------------------------------

    @staticmethod
    def waiting(db: Session, account_id: str, exclude: str = "") -> list[OrderIntentRecord]:
        names = [state.value for state in OPEN | UNRESOLVED]
        return list(
            db.execute(
                select(OrderIntentRecord).where(
                    OrderIntentRecord.account_id == account_id,
                    OrderIntentRecord.state.in_(names),
                    OrderIntentRecord.id != exclude,
                )
            ).scalars()
        )

    def _waiting_positions(self, db: Session, account_id: str, exclude: str) -> list[PositionState]:
        """Orders that could still open something. They count towards the limits as if they had filled."""
        found = []
        for order in self.waiting(db, account_id, exclude):
            rest = order.quantity - order.filled_quantity
            known = find_instrument(order.instrument)
            if order.reduces or rest <= 0 or known is None:
                continue
            share = float(rest / order.quantity)
            found.append(
                PositionState(
                    symbol=order.instrument,
                    side=OrderSide(order.side),
                    quantity=float(rest),
                    market=known.market,
                    notional=float(order.account_value or 0) * share,
                    max_leverage=known.max_leverage,
                    risk_to_stop=float(order.preview_json.get("risk_amount") or 0.0) * share,
                    base_currency=known.base_currency,
                    quote_currency=known.quote_currency,
                    sector=known.sector,
                    issuer=known.issuer,
                    filled=False,
                    country=known.country,
                )
            )
        return found

    def _open_risk(self, db: Session, account_id: str, facts: OrderFacts) -> dict[str, float]:
        """Money at risk down to the stop, for holdings that were opened here with one."""
        rows = db.execute(
            select(OrderIntentRecord)
            .where(OrderIntentRecord.account_id == account_id, OrderIntentRecord.reduces.is_(False))
            .where(OrderIntentRecord.stop_loss.is_not(None), OrderIntentRecord.average_price.is_not(None))
            .order_by(OrderIntentRecord.created_at.desc())
            .limit(200)
        ).scalars()
        left = {symbol: abs(quantity) for symbol, quantity in facts.picture.quantities.items()}
        values = {p.symbol: p for p in facts.positions}
        found: dict[str, float] = {}
        for order in rows:
            position, held = values.get(order.instrument), left.get(order.instrument, Decimal(0))
            covered = min(held, order.filled_quantity)
            if position is None or covered <= 0 or not order.average_price or order.stop_loss is None:
                continue
            left[order.instrument] = held - covered
            distance = order.average_price - order.stop_loss
            if order.side == OrderSide.SELL.value:
                distance = -distance
            share = float(covered) / position.quantity * float(max(Decimal(0), distance) / order.average_price)
            found[order.instrument] = found.get(order.instrument, 0.0) + position.notional * share
        return found

    def recent(self, db: Session, account: BrokerAccountRecord, exclude: str = "") -> tuple[RecentOrder, ...]:
        since = min(self.day_start(account), self._clock() - timedelta(hours=1))
        rows = db.execute(
            select(OrderIntentRecord).where(
                OrderIntentRecord.account_id == account.id,
                OrderIntentRecord.id != exclude,
                OrderIntentRecord.confirmed_at >= since,
                OrderIntentRecord.state.not_in([s.value for s in _NEVER_LEFT]),
            )
        ).scalars()
        return tuple(
            RecentOrder(
                o.instrument, OrderSide(o.side), float(o.quantity), o.confirmed_at or o.created_at, o.strategy_tag
            )
            for o in rows
        )

    def losing_streak(self, db: Session, account: BrokerAccountRecord) -> int:
        """Sales and buy-backs filled today at a loss, one after the other, counted back from the last one."""
        rows = db.execute(
            select(OrderIntentRecord)
            .where(
                OrderIntentRecord.account_id == account.id,
                OrderIntentRecord.reduces.is_(True),
                OrderIntentRecord.average_price.is_not(None),
                OrderIntentRecord.ended_at >= self.day_start(account),
            )
            .order_by(OrderIntentRecord.ended_at.desc(), OrderIntentRecord.id.desc())
        ).scalars()
        count = 0
        for order in rows:
            entry = order.preview_json.get("held_average")
            if entry is None or order.average_price is None:
                break
            gain = order.average_price - Decimal(str(entry))
            if (gain if order.side == OrderSide.SELL.value else -gain) >= 0:
                break
            count += 1
        return count

    @staticmethod
    def broker_share(
        db: Session, account: BrokerAccountRecord, worth: Decimal | None, rates: CurrencyConverter
    ) -> float | None:
        """This broker's part of the person's real money at all brokers. Practice money is not counted."""
        if account.environment != Environment.LIVE.value or worth is None:
            return None
        here, everywhere = float(worth), float(worth)
        others = db.execute(
            select(BrokerAccountRecord).where(
                BrokerAccountRecord.user_id == account.user_id,
                BrokerAccountRecord.environment == Environment.LIVE.value,
                BrokerAccountRecord.status != DISCONNECTED,
                BrokerAccountRecord.id != account.id,
            )
        ).scalars()
        for other in others:
            amount = other.balances_json.get("worth")
            if amount is None:
                continue
            try:
                value = float(amount) * rates.rate(other.currency, account.currency).rate
            except ApexError:
                # Without a rate the other money cannot be counted, so this broker looks like all of it.
                continue
            everywhere += value
            here += value if other.broker == account.broker else 0.0
        return here / everywhere if everywhere > 0 else None

    # Everything together --------------------------------------------------------------------------------

    def state(
        self,
        db: Session,
        account: BrokerAccountRecord,
        facts: OrderFacts,
        rates: CurrencyConverter,
        *,
        stopped: bool,
        exclude: str = "",
    ) -> AccountState:
        """The account as the independent risk authority sees it."""
        worth = self.worth(facts.picture)
        start, peak = self.day_and_peak(db, account, facts.picture)
        risk = self._open_risk(db, account.id, facts)
        held = tuple(
            replace(position, risk_to_stop=risk.get(position.symbol, position.risk_to_stop))
            for position in facts.positions
        )
        return AccountState(
            currency=account.currency,
            equity=float(worth) if worth is not None else float("nan"),
            peak_equity=peak,
            day_start_equity=start,
            emergency_stop=stopped,
            reconciled=account.reconciled,
            venue_connected="account" not in facts.problems,
            positions=held + tuple(self._waiting_positions(db, account.id, exclude)),
            recent_orders=self.recent(db, account, exclude),
            unpriced_symbols=facts.unpriced,
            # Everything at a broker was traded at real prices, so a simulated one is never mixed in.
            price_kinds=frozenset({False}),
            day_started_at=self.day_start(account),
            losing_streak=self.losing_streak(db, account),
            broker_share=self.broker_share(db, account, worth, rates),
        )
