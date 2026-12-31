"""Database engine, transactions, and the tamper-evident audit chain.

Transactions
------------
``session()`` is a read-write transaction. On SQLite it takes the write lock up front (``BEGIN IMMEDIATE``)
so that two requests cannot both read the same balance and then overwrite each other. ``read_session()`` is
for queries and never blocks a writer. Never hold a write session open across a network call.

Audit chain
-----------
Each entry stores the hash of the entry before it. Two writers must therefore never read the same chain
head: PostgreSQL serialises appenders with a transaction-scoped advisory lock, SQLite with its write lock,
and a unique constraint on ``prev_hash`` turns any remaining race into an error instead of a silent fork.
Version 2 entries also cover the timestamp and carry an HMAC, so someone who can edit the database but does
not hold the application secret cannot rebuild a convincing chain.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from core.configuration.settings import normalize_database_url
from core.observability import TRACE, request_id_var
from infrastructure.database.models import AuditLogRecord, Base
from infrastructure.database.sqlite import switch_to_wal

GENESIS_HASH = "0" * 64
_AUDIT_LOCK_KEY = 0x4A415256  # "JARV"


@dataclass(frozen=True)
class AuditVerification:
    valid: bool
    entries: int
    first_bad_id: int | None
    unsigned_entries: int
    foreign_key_entries: int
    detail: str
    verified_at: datetime


def _canonical_v1(event_type: str, actor_id: str, payload: Any, prev_hash: str) -> bytes:
    return json.dumps(
        {"event_type": event_type, "actor_id": actor_id, "payload": payload, "prev": prev_hash},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _canonical_v2(event_type: str, actor_id: str, payload: Any, prev_hash: str, created_at: datetime) -> bytes:
    stamp = created_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")
    return json.dumps(
        {
            "v": 2,
            "event_type": event_type,
            "actor_id": actor_id,
            "payload": payload,
            "prev": prev_hash,
            "created_at": stamp,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


class DatabaseManager:
    """Manages the SQLAlchemy engine, sessions, schema initialisation, and the audit chain."""

    def __init__(self, database_url: str, *, audit_secret: str | None = None, pool_size: int = 10) -> None:
        self.database_url = normalize_database_url(database_url)
        self.is_sqlite = self.database_url.startswith("sqlite")
        self._memory_lock: threading.RLock | None = None
        # The first words are part of the seal on every audit entry ever written, so they never change.
        self._audit_key = (
            hashlib.sha256(b"jarvis-audit-v2:" + audit_secret.encode("utf-8")).digest() if audit_secret else None
        )
        self._audit_key_id = hashlib.sha256(self._audit_key).hexdigest()[:16] if self._audit_key else None

        options: dict[str, Any] = {"pool_pre_ping": True}
        if self.is_sqlite:
            options["connect_args"] = {"check_same_thread": False, "timeout": 30}
            if ":memory:" in self.database_url or self.database_url in ("sqlite://", "sqlite:///"):
                # One shared connection, used by one session at a time. The default pool would give every
                # thread its own empty database.
                options["poolclass"] = StaticPool
                options.pop("pool_pre_ping")
                self._memory_lock = threading.RLock()
            else:
                Path(make_url(self.database_url).database or "").parent.mkdir(parents=True, exist_ok=True)
        else:
            options.update({"pool_size": pool_size, "max_overflow": pool_size, "pool_timeout": 15})
        self.engine: Engine = create_engine(self.database_url, **options)
        if self.is_sqlite:
            self._configure_sqlite()
        self._session_factory = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)

    def _configure_sqlite(self) -> None:
        memory = self._memory_lock is not None

        @event.listens_for(self.engine, "connect")
        def _on_connect(dbapi_connection: Any, _record: Any) -> None:
            # Take transaction control away from the driver so BEGIN is issued exactly once, by us.
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            if not memory:
                switch_to_wal(cursor)
                cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

        @event.listens_for(self.engine, "begin")
        def _on_begin(connection: Connection) -> None:
            read_only = connection.get_execution_options().get("apex_read_only", False)
            connection.exec_driver_sql("BEGIN" if read_only else "BEGIN IMMEDIATE")

    def create_tables(self) -> None:
        Base.metadata.create_all(self.engine)

    def dispose(self) -> None:
        self.engine.dispose()

    @contextmanager
    def session(self) -> Generator[Session, None, None]:
        """Read-write transaction: commits on success, rolls back on any exception."""
        with self._scope(read_only=False) as db:
            yield db

    @contextmanager
    def read_session(self) -> Generator[Session, None, None]:
        """Read-only transaction. Changes made through it are rolled back."""
        with self._scope(read_only=True) as db:
            yield db

    @contextmanager
    def _scope(self, *, read_only: bool) -> Generator[Session, None, None]:
        lock = self._memory_lock
        if lock is not None:
            lock.acquire()
        db = self._session_factory()
        try:
            if read_only:
                db.connection(execution_options={"apex_read_only": True})
            yield db
            if read_only:
                # Detach first: a rollback would otherwise discard the values of rows the caller keeps.
                db.expunge_all()
                db.rollback()
            else:
                db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
            if lock is not None:
                lock.release()

    def ping(self) -> bool:
        with self.engine.connect().execution_options(apex_read_only=True) as connection:
            connection.execute(text("SELECT 1"))
        return True

    # Audit chain -----------------------------------------------------------------------------------

    def append_audit_event(
        self, db: Session, event_type: str, actor_id: str, payload: dict[str, Any]
    ) -> AuditLogRecord:
        """Append to the chain inside the caller's transaction, so the event and its cause commit together."""
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _AUDIT_LOCK_KEY})
        db.flush()
        prev_hash = (
            db.execute(select(AuditLogRecord.entry_hash).order_by(AuditLogRecord.id.desc()).limit(1)).scalar()
            or GENESIS_HASH
        )
        created_at = datetime.now(UTC)
        # The reference leads from this entry to the request or job that caused it, and to its lines in the log.
        reference = request_id_var.get()
        if reference:
            payload = {**payload, "reference": reference}
        # Round-trip through JSON so the hash covers exactly what the database will return.
        stored_payload = json.loads(json.dumps(payload, default=str))
        entry_hash = hashlib.sha256(
            _canonical_v2(event_type, actor_id, stored_payload, prev_hash, created_at)
        ).hexdigest()
        record = AuditLogRecord(
            event_type=event_type,
            actor_id=actor_id,
            payload_json=stored_payload,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            hash_version=2,
            key_id=self._audit_key_id,
            signature=self._sign(entry_hash),
            created_at=created_at,
        )
        db.add(record)
        db.flush()
        TRACE.add("audit", event_type)
        return record

    def _sign(self, entry_hash: str) -> str | None:
        if self._audit_key is None:
            return None
        return hmac.new(self._audit_key, entry_hash.encode("ascii"), hashlib.sha256).hexdigest()

    def verify_audit(self, db: Session, *, batch_size: int = 2_000) -> AuditVerification:
        """Recompute the whole chain in batches with bounded memory."""
        expected_prev = GENESIS_HASH
        last_id = 0
        count = unsigned = foreign = 0

        def result(valid: bool, bad: int | None, detail: str) -> AuditVerification:
            return AuditVerification(valid, count, bad, unsigned, foreign, detail, datetime.now(UTC))

        while True:
            rows = (
                db.execute(
                    select(AuditLogRecord)
                    .where(AuditLogRecord.id > last_id)
                    .order_by(AuditLogRecord.id.asc())
                    .limit(batch_size)
                )
                .scalars()
                .all()
            )
            if not rows:
                return result(True, None, "Every entry matches its hash and links to the one before it.")
            for row in rows:
                count += 1
                if row.prev_hash != expected_prev:
                    return result(False, row.id, "An entry does not link to the one before it.")
                if row.hash_version == 1:
                    canonical = _canonical_v1(row.event_type, row.actor_id, row.payload_json, row.prev_hash)
                else:
                    canonical = _canonical_v2(
                        row.event_type, row.actor_id, row.payload_json, row.prev_hash, row.created_at
                    )
                if hashlib.sha256(canonical).hexdigest() != row.entry_hash:
                    return result(False, row.id, "An entry's contents do not match its hash.")
                if row.signature is None:
                    unsigned += 1
                elif row.key_id != self._audit_key_id:
                    foreign += 1
                elif not hmac.compare_digest(row.signature, self._sign(row.entry_hash) or ""):
                    return result(False, row.id, "An entry's signature was not made by this application.")
                expected_prev = row.entry_hash
                last_id = row.id
            db.expunge_all()

    def verify_audit_chain(self, db: Session) -> tuple[bool, int]:
        """Compact form of :meth:`verify_audit`."""
        outcome = self.verify_audit(db)
        return outcome.valid, outcome.entries
