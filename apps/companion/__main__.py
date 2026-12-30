"""Starts the desktop companion: ``python -m apps.companion``, or ``companion.bat`` on Windows."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from apps.companion.link import Link, LinkError
from apps.companion.store import Store
from core.configuration.envfile import environment, user_folder

ROOT = Path(__file__).resolve().parents[2]


def address_of(settings: dict[str, str]) -> str:
    """Where the application on this computer listens, from its own settings."""
    return f"http://127.0.0.1:{settings.get('APEX_PORT', '').strip() or 8000}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show the APEX-QUANTUM companion on the desktop.")
    parser.add_argument("--address", help="where APEX-QUANTUM runs, if not on this computer (https only)")
    parser.add_argument("--measure", type=float, default=0.0, metavar="SECONDS", help="print what it costs, then end")
    parser.add_argument("--stop", action="store_true", help="end the companion that is running")
    args = parser.parse_args(argv)
    try:
        from apps.companion.app import run, stop
    except ImportError as exc:
        print(f"The companion's own packages are missing ({exc}). Start it with: python start.py --companion")
        return 2
    store = Store(user_folder(Path.home()))
    if args.stop:
        return stop(store.folder)
    try:
        link = Link(args.address or address_of(environment()), store.key())
    except LinkError as exc:
        print(exc, file=sys.stderr)
        return 2
    return run(store, link, ROOT, measure=args.measure)


if __name__ == "__main__":
    raise SystemExit(main())
