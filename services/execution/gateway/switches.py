"""Emergency stops for everything, one account, or one strategy.

A stop blocks new orders the moment it is stored. What happens to orders that are already at a broker is a fixed policy:
those that have not filled are cancelled, and positions stay as they are. Nothing is ever sold automatically.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from core.exceptions import InvalidRequestError, NotFoundError, PermissionDeniedError
from infrastructure.database.models import KillSwitchRecord
from infrastructure.database.session import DatabaseManager

SCOPES = ("server", "all", "account", "strategy")

OPEN_ORDER_POLICY = (
    "New orders that would add risk are blocked at once. Orders at a broker that have not filled and would add risk are"
    " cancelled, and each cancellation is checked. Orders that only make a position smaller, such as a stop-loss, stay "
    "in place. Positions stay open: the application never sells anything by itself. You can still close positions."
)


@dataclass(frozen=True)
class Stop:
    id: str
    scope: str
    target: str
    reason: str
    set_at: datetime

    @property
    def describes(self) -> str:
        what = {
            "server": "everything on this server",
            "all": "all of your accounts",
            "account": "this account",
            "strategy": f"the strategy {self.target}",
        }[self.scope]
        return f"The emergency stop for {what} is on" + (f": {self.reason}" if self.reason else "") + "."


class KillSwitches:
    def __init__(self, db: DatabaseManager, clock: Callable[[], datetime]) -> None:
        self._db = db
        self._clock = clock

    @staticmethod
    def _stop(row: KillSwitchRecord) -> Stop:
        return Stop(row.id, row.scope, row.target, row.reason, row.set_at)

    def active(
        self, db: Session, user_id: str, *, account_id: str | None = None, strategy: str | None = None
    ) -> list[Stop]:
        """Every stop that applies to an order for this account and strategy."""
        rows = db.execute(
            select(KillSwitchRecord)
            .where(
                KillSwitchRecord.cleared_at.is_(None),
                or_(KillSwitchRecord.scope == "server", KillSwitchRecord.user_id == user_id),
            )
            .order_by(KillSwitchRecord.set_at)
        ).scalars()
        return [
            self._stop(row)
            for row in rows
            if row.scope in ("server", "all")
            or (row.scope == "account" and row.target == account_id)
            or (row.scope == "strategy" and strategy is not None and row.target == strategy)
        ]

    def covers(self, db: Session, user_id: str, strategy: str | None = None) -> bool:
        """Whether a stop applies to the person's paper account too: one for the server, for all accounts, or for the
        strategy."""
        return bool(self.active(db, user_id, strategy=strategy))

    def listed(self, user_id: str) -> list[Stop]:
        """Every stop that is on for this person, whatever it applies to."""
        with self._db.read_session() as db:
            rows = db.execute(
                select(KillSwitchRecord)
                .where(
                    KillSwitchRecord.cleared_at.is_(None),
                    or_(KillSwitchRecord.scope == "server", KillSwitchRecord.user_id == user_id),
                )
                .order_by(KillSwitchRecord.set_at)
            ).scalars()
            return [self._stop(row) for row in rows]

    def set(self, user_id: str, scope: str, target: str = "", reason: str = "", *, is_admin: bool = False) -> Stop:
        """Turn a stop on. Doing it twice changes nothing."""
        if scope not in SCOPES:
            raise InvalidRequestError(f"Choose what to stop: {', '.join(SCOPES)}.")
        if scope == "server" and not is_admin:
            raise PermissionDeniedError("Only an administrator can stop everyone on this server.")
        if scope in ("account", "strategy") and not target:
            raise InvalidRequestError(f"Say which {scope} to stop.")
        name = target[:64] if scope in ("account", "strategy") else ""
        with self._db.session() as db:
            present = db.execute(
                select(KillSwitchRecord).where(
                    KillSwitchRecord.user_id == user_id,
                    KillSwitchRecord.scope == scope,
                    KillSwitchRecord.target == name,
                    KillSwitchRecord.cleared_at.is_(None),
                )
            ).scalars().first()  # fmt: skip
            if present is not None:
                return self._stop(present)
            row = KillSwitchRecord(
                id=f"stop_{uuid.uuid4().hex[:16]}", user_id=user_id, scope=scope, target=name, reason=reason[:300],
                set_at=self._clock(),
            )  # fmt: skip
            db.add(row)
            db.flush()
            self._db.append_audit_event(
                db, "KILL_SWITCH_ON", user_id, {"id": row.id, "scope": scope, "target": name, "reason": row.reason}
            )
            return self._stop(row)

    def clear(self, user_id: str, stop_id: str, *, is_admin: bool = False) -> Stop:
        """Turn a stop off. The caller has already asked for the password."""
        with self._db.session() as db:
            row = db.get(KillSwitchRecord, stop_id)
            allowed = row is not None and (row.user_id == user_id or (row.scope == "server" and is_admin))
            if row is None or not allowed or row.cleared_at is not None:
                raise NotFoundError("There is no such emergency stop.")
            row.cleared_at = self._clock()
            self._db.append_audit_event(
                db, "KILL_SWITCH_OFF", user_id, {"id": row.id, "scope": row.scope, "target": row.target}
            )
            return self._stop(row)
