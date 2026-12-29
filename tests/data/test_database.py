"""Schema upgrades, transactions, and the audit chain, on SQLite and, where one is offered, PostgreSQL.

Set ``JARVIS_TEST_POSTGRES_URL`` to an empty server's URL to run the PostgreSQL half. Each test makes and drops its
own database there.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from core.configuration.settings import Settings
from infrastructure.database import migrate
from infrastructure.database.migrate import _config, current_revision, head_revision, upgrade_database
from infrastructure.database.models import Base
from infrastructure.database.session import DatabaseManager, _canonical_v1
from infrastructure.database.sqlite import migration_engine
from services.agents.platform import resources
from services.execution.paper import PaperTradingEngine
from tests.support.trading import USER, make_desk

POSTGRES = os.environ.get("JARVIS_TEST_POSTGRES_URL")
SECRET = "test-audit-secret-0123456789abcdef"


@pytest.fixture(params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)])
def url(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[str]:
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'test.db'}"
        return
    if not POSTGRES:
        pytest.skip("JARVIS_TEST_POSTGRES_URL is not set")
    name = f"jarvis_{uuid.uuid4().hex[:12]}"
    server = create_engine(POSTGRES, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
    try:
        yield make_url(POSTGRES).set(database=name).render_as_string(hide_password=False)
    finally:
        with server.connect() as connection:
            connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        server.dispose()


def _differences(url: str) -> list[object]:
    engine = migration_engine(url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            return list(compare_metadata(context, Base.metadata))
    finally:
        engine.dispose()


def _old_database(url: str) -> None:
    """A version 3 database with two users, an account, an order, and a short audit chain."""
    engine = migration_engine(url)
    with engine.begin() as c:
        command.upgrade(_config(c), "0001_initial_v3")
        for user in ("u1", "u2"):
            c.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active, created_at) "
                    "VALUES (:id, :mail, 'x', 'trader', true, CURRENT_TIMESTAMP)"
                ),
                {"id": user, "mail": f"{user}@example.test"},
            )
        c.execute(
            text(
                "INSERT INTO demo_accounts (id, user_id, currency, balance, equity, daily_realized_pnl, "
                "emergency_stop, updated_at) VALUES ('d1', 'u1', 'USD', 9500, 9500, 0, false, CURRENT_TIMESTAMP)"
            )
        )
        c.execute(
            text(
                "INSERT INTO demo_orders (id, user_id, account_id, idempotency_key, instrument, side, quantity_lots, "
                "requested_price, fill_price, spread_cost, slippage_cost, commission_cost, status, created_at) "
                "VALUES ('o1', 'u1', 'd1', 'k1', 'EURUSD', 'BUY', 0.1, 1.1, 1.1, 0, 0, 0, 'FILLED', CURRENT_TIMESTAMP)"
            )
        )
        previous = "0" * 64
        for i in range(3):
            digest = hashlib.sha256(_canonical_v1("OLD", "u1", {"i": i}, previous)).hexdigest()
            c.execute(
                text(
                    "INSERT INTO audit_logs (event_type, actor_id, payload_json, prev_hash, entry_hash, created_at) "
                    "VALUES ('OLD', 'u1', :body, :prev, :digest, CURRENT_TIMESTAMP)"
                ),
                {"body": f'{{"i": {i}}}', "prev": previous, "digest": digest},
            )
            previous = digest
    engine.dispose()


def test_a_new_database_matches_the_models(url: str) -> None:
    result = upgrade_database(url)
    assert result.action == "created" and result.to_revision == head_revision()
    assert _differences(url) == []
    assert upgrade_database(url).action == "unchanged"


def test_signs_in_the_name_of_a_folder_do_no_harm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "JARVIS 50%20 #1 & more (1)"
    shutil.copytree(migrate._MIGRATIONS, folder, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(migrate, "_MIGRATIONS", folder)
    settings = Settings.from_env({"JARVIS_DATA_DIR": str(folder), "JARVIS_ENV": "test"})
    url = settings.database_url
    _old_database(url)
    assert upgrade_database(url).action == "upgraded" and _differences(url) == []
    DatabaseManager(url, audit_secret=SECRET).engine.dispose()
    made = [p for p in tmp_path.rglob("*.db")]
    assert made == [folder / "jarvis.db"]
    assert resources(settings)["database_bytes"] == made[0].stat().st_size


def test_an_old_database_is_upgraded_without_losing_anything(url: str) -> None:
    _old_database(url)
    assert upgrade_database(url).action == "upgraded"
    assert current_revision(url) == head_revision()
    assert _differences(url) == []
    db = DatabaseManager(url, audit_secret=SECRET)
    try:
        with db.session() as s:
            db.append_audit_event(s, "NEW", "u1", {"a": 1})
        with db.read_session() as s:
            check = db.verify_audit(s)
            assert check.valid and check.entries == 4 and check.unsigned_entries == 3
            ledger = s.execute(text("SELECT kind, amount, balance_after FROM account_ledger")).all()
            assert [tuple(r) for r in ledger] == [("opening_balance", 9500.0, 9500.0)]
            order = s.execute(text("SELECT price_source, data_class, initial_quantity FROM demo_orders")).one()
            # The old release priced everything with a formula, so its trades are labelled as simulated.
            assert tuple(order) == ("legacy_synthetic_feed", "simulated", 0.1)
    finally:
        db.dispose()


def test_an_order_key_is_unique_per_user_only(url: str) -> None:
    _old_database(url)
    upgrade_database(url)
    db = DatabaseManager(url, audit_secret=SECRET)
    insert = text(
        "INSERT INTO demo_orders (id, user_id, account_id, idempotency_key, instrument, side, quantity_lots, "
        "requested_price, spread_cost, slippage_cost, commission_cost, status, created_at) VALUES "
        "(:id, :user, :account, 'k1', 'EURUSD', 'BUY', 1, 1, 0, 0, 0, 'FILLED', CURRENT_TIMESTAMP)"
    )
    try:
        with db.session() as s:
            s.execute(
                text(
                    "INSERT INTO demo_accounts (id, user_id, currency, balance, equity, daily_realized_pnl, "
                    "emergency_stop, updated_at) VALUES ('d2', 'u2', 'USD', 1, 1, 0, false, CURRENT_TIMESTAMP)"
                )
            )
            s.execute(insert, {"id": "o2", "user": "u2", "account": "d2"})
        with pytest.raises(IntegrityError), db.session() as s:
            s.execute(insert, {"id": "o3", "user": "u2", "account": "d2"})
    finally:
        db.dispose()


def test_downgrade_restores_the_old_schema(url: str) -> None:
    _old_database(url)
    upgrade_database(url)
    engine = migration_engine(url)
    with engine.begin() as c:
        command.downgrade(_config(c), "0001_initial_v3")
    with engine.connect() as c:
        kept = c.execute(text("SELECT balance FROM demo_accounts")).scalar_one()
        assert kept == 9500.0
    engine.dispose()
    assert upgrade_database(url).action == "upgraded"
    assert _differences(url) == []


def test_several_servers_starting_together_upgrade_once(url: str) -> None:
    actions: list[str] = []
    errors: list[Exception] = []

    def start() -> None:
        try:
            actions.append(upgrade_database(url).action)
        except Exception as exc:  # noqa: BLE001 - asserted on below
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert sorted(actions) == ["created"] + ["unchanged"] * 4


def test_a_start_waits_while_another_process_holds_the_new_database(tmp_path: Path) -> None:
    """SQLite ignores its busy timeout for the switch to write-ahead logging, so two starts could collide."""
    path = tmp_path / "new.db"
    other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    release = threading.Timer(0.5, other.execute, args=("COMMIT",))
    release.start()
    try:
        assert upgrade_database(f"sqlite:///{path}").action == "created"
    finally:
        release.join()
        other.close()


def test_parallel_writers_keep_one_audit_chain(url: str) -> None:
    """The old release could write two entries that both followed the same one."""
    upgrade_database(url)
    db = DatabaseManager(url, audit_secret=SECRET)
    errors: list[Exception] = []

    def write(worker: int) -> None:
        try:
            for i in range(10):
                with db.session() as s:
                    db.append_audit_event(s, "PARALLEL", f"w{worker}", {"i": i})
        except Exception as exc:  # noqa: BLE001 - asserted on below
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(w,)) for w in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    with db.read_session() as s:
        check = db.verify_audit(s)
    assert check.valid and check.entries == 60
    db.dispose()


@pytest.mark.parametrize("column", ["payload_json", "created_at", "actor_id"])
def test_editing_an_audit_entry_is_detected(url: str, column: str) -> None:
    upgrade_database(url)
    db = DatabaseManager(url, audit_secret=SECRET)
    values = {"payload_json": "'{\"i\": 99}'", "created_at": "'2020-01-01 00:00:00'", "actor_id": "'someone_else'"}
    with db.session() as s:
        ids = [db.append_audit_event(s, "E", "u1", {"i": i}).id for i in range(5)]
    with db.session() as s:
        s.execute(text(f"UPDATE audit_logs SET {column} = {values[column]} WHERE id = {ids[2]}"))
    with db.read_session() as s:
        check = db.verify_audit(s)
    assert not check.valid and check.first_bad_id == ids[2]
    db.dispose()


def test_rebuilding_the_chain_without_the_secret_is_detected(url: str) -> None:
    upgrade_database(url)
    honest = DatabaseManager(url, audit_secret=SECRET)
    with honest.session() as s:
        honest.append_audit_event(s, "E", "u1", {"i": 1})
    honest.dispose()
    forger = DatabaseManager(url, audit_secret="a-guess-at-the-secret-0123456789")
    with forger.session() as s:
        forger.append_audit_event(s, "E", "u1", {"i": 2})
    forger.dispose()
    db = DatabaseManager(url, audit_secret=SECRET)
    with db.read_session() as s:
        check = db.verify_audit(s)
    assert check.foreign_key_entries == 1
    # Claiming to be signed with the right key does not help either.
    with db.session() as s:
        s.execute(text("UPDATE audit_logs SET key_id = (SELECT key_id FROM audit_logs ORDER BY id LIMIT 1)"))
    with db.read_session() as s:
        assert not db.verify_audit(s).valid
    db.dispose()


def test_a_failed_transaction_leaves_nothing_behind(url: str) -> None:
    upgrade_database(url)
    db = DatabaseManager(url, audit_secret=SECRET)
    with pytest.raises(RuntimeError), db.session() as s:
        db.append_audit_event(s, "E", "u1", {})
        raise RuntimeError("boom")
    with db.read_session() as s:
        assert db.verify_audit(s).entries == 0
    db.dispose()


def test_paper_trading_under_parallel_requests(url: str) -> None:
    """Two first requests at once share one account, and copies of one order become one position."""
    upgrade_database(url)
    db = DatabaseManager(url, audit_secret=SECRET)
    desk = make_desk(db=db)
    desk.history("RELIANCE.NS", 1000.0)
    desk.price("RELIANCE.NS", 1000.0, 1000.1)
    engine: PaperTradingEngine = desk.engine
    order = desk.order("RELIANCE.NS", 10, 950.0)
    seen: list[str] = []
    errors: list[Exception] = []

    def send() -> None:
        try:
            seen.append(engine.submit_order(USER, order).order["order_id"])
        except Exception as exc:  # noqa: BLE001 - asserted on below
            errors.append(exc)

    threads = [threading.Thread(target=send) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(seen) == 6 and len(set(seen)) == 1
    assert engine.reports.reconcile(USER)["reconciled"]
    db.dispose()
