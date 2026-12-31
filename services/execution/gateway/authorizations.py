"""The owner's permission to trade real money in one account: bounded, short, and easy to end.

A permission is never a setting that stays on. It is given by a signed-in person who proves again who they are and
types a sentence, for a few hours, up to amounts and a number of orders they choose, for the instruments they name. It
ends by itself when the time is up, when the program restarts or is updated, and when the account's keys change.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.configuration.settings import Settings
from core.contracts.broker import AccountMode, Environment
from core.contracts.schemas import OrderSide
from core.exceptions import InvalidRequestError, LiveTradingDisabledError, NotFoundError, StepUpRequiredError
from infrastructure.database.models import (
    BrokerAccountRecord,
    LiveAuthorizationRecord,
    OrderIntentRecord,
    SecondFactorRecord,
)
from infrastructure.database.session import DatabaseManager
from services.brokers.accounts import CONNECTED, BrokerAccounts
from services.execution.gateway.states import OrderState
from services.execution.gateway.switches import KillSwitches
from services.markets.instruments import get_instrument

PHRASE = "TRADE REAL MONEY"
#: How the owner has to prove who they are. A password alone can be guessed or stolen, so it is not enough here.
PROOF = "password_and_code"
MAX_HOURS = 12.0
MAX_ORDERS = 50
MAX_SYMBOLS = 20
#: An order in one of these states put no money at risk, so it does not use up the permission.
_COST_NOTHING = (
    OrderState.DRAFT, OrderState.REFUSED, OrderState.WITHDRAWN, OrderState.NOT_SENT, OrderState.REJECTED
)  # fmt: skip


@dataclass(frozen=True)
class LiveBounds:
    """How far a permission reaches. Amounts are in the account's currency."""

    max_order_value: Decimal
    max_day_value: Decimal
    max_orders: int
    max_quantity: Decimal
    symbols: tuple[str, ...]
    sides: tuple[str, ...] = ("BUY", "SELL")
    hours: float = 4.0

    def as_json(self) -> dict[str, Any]:
        return {
            "max_order_value": format(self.max_order_value, "f"),
            "max_day_value": format(self.max_day_value, "f"),
            "max_orders": self.max_orders,
            "max_quantity": format(self.max_quantity, "f"),
            "symbols": list(self.symbols),
            "sides": list(self.sides),
            "hours": self.hours,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> LiveBounds:
        return cls(
            Decimal(data["max_order_value"]),
            Decimal(data["max_day_value"]),
            int(data["max_orders"]),
            Decimal(data["max_quantity"]),
            tuple(data["symbols"]),
            tuple(data["sides"]),
            float(data["hours"]),
        )


class LiveAuthorizations:
    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        clock: Callable[[], datetime],
        switches: KillSwitches,
        process_id: str,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._switches = switches
        self._process = process_id

    # Reading --------------------------------------------------------------------------------------------

    def why_ended(self, record: LiveAuthorizationRecord, account: BrokerAccountRecord) -> str | None:
        """Why a permission no longer counts, or ``None`` while it does."""
        if record.ended_at is not None:
            return record.end_reason or "ended"
        if not self._settings.live_trading_enabled:
            return "real-money trading was switched off in the settings file"
        if record.expires_at <= self._clock():
            return "its time was up"
        if record.app_version != self._settings.version:
            return "the program was updated"
        if record.process_id != self._process:
            return "the program was restarted"
        if record.credentials_id != account.credentials_id:
            return "the account was signed in to again"
        return None

    def latest(self, db: Session, account_id: str) -> LiveAuthorizationRecord | None:
        return db.execute(
            select(LiveAuthorizationRecord)
            .where(LiveAuthorizationRecord.account_id == account_id)
            # One that was not ended comes first, so two that were given in the same moment are not confused.
            .order_by(
                LiveAuthorizationRecord.ended_at.is_not(None),
                LiveAuthorizationRecord.granted_at.desc(),
                LiveAuthorizationRecord.id.desc(),
            )
            .limit(1)
        ).scalar_one_or_none()

    def current(self, db: Session, account: BrokerAccountRecord) -> LiveAuthorizationRecord | None:
        """The permission that counts right now. Every reader works it out again, so nothing stale can be used."""
        if account.environment != Environment.LIVE.value:
            return None
        record = self.latest(db, account.id)
        return record if record is not None and self.why_ended(record, account) is None else None

    def mode(self, db: Session, account: BrokerAccountRecord) -> AccountMode:
        if account.environment != Environment.LIVE.value:
            return AccountMode.PRACTICE
        return AccountMode.LIVE_TRADING if self.current(db, account) is not None else AccountMode.LIVE_READ_ONLY

    def used(
        self, db: Session, account_id: str, *, since: datetime | None = None, record_id: str = "", exclude: str = ""
    ) -> tuple[int, Decimal]:
        """Number and value of real orders that were sent, under one permission or since a moment."""
        query = select(OrderIntentRecord.account_value).where(
            OrderIntentRecord.account_id == account_id,
            OrderIntentRecord.id != exclude,
            OrderIntentRecord.mode == AccountMode.LIVE_TRADING.value,
            OrderIntentRecord.state.not_in([s.value for s in _COST_NOTHING]),
        )
        if since is not None:
            query = query.where(OrderIntentRecord.confirmed_at >= since)
        if record_id:
            query = query.where(OrderIntentRecord.authorization_id == record_id)
        values = list(db.execute(query).scalars())
        return len(values), sum((v or Decimal(0) for v in values), Decimal(0))

    def violations(
        self,
        db: Session,
        record: LiveAuthorizationRecord,
        *,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        value: Decimal,
        day_start: datetime,
        exclude: str = "",
    ) -> list[str]:
        """How an order would go beyond the permission, or beyond the operator's ceilings for the day."""
        bounds = LiveBounds.from_json(record.bounds_json)
        count, spent = self.used(db, record.account_id, record_id=record.id, exclude=exclude)
        _, today = self.used(db, record.account_id, since=day_start, exclude=exclude)
        day_ceiling = Decimal(str(self._settings.live_max_day_value))
        found = []
        if symbol not in bounds.symbols:
            found.append(f"Your permission does not cover {symbol}. It covers {', '.join(bounds.symbols)}.")
        if side.value not in bounds.sides:
            found.append(f"Your permission does not cover {side.value} orders.")
        if quantity > bounds.max_quantity:
            found.append(f"The quantity is above the {bounds.max_quantity:f} you allowed for one order.")
        if value > bounds.max_order_value:
            found.append(f"The order is worth {value:,.2f}, above the {bounds.max_order_value:,.2f} you allowed.")
        if count >= bounds.max_orders:
            found.append(f"All {bounds.max_orders} orders you allowed have been used.")
        if spent + value > bounds.max_day_value:
            found.append(f"With this order you would pass the {bounds.max_day_value:,.2f} in total that you allowed.")
        if today + value > day_ceiling:
            found.append(f"With this order today's real orders would pass this server's ceiling of {day_ceiling:,.2f}.")
        return found

    def describe(self, db: Session, account: BrokerAccountRecord) -> dict[str, Any] | None:
        record = self.latest(db, account.id)
        if record is None:
            return None
        ended = self.why_ended(record, account)
        count, spent = self.used(db, account.id, record_id=record.id)
        return {
            "id": record.id,
            "active": ended is None,
            "ended_because": ended,
            "granted_at": record.granted_at.isoformat(),
            "expires_at": record.expires_at.isoformat(),
            "proved_with": record.method,
            "bounds": record.bounds_json,
            "orders_used": count,
            "value_used": format(spent, "f"),
        }

    # Giving and ending ----------------------------------------------------------------------------------

    def _checked(self, bounds: LiveBounds) -> LiveBounds:
        order_ceiling = Decimal(str(self._settings.live_max_order_value))
        day_ceiling = Decimal(str(self._settings.live_max_day_value))
        if not 0 < bounds.max_order_value <= order_ceiling:
            raise InvalidRequestError(f"The largest order must be above 0 and at most {order_ceiling:,.2f}.")
        if not bounds.max_order_value <= bounds.max_day_value <= day_ceiling:
            raise InvalidRequestError(f"The total must be at least the largest order, and at most {day_ceiling:,.2f}.")
        if not 1 <= bounds.max_orders <= MAX_ORDERS:
            raise InvalidRequestError(f"Allow 1 to {MAX_ORDERS} orders.")
        if not bounds.max_quantity > 0:
            raise InvalidRequestError("The largest quantity must be above 0.")
        if not 0.25 <= bounds.hours <= MAX_HOURS:
            raise InvalidRequestError(f"The permission can last from a quarter of an hour to {MAX_HOURS:g} hours.")
        if not bounds.sides or not set(bounds.sides) <= {"BUY", "SELL"}:
            raise InvalidRequestError("Allow buying, selling, or both.")
        symbols = tuple(dict.fromkeys(get_instrument(s).symbol for s in bounds.symbols))
        if not 1 <= len(symbols) <= MAX_SYMBOLS:
            raise InvalidRequestError(f"Name 1 to {MAX_SYMBOLS} instruments.")
        return LiveBounds(
            bounds.max_order_value, bounds.max_day_value, bounds.max_orders, bounds.max_quantity, symbols,
            tuple(s for s in ("BUY", "SELL") if s in bounds.sides), bounds.hours,
        )  # fmt: skip

    @staticmethod
    def has_second_factor(db: Session, user_id: str) -> bool:
        row = db.get(SecondFactorRecord, user_id)
        return row is not None and row.confirmed_at is not None

    def obstacles(self, db: Session, user_id: str, account: BrokerAccountRecord) -> list[str]:
        """What has to change before a permission can be given."""
        found = []
        if not self.has_second_factor(db, user_id):
            found.append("Set up an authenticator app in Settings first. Real money needs the second step.")
        if not self._settings.live_trading_enabled:
            found.append(
                "Real-money trading is off on this server. Its operator can allow it with APEX_LIVE_TRADING_ENABLED "
                "in the settings file."
            )
        if account.environment != Environment.LIVE.value:
            found.append("This is a practice account. It needs no permission.")
        if account.status != CONNECTED or account.verified_at is None:
            found.append("Sign in to the broker first.")
        elif not account.profile_json.get("active", False):
            found.append("The broker says that this account is not active.")
        if account.last_synced_at is None or not account.reconciled:
            found.append("The account's holdings and orders have to agree with the broker's record first.")
        found += [stop.describes for stop in self._switches.active(db, user_id, account_id=account.id)]
        return found

    def grant(
        self, user_id: str, account_id: str, bounds: LiveBounds, phrase: str, method: str
    ) -> LiveAuthorizationRecord:
        """Record the owner's permission. The caller has already asked for the password and the code."""
        if phrase.strip() != PHRASE:
            raise InvalidRequestError(f"Type {PHRASE} exactly, to show that you mean it.")
        if method != PROOF:
            raise StepUpRequiredError("Real money needs your password and a current code from your authenticator app.")
        checked = self._checked(bounds)
        now = self._clock()
        with self._db.session() as db:
            account = BrokerAccounts.row(db, user_id, account_id, lock=True)
            obstacles = self.obstacles(db, user_id, account)
            if obstacles:
                raise LiveTradingDisabledError(" ".join(obstacles))
            self._end(db, account_id, "a new permission replaced it")
            record = LiveAuthorizationRecord(
                id=f"live_{uuid.uuid4().hex[:18]}",
                user_id=user_id,
                account_id=account_id,
                bounds_json=checked.as_json(),
                method=method,
                app_version=self._settings.version,
                process_id=self._process,
                credentials_id=account.credentials_id,
                granted_at=now,
                expires_at=now + timedelta(hours=checked.hours),
            )
            db.add(record)
            db.flush()
            self._db.append_audit_event(
                db,
                "LIVE_TRADING_AUTHORIZED",
                user_id,
                {
                    "account_id": account_id, "authorization_id": record.id, "bounds": checked.as_json(),
                    "proved_with": method, "expires_at": record.expires_at.isoformat(),
                },
            )  # fmt: skip
        return record

    def _end(self, db: Session, account_id: str, reason: str) -> list[str]:
        rows = db.execute(
            select(LiveAuthorizationRecord).where(
                LiveAuthorizationRecord.account_id == account_id, LiveAuthorizationRecord.ended_at.is_(None)
            )
        ).scalars()
        ended = []
        for row in rows:
            row.ended_at, row.end_reason = self._clock(), reason[:120]
            ended.append(row.id)
        db.flush()
        return ended

    def end(self, user_id: str, account_id: str, reason: str = "you ended it") -> None:
        """End the permission at once. It needs no password: stopping is always easy."""
        with self._db.session() as db:
            BrokerAccounts.row(db, user_id, account_id)
            ended = self._end(db, account_id, reason)
            if not ended:
                raise NotFoundError("There is no permission to end.")
            self._db.append_audit_event(
                db, "LIVE_TRADING_ENDED", user_id, {"account_id": account_id, "ids": ended, "reason": reason[:120]}
            )
