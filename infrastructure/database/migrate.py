"""Create or upgrade the database schema safely, including when several processes start at once."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from core.configuration.settings import normalize_database_url
from core.exceptions import ConfigurationError
from infrastructure.database.models import Base
from infrastructure.database.sqlite import migration_engine

_MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
_LEGACY_REVISION = "0001_initial_v3"
_LOCK_KEY = 0x4A4D4947  # "JMIG"


@dataclass(frozen=True)
class MigrationResult:
    action: str
    from_revision: str | None
    to_revision: str


def _config(connection: Connection | None = None) -> Config:
    config = Config()
    # The settings of Alembic treat a percent sign as the start of a variable.
    config.set_main_option("script_location", str(_MIGRATIONS).replace("%", "%%"))
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def head_revision() -> str:
    head = ScriptDirectory.from_config(_config()).get_current_head()
    if head is None:
        raise ConfigurationError("No database migrations were found next to the application.")
    return head


def current_revision(database_url: str) -> str | None:
    engine = migration_engine(normalize_database_url(database_url))
    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()


def upgrade_database(database_url: str) -> MigrationResult:
    """Bring a database to the latest schema.

    * An empty database gets the current schema directly.
    * A database made by an older release, which never recorded a revision, is recognised by its tables and
      upgraded.
    * Everything happens in one transaction, so a failure leaves the database as it was.
    """
    head = head_revision()
    engine = migration_engine(normalize_database_url(database_url))
    try:
        with engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})
            before = MigrationContext.configure(connection).get_current_revision()
            if before == head:
                return MigrationResult("unchanged", before, head)
            tables = set(inspect(connection).get_table_names())
            if before is None and "users" not in tables:
                Base.metadata.create_all(connection)
                command.stamp(_config(connection), "head")
                return MigrationResult("created", None, head)
            if before is None:
                command.stamp(_config(connection), _LEGACY_REVISION)
            command.upgrade(_config(connection), "head")
            if connection.dialect.name == "sqlite":
                broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise ConfigurationError(
                        f"The upgrade was cancelled: {len(broken)} row(s) refer to records that do not exist."
                    )
            return MigrationResult("upgraded", before or _LEGACY_REVISION, head)
    finally:
        engine.dispose()
