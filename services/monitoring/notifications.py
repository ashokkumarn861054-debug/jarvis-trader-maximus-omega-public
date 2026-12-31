"""In-app notifications. Nothing is sent by email, text message, or push."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from infrastructure.database.models import NotificationRecord
from infrastructure.database.session import DatabaseManager

Severity = Literal["info", "warning", "alert"]


def notify(
    db: Session, user_id: str, severity: Severity, category: str, title: str, message: str
) -> NotificationRecord:
    """Add a notification inside the caller's transaction, so it appears only if its cause was saved too."""
    record = NotificationRecord(
        id=f"ntf_{uuid.uuid4().hex[:14]}",
        user_id=user_id,
        severity=severity,
        category=category,
        title=title[:200],
        message=message,
    )
    db.add(record)
    return record


class NotificationCenter:
    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    def recent(self, user_id: str, *, unread_only: bool = False, limit: int = 50) -> list[NotificationRecord]:
        query = select(NotificationRecord).where(NotificationRecord.user_id == user_id)
        if unread_only:
            query = query.where(NotificationRecord.is_read.is_(False))
        with self._db.read_session() as db:
            newest_first = (NotificationRecord.created_at.desc(), NotificationRecord.id)
            return list(db.execute(query.order_by(*newest_first).limit(min(200, max(1, limit)))).scalars())

    def unread_count(self, user_id: str) -> int:
        with self._db.read_session() as db:
            return int(
                db.execute(
                    select(func.count())
                    .select_from(NotificationRecord)
                    .where(NotificationRecord.user_id == user_id, NotificationRecord.is_read.is_(False))
                ).scalar_one()
            )

    def mark_read(self, user_id: str, ids: Sequence[str] | None = None) -> int:
        """Mark some notifications as read, or all of them when ``ids`` is ``None``."""
        query = update(NotificationRecord).where(
            NotificationRecord.user_id == user_id, NotificationRecord.is_read.is_(False)
        )
        if ids is not None:
            query = query.where(NotificationRecord.id.in_(list(ids)))
        with self._db.session() as db:
            changed = db.execute(query.values(is_read=True).returning(NotificationRecord.id))
            return len(changed.all())
