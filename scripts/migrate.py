"""Create or upgrade the database schema: ``python -m scripts.migrate``."""

from __future__ import annotations

import sys

from core.configuration.envfile import environment
from core.configuration.settings import Settings
from core.exceptions import ConfigurationError
from infrastructure.database.migrate import upgrade_database


def main() -> int:
    try:
        settings = Settings.from_env(environment())
        result = upgrade_database(settings.database_url)
    except ConfigurationError as exc:
        print(f"Migration failed: {exc.message}", file=sys.stderr)
        return 2
    print(f"Database {result.action} at revision {result.to_revision}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
