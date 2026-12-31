"""Backups of the database, the uploaded pictures, and optionally the keys, and the way back.

``python -m scripts.backup`` uses this by hand. The server also makes one backup a day by itself (``DailyBackup``) when
the database is a file. That one lies on the same disk: it helps after a mistake or a damaged file, and not when the
disk or the computer is lost. It never holds the keys, and its log says so.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess  # nosec B404
import tarfile
import tempfile
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.engine import URL, make_url

from core.configuration.settings import Settings, normalize_database_url
from core.exceptions import ConfigurationError

_DAILY = "apex-daily-"
_BEFORE = "apex-before-"
#: This much has to stay free on the disk after a backup, so that a backup never fills it.
_SPARE_BYTES = 1_000_000_000


def _sqlite_path(url: URL) -> Path:
    if not url.database or url.database == ":memory:":
        raise ConfigurationError("The database is in memory, so there is nothing to back up.")
    return Path(url.database)


def _postgres(url: URL, program: str, *args: str) -> None:
    if shutil.which(program) is None:
        raise ConfigurationError(f"{program} is not installed. Install the PostgreSQL client tools.")
    env = {**os.environ, "PGPASSWORD": url.password or ""}
    where = ["--host", url.host or "localhost", "--port", str(url.port or 5432), "--username", url.username or "apex"]
    # Fixed program, no shell.
    subprocess.run([program, *where, "--dbname", url.database or "apex", *args], env=env, check=True)  # noqa: S603  # nosec B603


def _is_intact(database: Path) -> bool:
    try:
        with closing(sqlite3.connect(database)) as db:
            return bool(db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok")
    except sqlite3.DatabaseError:
        return False


def create(settings: Settings, folder: Path, include_keys: bool, *, name: str | None = None) -> Path:
    """Write one archive. A copy of the database that is not intact is refused, so that no bad backup looks good."""
    url = make_url(normalize_database_url(settings.database_url))
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{name or f'apex-backup-{datetime.now(UTC):%Y%m%d-%H%M%S}'}.tar.gz"
    with tempfile.TemporaryDirectory() as work:
        stage = Path(work)
        if url.get_backend_name() == "sqlite":
            saved = stage / "database.sqlite"
            try:
                with closing(sqlite3.connect(_sqlite_path(url))) as source, closing(sqlite3.connect(saved)) as out:
                    source.backup(out)  # consistent even while the application writes
                intact = _is_intact(saved)
            except sqlite3.OperationalError:
                raise  # Locked, or not to be opened. That says nothing about its content.
            except sqlite3.DatabaseError:
                intact = False
            if not intact:
                raise ConfigurationError("The database is damaged, so no backup was written. Restore an older one.")
        else:
            _postgres(url, "pg_dump", "--no-owner", "--clean", "--if-exists", "--file", str(stage / "database.sql"))
        old = os.umask(0o077)
        # Written under another name first, so that a half-written archive is never taken for a backup.
        unfinished = target.with_suffix(".part")
        try:
            with tarfile.open(unfinished, "w:gz", compresslevel=6) as archive:
                for part in ("database.sqlite", "database.sql"):
                    if (stage / part).exists():
                        archive.add(stage / part, arcname=part)
                if settings.storage_dir.is_dir():
                    archive.add(settings.storage_dir, arcname="uploads")
                keys = settings.data_dir / "keys"
                if include_keys and keys.is_dir():
                    archive.add(keys, arcname="keys")
            unfinished.replace(target)
        finally:
            os.umask(old)
            unfinished.unlink(missing_ok=True)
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
                    raise ConfigurationError(f"This is not an APEX-QUANTUM backup: it holds {member.name}.")
                archive.extract(member, stage, filter="data")
        if url.get_backend_name() == "sqlite":
            target = _sqlite_path(url)
            if target.exists() and not replace:
                raise ConfigurationError(f"{target} exists. Add --replace to overwrite it.")
            if not (stage / "database.sqlite").exists():
                raise ConfigurationError("The archive has no SQLite database.")
            target.parent.mkdir(parents=True, exist_ok=True)
            # Beside the old file first, which may be damaged. Then the old one goes, with the write-ahead log that
            # belongs to it, and the new one takes its place in one step.
            fresh = target.with_name(f"{target.name}.restored")
            fresh.unlink(missing_ok=True)
            with closing(sqlite3.connect(stage / "database.sqlite")) as source, closing(sqlite3.connect(fresh)) as out:
                source.backup(out)
            for ending in ("-wal", "-shm", "-journal"):
                target.with_name(target.name + ending).unlink(missing_ok=True)
            fresh.replace(target)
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


class DailyBackup:
    """One backup a day beside the data, and the newest few of them."""

    def __init__(self, settings: Settings, clock: Callable[[], datetime]) -> None:
        self._settings, self._clock = settings, clock
        self.folder = settings.data_dir / "backups"

    @property
    def is_possible(self) -> bool:
        """Only a database in a file. A PostgreSQL server has its own tools and its own operator."""
        url = make_url(normalize_database_url(self._settings.database_url))
        return self._settings.backups_kept > 0 and url.get_backend_name() == "sqlite" and url.database not in (
            None, "", ":memory:"
        )  # fmt: skip

    @property
    def has_data(self) -> bool:
        if not self.is_possible:
            return False
        file = _sqlite_path(make_url(normalize_database_url(self._settings.database_url)))
        return file.is_file() and file.stat().st_size > 0

    def before(self, revision: str) -> Path:
        """A copy from just before the tables change. The newest three of them are kept."""
        try:
            made = create(self._settings, self.folder, False, name=f"{_BEFORE}{revision}")
        except OSError as exc:
            raise ConfigurationError(
                f"The database could not be copied before its upgrade ({type(exc).__name__}). Free some disk space "
                "and start again."
            ) from exc
        for file in sorted(self.folder.glob(f"{_BEFORE}*.tar.gz"))[:-3]:
            file.unlink(missing_ok=True)
        return made

    def _files(self) -> list[Path]:
        return sorted(self.folder.glob(f"{_DAILY}*.tar.gz")) if self.folder.is_dir() else []

    def make(self) -> Path:
        """Today's backup. A second one on the same day replaces the first."""
        if not self.is_possible:
            raise ConfigurationError("Backups are switched off, or the database is not a file.")
        source = _sqlite_path(make_url(normalize_database_url(self._settings.database_url)))
        size = source.stat().st_size + sum(f.stat().st_size for f in self._settings.storage_dir.glob("*"))
        self.folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.folder).free < 2 * size + _SPARE_BYTES:
            raise ConfigurationError("The disk is too full for a backup.")
        return create(self._settings, self.folder, False, name=f"{_DAILY}{self._clock():%Y%m%d}")

    def run(self) -> str:
        if not self.is_possible:
            return "switched off"
        made = self.make()
        old = self._files()[: -self._settings.backups_kept]
        for file in old:
            file.unlink(missing_ok=True)
        return f"{made.name} written, {len(old)} older ones removed"

    def newest(self) -> datetime | None:
        files = self._files()
        return datetime.fromtimestamp(files[-1].stat().st_mtime, UTC) if files else None

    def describe(self) -> dict[str, Any]:
        files = self._files()
        return {
            "is_on": self.is_possible,
            "kept": self._settings.backups_kept,
            "folder": str(self.folder),
            "files": [
                {
                    "name": f.name,
                    "bytes": f.stat().st_size,
                    "made_at": datetime.fromtimestamp(f.stat().st_mtime, UTC).isoformat(timespec="seconds"),
                }
                for f in reversed(files)
            ],
        }
