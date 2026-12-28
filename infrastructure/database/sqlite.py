"""Engine used only for schema changes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import NullPool


def migration_engine(url: str) -> Engine:
    """An engine with foreign-key enforcement off and explicit transactions.

    Changing a constraint on SQLite means rebuilding the table. With enforcement on, dropping the old copy would
    delete or reject rows in tables that refer to it. ``migrate.upgrade_database`` runs a full foreign-key check
    afterwards.
    """
    if not url.startswith("sqlite"):
        return create_engine(url, poolclass=NullPool)
    if "///" in url and ":memory:" not in url:
        Path(url.split("///", 1)[1]).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, poolclass=NullPool, connect_args={"timeout": 60})

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("PRAGMA busy_timeout=60000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _on_begin(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine
