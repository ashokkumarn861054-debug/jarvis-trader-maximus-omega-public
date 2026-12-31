"""What the person who runs the server is told to look at, and the backup that is made every day."""

from __future__ import annotations

import re
import sqlite3
import sys
import tarfile
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command

from core.exceptions import ConfigurationError
from infrastructure import backup as backups
from infrastructure.backup import DailyBackup, create, restore
from infrastructure.database.migrate import _config
from infrastructure.database.sqlite import migration_engine
from services.monitoring import machine
from services.monitoring.attention import ACT, KINDS, Facts, findings
from tests.support.server import running_server, test_settings

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
CALM = Facts(now=NOW)
RUNBOOK = Path(__file__).resolve().parents[2] / "docs/OPERATIONS.md"


def source(status: str, detail: str = "It did not answer.") -> dict[str, Any]:
    return {"title": "Upstox", "status": status, "detail": detail}


def job(name: str = "alerts", status: str = "ok", minutes_ago: float = 0.0) -> dict[str, Any]:
    started = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    return {"name": name, "last_status": status, "last_detail": "No space.", "last_started_at": started}


CASES: list[tuple[str, dict[str, Any]]] = [
    ("audit_changed", {"audit_valid": False}),
    ("worker_stopped", {"worker": "stopped"}),
    ("job_failing", {"jobs": [job(status="failed")]}),
    ("job_late", {"jobs": [job(minutes_ago=30)], "rhythm": {"alerts": 15.0}}),
    ("no_prices", {"sources": [source("failing"), source("paused"), source("not_configured")]}),
    ("source_failing", {"sources": [source("failing"), source("connected")]}),
    ("prices_set_aside", {"set_aside_today": 20}),
    ("model_failing", {"models": [source("paused")]}),
    ("ai_budget", {"ai_budget_usd": 2.0, "ai_spent_usd": 1.6}),
    ("agents_waiting", {"agent_queues": {"heavy": {"workers": 2, "waiting": 9}}}),
    ("agents_failing", {"agent_runs": (12, 4)}),
    ("broker_differs", {"accounts": [("upstox", True, NOW)]}),
    ("broker_silent", {"accounts": [("upstox", False, NOW - timedelta(minutes=21))]}),
    ("order_uncertain", {"uncertain_orders": 1}),
    ("stop_active", {"stops": 1}),
    ("disk_low", {"machine": {"disk_free_bytes": 900_000_000, "disk_total_bytes": 500_000_000_000}}),
    ("memory_low", {"machine": {"memory_available_bytes": 200_000_000, "memory_total_bytes": 4_000_000_000}}),
    ("processor_busy", {"machine": {"cpu_busy": 0.97}}),
    ("processor_busy", {"machine": {"load_1m": 9.0, "cpu_count": 4}}),
    ("database_slow", {"database_ms": 400.0}),
    ("no_backup", {"backup_is_on": True, "first_account_at": NOW - timedelta(days=9)}),
    ("news_failing", {"news": [{"title": "RBI", "in_use": True, "failures": 3, "error": "Status 500."}]}),
    ("calendar_ends", {"calendar": [{"title": "RBI", "ends_soon": True, "known_until": "2027-02-05"}]}),
]


def test_a_calm_server_needs_nothing() -> None:
    calm = replace(
        CALM, jobs=[job()], rhythm={"alerts": 15.0}, sources=[source("connected"), source("not_configured")],
        accounts=[("upstox", False, NOW)], agent_runs=(40, 2), ai_budget_usd=2.0, ai_spent_usd=0.4,
        machine={"disk_free_bytes": 80_000_000_000, "disk_total_bytes": 500_000_000_000, "cpu_busy": 0.3,
                 "memory_available_bytes": 3_000_000_000, "memory_total_bytes": 8_000_000_000, "cpu_count": 4},
        backup_is_on=True, newest_backup=NOW - timedelta(hours=20), first_account_at=NOW - timedelta(days=90),
    )  # fmt: skip
    assert findings(calm) == []
    # A new installation is not told on its first day that it has no backup.
    assert findings(replace(CALM, backup_is_on=True, first_account_at=NOW - timedelta(hours=5))) == []


@pytest.mark.parametrize(("kind", "facts"), CASES)
def test_each_kind_of_trouble_is_named_with_what_to_do(kind: str, facts: dict[str, Any]) -> None:
    (found,) = findings(replace(CALM, **facts))
    assert found["id"] == kind and found["detail"] and found["action"] == KINDS[kind].action


def test_every_kind_is_tested_and_has_a_chapter_in_the_runbook() -> None:
    assert {kind for kind, _ in CASES} == set(KINDS)
    chapters = set(re.findall(r"^### (.+)$", RUNBOOK.read_text(encoding="utf-8"), re.M))
    assert {k.title for k in KINDS.values()} <= chapters


def test_the_serious_things_come_first() -> None:
    both = replace(CALM, database_ms=900.0, uncertain_orders=2, stops=1)
    assert [f["level"] for f in findings(both)] == [ACT, "watch", "watch"]


