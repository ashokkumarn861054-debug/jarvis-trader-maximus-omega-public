"""Leases that let one process at a time run each background job, however many servers are deployed."""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from infrastructure.database.models import JobLeaseRecord
from infrastructure.database.session import DatabaseManager


def process_name() -> str:
    return f"{socket.gethostname()[:30]}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class JobLeases:
    def __init__(
        self, db: DatabaseManager, owner: str, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._db = db
        self.owner = owner
        self._clock = clock

    def acquire(self, name: str, *, lease_seconds: float, every_seconds: float = 0.0) -> bool:
        """Take a job if nobody holds it and it is due. A crashed holder's lease simply runs out."""
        now = self._clock()
        expires = now + timedelta(seconds=lease_seconds)
        due_before = now - timedelta(seconds=every_seconds)
        try:
            with self._db.session() as db:
                if db.get(JobLeaseRecord, name) is None:
                    db.add(JobLeaseRecord(name=name, owner=self.owner, expires_at=expires, last_started_at=now))
                    db.flush()
                    return True
                taken = db.execute(
                    update(JobLeaseRecord)
                    .where(
                        JobLeaseRecord.name == name,
                        JobLeaseRecord.expires_at <= now,
                        (JobLeaseRecord.last_started_at.is_(None)) | (JobLeaseRecord.last_started_at <= due_before),
                    )
                    .values(owner=self.owner, expires_at=expires, last_started_at=now)
                )
                return bool(getattr(taken, "rowcount", 0))
        except IntegrityError:
            # Another process created the row first.
            return False

    def release(self, name: str, *, ok: bool, detail: str = "") -> None:
        now = self._clock()
        with self._db.session() as db:
            row = db.execute(
                select(JobLeaseRecord).where(JobLeaseRecord.name == name, JobLeaseRecord.owner == self.owner)
            ).scalar_one_or_none()
            if row is None:
                return
            row.expires_at = now
            row.last_finished_at = now
            row.last_status = "ok" if ok else "failed"
            row.last_detail = detail[:500]
            row.run_count = (row.run_count or 0) + 1
            if not ok:
                row.failure_count = (row.failure_count or 0) + 1

    def status(self) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            rows = db.execute(select(JobLeaseRecord).order_by(JobLeaseRecord.name)).scalars()
            return [
                {
                    "name": r.name,
                    "last_started_at": r.last_started_at.isoformat() if r.last_started_at else None,
                    "last_finished_at": r.last_finished_at.isoformat() if r.last_finished_at else None,
                    "last_status": r.last_status,
                    "last_detail": r.last_detail,
                    "runs": r.run_count,
                    "failures": r.failure_count,
                }
                for r in rows
            ]
