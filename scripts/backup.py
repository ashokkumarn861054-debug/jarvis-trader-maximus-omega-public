"""Back up and restore the database, the uploaded pictures, and optionally the keys.

python -m scripts.backup create [--to FOLDER] [--include-keys]
python -m scripts.backup restore ARCHIVE [--replace]

Stop the application before restoring. The pictures are encrypted with ``keys/storage.key`` (or
``JARVIS_ENCRYPTION_KEY_B64``): without that key a restored picture cannot be read. A backup made with
--include-keys holds the keys, so store it as carefully as the keys themselves.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import subprocess  # nosec B404
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import URL, make_url

from core.configuration.envfile import environment
from core.configuration.settings import Settings, normalize_database_url
from core.exceptions import ConfigurationError, JarvisError


def _sqlite_path(url: URL) -> Path:
    if not url.database or url.database == ":memory:":
        raise ConfigurationError("The database is in memory, so there is nothing to back up.")
    return Path(url.database)


def _postgres(url: URL, program: str, *args: str) -> None:
    if shutil.which(program) is None:
        raise ConfigurationError(f"{program} is not installed. Install the PostgreSQL client tools.")
    env = {**os.environ, "PGPASSWORD": url.password or ""}
    where = ["--host", url.host or "localhost", "--port", str(url.port or 5432), "--username", url.username or "jarvis"]
    # Fixed program, no shell.
    subprocess.run([program, *where, "--dbname", url.database or "jarvis", *args], env=env, check=True)  # noqa: S603  # nosec B603


def create(settings: Settings, folder: Path, include_keys: bool) -> Path:
    url = make_url(normalize_database_url(settings.database_url))
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"jarvis-backup-{datetime.now(UTC):%Y%m%d-%H%M%S}.tar.gz"
    with tempfile.TemporaryDirectory() as work:
        stage = Path(work)
        if url.get_backend_name() == "sqlite":
            saved = stage / "database.sqlite"
            with closing(sqlite3.connect(_sqlite_path(url))) as source, closing(sqlite3.connect(saved)) as out:
                source.backup(out)  # consistent even while the application writes
        else:
            _postgres(url, "pg_dump", "--no-owner", "--clean", "--if-exists", "--file", str(stage / "database.sql"))
        old = os.umask(0o077)
        try:
            with tarfile.open(target, "w:gz") as archive:
                for name in ("database.sqlite", "database.sql"):
                    if (stage / name).exists():
                        archive.add(stage / name, arcname=name)
                if settings.storage_dir.is_dir():
                    archive.add(settings.storage_dir, arcname="uploads")
                keys = settings.data_dir / "keys"
                if include_keys and keys.is_dir():
                    archive.add(keys, arcname="keys")
        finally:
            os.umask(old)
    return target


def restore(settings: Settings, archive_path: Path, replace: bool) -> list[str]:
    url = make_url(normalize_database_url(settings.database_url))
    done: list[str] = []
    with tempfile.TemporaryDirectory() as work:
        stage = Path(work)
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                path = Path(member.name)
                top = path.parts[0] if path.parts else ""
                if path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir()):
                    raise ConfigurationError(f"The archive holds an unsafe entry: {member.name}")
                if top not in ("database.sqlite", "database.sql", "uploads", "keys"):
                    raise ConfigurationError(f"This is not a JARVIS TRADER backup: it holds {member.name}.")
                archive.extract(member, stage, filter="data")
        if url.get_backend_name() == "sqlite":
            target = _sqlite_path(url)
            if target.exists() and not replace:
                raise ConfigurationError(f"{target} exists. Add --replace to overwrite it.")
            if not (stage / "database.sqlite").exists():
                raise ConfigurationError("The archive has no SQLite database.")
            target.parent.mkdir(parents=True, exist_ok=True)
            # SQLite's own copy, so that a write-ahead log next to the old file cannot be mixed into the new one.
            with closing(sqlite3.connect(stage / "database.sqlite")) as source, closing(sqlite3.connect(target)) as out:
                source.backup(out)
        else:
            if not replace:
                raise ConfigurationError("Restoring PostgreSQL replaces its tables. Add --replace to go ahead.")
            _postgres(url, "psql", "--set", "ON_ERROR_STOP=1", "--file", str(stage / "database.sql"))
        done.append("database")
        for name, destination in (("uploads", settings.storage_dir), ("keys", settings.data_dir / "keys")):
            if (stage / name).is_dir():
                shutil.copytree(stage / name, destination, dirs_exist_ok=True)
                done.append(name)
    return done


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Back up or restore JARVIS TRADER.")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("create")
    make.add_argument("--to", type=Path, default=Path("./backups"))
    make.add_argument("--include-keys", action="store_true")
    back = commands.add_parser("restore")
    back.add_argument("archive", type=Path)
    back.add_argument("--replace", action="store_true")
    args = parser.parse_args(argv)
    try:
        settings = Settings.from_env(environment())
        if args.command == "create":
            print(f"Backup written to {create(settings, args.to, args.include_keys)}")
        else:
            print(f"Restored: {', '.join(restore(settings, args.archive, args.replace))}.")
    except (JarvisError, OSError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        print(f"Not done: {getattr(exc, 'message', exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
