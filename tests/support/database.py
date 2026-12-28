"""Databases for tests."""

from __future__ import annotations

from infrastructure.database.models import UserRecord
from infrastructure.database.session import DatabaseManager


def memory_database(*, audit_secret: str | None = "test-audit-secret-0123456789abcdef") -> DatabaseManager:
    db = DatabaseManager("sqlite:///:memory:", audit_secret=audit_secret)
    db.create_tables()
    return db


def add_user(db: DatabaseManager, user_id: str = "user_1", role: str = "trader") -> str:
    with db.session() as session:
        session.add(UserRecord(id=user_id, email=f"{user_id}@example.test", password_hash="x", role=role))
    return user_id
