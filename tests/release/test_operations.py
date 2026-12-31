"""The command-line tools an operator uses: migrate, accounts, backup and restore, and the worker."""

from __future__ import annotations

import hashlib
import os
import socket
import sqlite3
import subprocess
import sys
import tarfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command

from core.exceptions import ConfigurationError
from core.security.crypto import generate_ed25519_keypair, verify_ed25519
from infrastructure.backup import DailyBackup, restore
from infrastructure.database.migrate import _config, head_revision, upgrade_database
from infrastructure.database.sqlite import migration_engine
from scripts import backup as backup_tool
from tests.support.server import test_settings

ROOT = Path(__file__).resolve().parents[2]


def tool(tmp_path: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("APEX_")}
    with socket.socket() as probe:  # Another APEX-QUANTUM may be running on this computer, at the usual port.
        probe.bind(("127.0.0.1", 0))
        unused = str(probe.getsockname()[1])
    base.update(
        APEX_DATA_DIR=str(tmp_path / "data"), APEX_DATABASE_URL=f"sqlite:///{tmp_path}/data/app.db",
        APEX_PORT=unused, PYTHONPATH=str(ROOT), **env,
    )  # fmt: skip
    return subprocess.run(
        [sys.executable, "-m", *args], cwd=ROOT, env=base, capture_output=True, text=True, timeout=120, check=False
    )


