"""Back up and restore the database, the uploaded pictures, and optionally the keys.

python -m scripts.backup create [--to FOLDER] [--include-keys]
python -m scripts.backup restore ARCHIVE [--replace]
python -m scripts.backup choose        shows the backups that the server made by itself and restores one

Stop the application before restoring. The pictures are encrypted with ``keys/storage.key`` (or
``APEX_ENCRYPTION_KEY_B64``): without that key a restored picture cannot be read. A backup made with
--include-keys holds the keys, so store it as carefully as the keys themselves.
"""

from __future__ import annotations

import argparse
import sqlite3
import subprocess  # nosec B404
import sys
import tarfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from core.configuration.envfile import environment
from core.configuration.settings import Settings
from core.exceptions import ApexError, ConfigurationError
from infrastructure.backup import DailyBackup, create, restore
from infrastructure.running import who_answers

_KINDS = {"daily": "daily", "before": "before an upgrade", "replaced": "what an earlier restore replaced"}


def _stop_if_running(settings: Settings) -> None:
    """A database that is replaced under a running server loses what the server still writes."""
    if who_answers("127.0.0.1", settings.port) == "apex":
        raise ConfigurationError("APEX-QUANTUM is running. Close its window first, then start this again.")


def choose(settings: Settings, ask: Callable[[str], str]) -> int:
    """For a person at the computer: list the backups, ask which one, and keep a copy of what it replaces."""
    _stop_if_running(settings)
    daily = DailyBackup(settings, lambda: datetime.now(UTC))
    found = sorted(daily.folder.glob("apex-*.tar.gz"), key=lambda f: f.stat().st_mtime, reverse=True)
    if not found:
        print(f"There is no backup yet in {daily.folder}")
        return 1
    print("Backups, the newest first:\n")
    for number, file in enumerate(found, start=1):
        made = datetime.fromtimestamp(file.stat().st_mtime)
        kind = next((words for part, words in _KINDS.items() if part in file.name), "made by hand")
        print(f"  {number}.  {made:%d %B %Y, %H:%M}   {kind}, {file.stat().st_size / 1e6:.1f} MB")
    try:
        reply = ask("\nWhich number? Press Enter to change nothing. ").strip()
        if not reply.isdigit() or not 1 <= int(reply) <= len(found):
            print("Nothing was changed.")
            return 0
        if ask("Everything after that moment is replaced. A copy of it is kept. Type YES to go on. ").strip() != "YES":
            print("Nothing was changed.")
            return 0
    except EOFError:
        print("Nothing was changed.")
        return 0
    chosen = found[int(reply) - 1]
    if daily.has_data:
        try:
            name = f"apex-replaced-{datetime.now(UTC):%Y%m%d-%H%M%S}"
            print(f"The present data is kept in {create(settings, daily.folder, False, name=name).name}")
        except ConfigurationError:
            print("The present data is damaged, so no copy of it is kept.")
    print(f"Restored: {', '.join(restore(settings, chosen, replace=True))}. Start APEX-QUANTUM again.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Back up or restore APEX-QUANTUM.")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("create")
    make.add_argument("--to", type=Path, default=Path("./backups"))
    make.add_argument("--include-keys", action="store_true")
    back = commands.add_parser("restore")
    back.add_argument("archive", type=Path)
    back.add_argument("--replace", action="store_true")
    commands.add_parser("choose")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env(environment())
        if args.command == "choose":
            return choose(settings, input)
        if args.command == "create":
            print(f"Backup written to {create(settings, args.to, args.include_keys)}")
        else:
            _stop_if_running(settings)
            print(f"Restored: {', '.join(restore(settings, args.archive, args.replace))}.")
    except (ApexError, OSError, sqlite3.Error, subprocess.CalledProcessError, tarfile.TarError) as exc:
        print(f"Not done: {getattr(exc, 'message', exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
