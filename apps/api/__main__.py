"""``python -m apps.api`` starts the application with the host and port from the settings."""

from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Sequence
from typing import Literal

import uvicorn

from apps.api.main import create_app
from core.configuration.envfile import environment, settings_file
from core.configuration.settings import Settings
from core.exceptions import ConfigurationError

#: The addresses asked are this application's own, so a proxy has no part in it.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def who_answers(host: str, port: int) -> Literal["nobody", "jarvis", "another program"]:
    """What already uses the port, so that opening the application twice does not end in an error."""
    try:
        socket.create_connection((host, port), timeout=1.0).close()
    except OSError:
        return "nobody"
    try:
        with _DIRECT.open(f"http://{host}:{port}/api/v1/ready", timeout=5.0) as answer:  # noqa: S310  # nosec B310
            found = json.load(answer)
    except (OSError, ValueError):
        return "another program"
    return "jarvis" if isinstance(found, dict) and {"ready", "version"} <= set(found) else "another program"


def open_when_ready(address: str, *, seconds: float = 300.0) -> bool:
    """Open the browser once the application answers, so that the first page is never an error."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with _DIRECT.open(f"{address}/api/v1/ready", timeout=2.0):  # noqa: S310  # nosec B310
                return webbrowser.open(address)
        except (urllib.error.URLError, OSError):
            time.sleep(0.3)
    return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start JARVIS TRADER.")
    parser.add_argument("--open", action="store_true", help="open it in the browser when it is ready")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env(environment())
    except ConfigurationError as exc:
        print(f"JARVIS TRADER cannot start: {exc.message}", file=sys.stderr)
        return 2
    # Only for the message.
    shown = "127.0.0.1" if settings.host in ("0.0.0.0", "::") else settings.host  # noqa: S104  # nosec B104
    address = f"http://{shown}:{settings.port}"
    there = who_answers(shown, settings.port)
    if there == "jarvis":
        print(f"JARVIS TRADER is already running: open {address}")
        if args.open:
            webbrowser.open(address)
        return 0
    if there == "another program":
        print(
            f"JARVIS TRADER cannot start: another program uses port {settings.port}. Close it, or put another number "
            f"in the file {settings_file() or '.env'}, for example JARVIS_PORT=8010.",
            file=sys.stderr,
        )
        return 2
    try:
        app = create_app(settings)
    except ConfigurationError as exc:
        print(f"JARVIS TRADER cannot start: {exc.message}", file=sys.stderr)
        return 2
    print(f"JARVIS TRADER {settings.version}: open {address} (Ctrl+C stops it)", flush=True)
    if args.open:
        threading.Thread(target=open_when_ready, args=(address,), daemon=True).start()
    # The proxy address is checked by the application itself, so uvicorn must not rewrite it first.
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning", proxy_headers=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
