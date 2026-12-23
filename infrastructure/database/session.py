"""Database engine, session management, and hash-chained audit log writer."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from infrastructure.database.models import AuditLogRecord, Base


class DatabaseManager:
    """Manages SQLAlchemy engine, sessions, schema initialization, and audit chain."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        if database_url.startswith("sqlite:///"):
            db_path = Path(database_url.replace("sqlite:///", "", 1))
            if str(db_path) != ":memory:":
                db_path.parent.mkdir(parents=True, exist_ok=True)
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self.engine: Engine = create_engine(
            database_url,
            connect_args=connect_args,
            future=True,
            pool_pre_ping=True,
        )
        self._session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

    def create_tables(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Generator[Session, None, None]:
        db = self._session_factory()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def append_audit_event(
        self, db: Session, event_type: str, actor_id: str, payload: dict[str, Any]
    ) -> AuditLogRecord:
        last = db.execute(select(AuditLogRecord).order_by(AuditLogRecord.id.desc()).limit(1)).scalar_one_or_none()
        prev_hash = last.entry_hash if last else ("0" * 64)
        canonical = json.dumps(
            {"event_type": event_type, "actor_id": actor_id, "payload": payload, "prev": prev_hash},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        entry_hash = hashlib.sha256(canonical).hexdigest()
        rec = AuditLogRecord(
            event_type=event_type,
            actor_id=actor_id,
            payload_json=payload,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        db.add(rec)
        db.flush()
        return rec

    def verify_audit_chain(self, db: Session) -> tuple[bool, int]:
        rows = db.execute(select(AuditLogRecord).order_by(AuditLogRecord.id.asc())).scalars().all()
        expected_prev = "0" * 64
        for row in rows:
            if row.prev_hash != expected_prev:
                return False, len(rows)
            canonical = json.dumps(
                {
                    "event_type": row.event_type,
                    "actor_id": row.actor_id,
                    "payload": row.payload_json,
                    "prev": row.prev_hash,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            if hashlib.sha256(canonical).hexdigest() != row.entry_hash:
                return False, len(rows)
            expected_prev = row.entry_hash
        return True, len(rows)