def test_administrators_are_told_once_a_day(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        owner, guest = server.person("owner"), server.person("guest", role="trader")
        attention = server.container.attention
        assert attention.tell() == "nothing serious"
        attention._parts = replace(attention._parts, audit_valid=lambda: False)
        assert attention.tell() == "1 serious findings, 1 notifications sent"
        assert attention.tell() == "1 serious findings, 0 notifications sent"
        assert [n["title"] for n in owner.get("/notifications").json()] == [KINDS["audit_changed"].title]
        assert guest.get("/notifications").json() == []
        assert owner.get("/system/attention").json()["findings"][0]["id"] == "audit_changed"
        assert guest.get("/system/status").json()["needs_action"] == 1


def test_the_system_page_shows_a_stop_from_a_moment_ago(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        owner = server.person("owner")
        for expected in (False, True):
            found = owner.get("/system/attention").json()["findings"]
            assert any(f["id"] == "stop_active" for f in found) is expected
            assert owner.post("/emergency-stops", {"scope": "all"}).status_code == 200


# The daily backup --------------------------------------------------------------------------------------------


def test_a_backup_is_made_every_day_without_the_keys_and_brings_everything_back(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        server.person("owner")
        daily = server.container.backup
        assert daily.newest() is None
        for _ in range(10):
            daily.run()
            server.clock.advance(hours=24)
        described = daily.describe()
        assert described["is_on"] and len(described["files"]) == described["kept"] == 7
        archive = daily.folder / described["files"][0]["name"]
        settings = server.container.settings
    with tarfile.open(archive) as held:
        assert "database.sqlite" in held.getnames() and not any("key" in n for n in held.getnames())
    database = Path(settings.database_url.removeprefix("sqlite:///"))
    database.write_bytes(b"this is not a database any more")
    database.unlink()
    assert restore(settings, archive, replace=True) == ["database", "uploads"]
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT count(*) FROM users").fetchone()[0] == 1


def test_a_damaged_database_is_not_backed_up_as_if_it_were_good(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = test_settings(tmp_path)
    database = Path(settings.database_url.removeprefix("sqlite:///"))
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE t (x)")
    monkeypatch.setattr(backups, "_is_intact", lambda _: False)
    with pytest.raises(ConfigurationError, match="damaged"):
        create(settings, tmp_path / "out", include_keys=False)
    assert list((tmp_path / "out").iterdir()) == []


def test_a_full_disk_is_not_filled_by_backups(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with running_server(tmp_path) as server:
        usage = type("Usage", (), {"free": 500_000_000, "total": 10**12, "used": 0})()
        monkeypatch.setattr(backups.shutil, "disk_usage", lambda _: usage)
        with pytest.raises(ConfigurationError, match="too full"):
            server.container.backup.run()


def test_no_backup_is_made_when_it_is_switched_off(tmp_path: Path) -> None:
    daily = DailyBackup(test_settings(tmp_path, backups_kept=0), lambda: NOW)
    assert not daily.is_possible and daily.run() == "switched off" and not daily.folder.exists()


def test_the_database_is_copied_before_its_tables_change(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        server.person("owner")
        settings = server.container.settings
        assert not list(server.container.backup.folder.glob("apex-before-*"))
    engine = migration_engine(settings.database_url)
    with engine.begin() as connection:
        command.downgrade(_config(connection), "0005_listings_and_quality")
    engine.dispose()
    with running_server(tmp_path) as server:
        (copy,) = server.container.backup.folder.glob("apex-before-*")
        assert copy.name == "apex-before-0006_news_sources.tar.gz"
        assert server.container.db.ping()


def test_an_administrator_makes_a_backup_with_a_button_and_nobody_else_can(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with running_server(tmp_path) as server:
        chief, trader = server.person("chief"), server.person("trader", role="trader")
        assert trader.post("/system/backup").status_code == 403
        assert server.container.backup.newest() is None
        made = chief.post("/system/backup")
        assert made.status_code == 200, made.text
        view = chief.get("/system/attention").json()["backups"]
        assert [f["name"] for f in view["files"]] == [made.json()["file"]]
        assert "BACKUP_MADE" in [e["event_type"] for e in chief.get("/audit/logs").json()]

        def no_space() -> Path:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(server.container.backup, "make", no_space)
        full = chief.post("/system/backup")
        assert full.status_code == 409 and "No space left on device" in full.text


def test_the_processor_is_measured_between_two_questions_and_never_over_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readings, clock = iter([(1000, 900), (1100, 910), (1200, 1010)]), {"now": 10.0}
    monkeypatch.setattr(
        machine, "_windows_ticks" if sys.platform == "win32" else "_linux_ticks", lambda: next(readings)
    )
    processor = machine._Processor(lambda: clock["now"])
    assert processor.busy() == pytest.approx(0.1)  # Since the computer was started.
    assert processor.busy() == pytest.approx(0.1)  # In the same moment there is nothing to measure.
    clock["now"] += 30
    assert processor.busy() == pytest.approx(0.9)
    clock["now"] += 30
    assert processor.busy() == 0.0
