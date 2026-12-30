"""Create or upgrade the database schema: ``python -m scripts.migrate``."""

from __future__ import annotations

import sys
from datetime import UTC, datetime

from core.configuration.envfile import environment
from core.configuration.settings import Settings
from core.exceptions import ConfigurationError
from infrastructure.backup import DailyBackup
from infrastructure.database.migrate import current_revision, head_revision, upgrade_database


def main() -> int:
    try:
        settings = Settings.from_env(environment())
        backup = DailyBackup(settings, lambda: datetime.now(UTC))
        if backup.has_data and current_revision(settings.database_url) != head_revision():
            print(f"The database was copied to {backup.before(head_revision())}")
        result = upgrade_database(settings.database_url)
    except ConfigurationError as exc:
        print(f"Migration failed: {exc.message}", file=sys.stderr)
        return 2
    print(f"Database {result.action} at revision {result.to_revision}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
