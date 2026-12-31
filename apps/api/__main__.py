"""``python -m apps.api`` starts the application with the host and port from the settings."""

from __future__ import annotations

import argparse
import sys
import threading
import time
import urllib.error
import webbrowser
from collections.abc import Sequence

import uvicorn

from apps.api.main import create_app
from core.configuration.envfile import environment, settings_file
from core.configuration.settings import Settings
from core.exceptions import ConfigurationError
from infrastructure.running import DIRECT, who_answers


def open_when_ready(address: str, *, seconds: float = 300.0) -> bool:
    """Open the browser once the application answers, so that the first page is never an error."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with DIRECT.open(f"{address}/api/v1/ready", timeout=2.0):  # noqa: S310  # nosec B310
                return webbrowser.open(address)
        except (urllib.error.URLError, OSError):
            time.sleep(0.3)
    return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start APEX-QUANTUM.")
    parser.add_argument("--open", action="store_true", help="open it in the browser when it is ready")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env(environment())
    except ConfigurationError as exc:
        print(f"APEX-QUANTUM cannot start: {exc.message}", file=sys.stderr)
        return 2
    # Only for the message.
    shown = "127.0.0.1" if settings.host in ("0.0.0.0", "::") else settings.host  # noqa: S104  # nosec B104
    address = f"http://{shown}:{settings.port}"
    there = who_answers(shown, settings.port)
    if there == "apex":
        print(f"APEX-QUANTUM is already running: open {address}")
        if args.open:
            webbrowser.open(address)
        return 0
    if there == "another program":
        print(
            f"APEX-QUANTUM cannot start: another program uses port {settings.port}. Close it, or put another number "
            f"in the file {settings_file() or '.env'}, for example APEX_PORT=8010.",
            file=sys.stderr,
        )
        return 2
    try:
        app = create_app(settings)
    except ConfigurationError as exc:
        print(f"APEX-QUANTUM cannot start: {exc.message}", file=sys.stderr)
        return 2
    print(f"APEX-QUANTUM {settings.version}: open {address} (Ctrl+C stops it)", flush=True)
    if args.open:
        threading.Thread(target=open_when_ready, args=(address,), daemon=True).start()
    # The proxy address is checked by the application itself, so uvicorn must not rewrite it first.
    # The pages never send anything over a live connection, so what arrives there may be small and few.
    uvicorn.run(
        app, host=settings.host, port=settings.port, log_level="warning", proxy_headers=False,
        ws_max_size=4096, ws_max_queue=4,
    )  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
