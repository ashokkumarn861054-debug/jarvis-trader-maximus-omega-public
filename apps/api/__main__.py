"""``python -m apps.api`` starts the application with the host and port from the settings."""

from __future__ import annotations

import sys

import uvicorn

from apps.api.main import create_app
from core.configuration.envfile import environment
from core.configuration.settings import Settings
from core.exceptions import ConfigurationError


def main() -> int:
    try:
        settings = Settings.from_env(environment())
        app = create_app(settings)
    except ConfigurationError as exc:
        print(f"JARVIS TRADER cannot start: {exc.message}", file=sys.stderr)
        return 2
    # Only for the message.
    shown = "127.0.0.1" if settings.host in ("0.0.0.0", "::") else settings.host  # noqa: S104  # nosec B104
    print(f"JARVIS TRADER {settings.version}: open http://{shown}:{settings.port} (Ctrl+C stops it)")
    # The proxy address is checked by the application itself, so uvicorn must not rewrite it first.
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning", proxy_headers=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
