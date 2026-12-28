"""Alembic environment for SQLite and PostgreSQL.

``infrastructure.database.migrate`` hands over an open connection. Running the ``alembic`` command directly
also works: it then reads ``JARVIS_DATABASE_URL``, falling back to ``alembic.ini``.
"""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy.engine import Connection

from core.configuration.settings import normalize_database_url
from infrastructure.database.models import Base
from infrastructure.database.sqlite import migration_engine

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    return normalize_database_url(
        os.getenv("JARVIS_DATABASE_URL") or config.get_main_option("sqlalchemy.url") or "sqlite:///./data/jarvis.db"
    )


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        # The migration engine issues its own BEGIN, so SQLite schema changes roll back on failure too.
        transactional_ddl=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied: Connection | None = config.attributes.get("connection")
    if supplied is not None:
        _run(supplied)
        return
    engine = migration_engine(_url())
    try:
        with engine.begin() as connection:
            _run(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