def test_migrate_then_manage_accounts(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    first = tool(tmp_path, "scripts.migrate")
    assert first.returncode == 0, first.stderr
    assert "created" in first.stdout
    assert "unchanged" in tool(tmp_path, "scripts.migrate").stdout
    made = tool(tmp_path, "scripts.manage_users", "create", "a@example.test", APEX_NEW_PASSWORD="long enough words 7")
    assert made.returncode == 0, made.stderr
    assert "a@example.test as admin" in made.stdout
    assert "a@example.test  admin" in tool(tmp_path, "scripts.manage_users", "list").stdout
    refused = tool(tmp_path, "scripts.manage_users", "set-role", "a@example.test", "viewer")
    assert refused.returncode == 1 and "only administrator" in refused.stderr
    weak = tool(tmp_path, "scripts.manage_users", "create", "b@example.test", APEX_NEW_PASSWORD="short")
    assert weak.returncode == 1


def test_a_lost_authenticator_can_be_removed_at_the_command_line(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    created = tool(
        tmp_path, "scripts.manage_users", "create", "a@example.test", APEX_NEW_PASSWORD="long enough words 7"
    )
    assert created.returncode == 0, created.stderr
    none = tool(tmp_path, "scripts.manage_users", "clear-authenticator", "a@example.test")
    assert none.returncode == 0 and "has no authenticator" in none.stdout
    now = "2026-12-29 10:00:00.000000"
    with closing(sqlite3.connect(tmp_path / "data" / "app.db")) as db, db:
        db.execute(
            "INSERT INTO second_factors (user_id, secret_blob, confirmed_at, last_step, created_at) "
            "SELECT id, ?, ?, 0, ? FROM users", (b"sealed", now, now),
        )  # fmt: skip
    gone = tool(tmp_path, "scripts.manage_users", "clear-authenticator", "a@example.test")
    assert gone.returncode == 0 and "Real orders are blocked" in gone.stdout, gone.stderr
    with closing(sqlite3.connect(tmp_path / "data" / "app.db")) as db:
        assert db.execute("SELECT count(*) FROM second_factors").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM audit_logs WHERE event_type = 'SECOND_FACTOR_OFF'").fetchone() == (1,)


def test_backup_restores_the_database_and_pictures(tmp_path: Path) -> None:
    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    (data / "uploads" / "one.png.enc").write_bytes(b"sealed")
    assert tool(tmp_path, "scripts.manage_users", "create", "a@example.test",
                APEX_NEW_PASSWORD="long enough words 7").returncode == 0  # fmt: skip
    made = tool(tmp_path, "scripts.backup", "create", "--to", str(tmp_path / "backups"))
    assert made.returncode == 0, made.stderr
    archive = next((tmp_path / "backups").glob("*.tar.gz"))
    with tarfile.open(archive) as content:
        assert "keys" not in " ".join(content.getnames())
    with closing(sqlite3.connect(data / "app.db")) as db, db:
        db.execute("DELETE FROM users")
    (data / "uploads" / "one.png.enc").unlink()
    assert tool(tmp_path, "scripts.backup", "restore", str(archive)).returncode == 1  # needs --replace
    back = tool(tmp_path, "scripts.backup", "restore", str(archive), "--replace")
    assert back.returncode == 0, back.stderr
    with closing(sqlite3.connect(data / "app.db")) as db:
        assert db.execute("SELECT email FROM users").fetchall() == [("a@example.test",)]
    assert (data / "uploads" / "one.png.enc").read_bytes() == b"sealed"


def test_a_person_chooses_a_backup_from_a_list_and_what_it_replaces_is_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = test_settings(tmp_path)
    monkeypatch.setattr(backup_tool, "who_answers", lambda *_: "apex")
    with pytest.raises(ConfigurationError, match="Close its window first"):
        backup_tool.choose(settings, lambda _: pytest.fail("the server runs"))
    monkeypatch.setattr(backup_tool, "who_answers", lambda *_: "nobody")
    assert backup_tool.choose(settings, lambda _: "1") == 1  # There is none yet.
    upgrade_database(settings.database_url)
    file = Path(settings.database_url.removeprefix("sqlite:///"))

    def write(name: str) -> None:
        with closing(sqlite3.connect(file)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS mark (name)")
            db.execute("DELETE FROM mark")
            db.execute("INSERT INTO mark VALUES (?)", (name,))

    def read() -> str:
        with closing(sqlite3.connect(file)) as db:
            return str(db.execute("SELECT name FROM mark").fetchone()[0])

    write("as it was")
    daily = DailyBackup(settings, lambda: datetime.now(UTC))
    daily.run()
    write("after the mistake")
    capsys.readouterr()
    for replies in (["", ""], ["7", ""], ["1", "yes"]):
        answers = iter(replies)
        assert backup_tool.choose(settings, lambda _, answers=answers: next(answers)) == 0
        assert "Nothing was changed." in capsys.readouterr().out and read() == "after the mistake"
    answers = iter(["1", "YES"])
    assert backup_tool.choose(settings, lambda _: next(answers)) == 0
    assert "Restored: database" in capsys.readouterr().out and read() == "as it was"
    (kept,) = daily.folder.glob("apex-replaced-*.tar.gz")
    restore(settings, kept, replace=True)
    assert read() == "after the mistake"
    # A damaged database does not stand in the way of its own rescue.
    file.write_bytes(b"not a database")
    listed = sorted(daily.folder.glob("apex-*.tar.gz"), key=lambda f: f.stat().st_mtime, reverse=True)
    number = [f.name.startswith("apex-daily") for f in listed].index(True) + 1
    answers = iter([str(number), "YES"])
    assert backup_tool.choose(settings, lambda _: next(answers)) == 0
    assert "damaged, so no copy of it is kept" in capsys.readouterr().out and read() == "as it was"


def test_the_migrate_command_copies_the_database_first(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    assert tool(tmp_path, "scripts.migrate").returncode == 0
    assert not (data / "backups").exists()  # Nothing was there to copy.
    engine = migration_engine(f"sqlite:///{data}/app.db")
    with engine.begin() as connection:
        command.downgrade(_config(connection), "0005_listings_and_quality")
    engine.dispose()
    done = tool(tmp_path, "scripts.migrate")
    assert done.returncode == 0 and "was copied to" in done.stdout, done.stderr
    assert [f.name for f in (data / "backups").iterdir()] == [f"apex-before-{head_revision()}.tar.gz"]


@pytest.mark.parametrize("name", ["../escape", "etc/passwd"])
def test_a_foreign_archive_is_refused(tmp_path: Path, name: str) -> None:
    (tmp_path / "data").mkdir()
    source = tmp_path / "file"
    source.write_text("x")
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as out:
        out.add(source, arcname=name)
    done = tool(tmp_path, "scripts.backup", "restore", str(archive), "--replace")
    assert done.returncode == 1
    assert not (tmp_path / "escape").exists()


def test_the_worker_runs_its_jobs_once(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    done = tool(tmp_path, "apps.worker.main", "--once")
    assert done.returncode == 0, done.stderr
    assert "paper_orders" in done.stdout or "audit" in done.stdout


def test_release_checksums_are_signed_with_the_operators_key(tmp_path: Path) -> None:
    private, public = generate_ed25519_keypair()
    (tmp_path / "key.pem").write_bytes(private)
    (tmp_path / "app.bin").write_bytes(b"release bytes")
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "scripts" / "build_release.py"), str(tmp_path / "out"), str(tmp_path / "app.bin")],
        env={**os.environ, "APEX_RELEASE_KEY": str(tmp_path / "key.pem")},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    listed = (tmp_path / "out" / "SHA256SUMS.txt").read_bytes()
    assert listed.decode().startswith(hashlib.sha256(b"release bytes").hexdigest())
    assert (tmp_path / "out" / "release_ed25519_public.pem").read_bytes() == public
    assert verify_ed25519(listed, (tmp_path / "out" / "SHA256SUMS.txt.sig").read_bytes(), public)
