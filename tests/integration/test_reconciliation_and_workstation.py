"""Reconciliation, 9-tab workstation UI-to-API contract, database backup/restore, and security scan tests."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.security.crypto import sha256_file
from scripts.security_scan import scan_repository


def test_paper_account_and_order_reconciliation(tmp_path: Path) -> None:
    """Verify exact accounting reconciliation across reset -> buy -> partial close -> full close."""
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'recon.db'}",
        storage_dir=tmp_path / "uploads",
        rate_limit_per_minute=500,
    )
    client = TestClient(create_app(cfg))
    tok = client.post(
        "/api/v1/auth/register", json={"email": "recon@example.com", "password": "ReconPassword#33"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    start_bal = 20000.0
    assert (
        client.post("/api/v1/demo/account/reset", headers=headers, json={"starting_balance": start_bal}).status_code
        == 200
    )

    q = client.get("/api/v1/markets/quote/EURUSD").json()
    ord_resp = client.post(
        "/api/v1/demo/orders",
        headers=headers,
        json={
            "instrument": "EURUSD",
            "side": "BUY",
            "quantity_lots": 0.20,
            "stop_loss": round(q["ask"] - 0.0020, 5),
            "idempotency_key": "recon_order_1",
        },
    ).json()
    oid = ord_resp["order_id"]
    open_comm = ord_resp["commission_cost"]

    pc = client.post(f"/api/v1/demo/orders/{oid}/partial-close", headers=headers, json={"close_lots": 0.10}).json()
    cl = client.post(f"/api/v1/demo/orders/{oid}/close", headers=headers).json()
    port = client.get("/api/v1/demo/portfolio", headers=headers).json()

    # Exact accounting identity: final_balance == start_bal - open_comm + total_realized_pnl
    expected_balance = round(start_bal - open_comm + cl["realized_pnl"], 2)
    assert port["balance"] == expected_balance
    assert port["total_realized_pnl"] == cl["realized_pnl"]
    assert pc["remaining_lots"] == 0.10


def test_all_nine_workstation_tabs_and_api_routes_wired() -> None:
    """Verify all 9 UI tabs exist and every fetch('/api/v1/...') route maps to a real FastAPI route."""
    html_path = Path("apps/web/index.html")
    html = html_path.read_text(encoding="utf-8")

    expected_tabs = [
        "tab-screenshot",
        "tab-intelligence",
        "tab-agents",
        "tab-news",
        "tab-demo",
        "tab-research",
        "tab-monitoring",
        "tab-system",
        "tab-auth",
    ]
    for tab_id in expected_tabs:
        assert f'id="{tab_id}"' in html, f"Missing workstation tab: {tab_id}"

    app = create_app(Settings(env="test", database_url="sqlite:///:memory:"))
    registered_paths = {getattr(route, "path", "") for route in app.routes}

    # Verify static /api/v1/... paths referenced in UI JS exist in FastAPI router
    static_calls = re.findall(r"fetch\('(/api/v1/[a-z0-9/_-]+)'", html)
    assert len(static_calls) >= 15
    for path in static_calls:
        if path.endswith("/"):
            continue
        assert path in registered_paths, f"UI calls unregistered API route: {path}"


def test_database_backup_checksum_and_restore(tmp_path: Path) -> None:
    db_file = tmp_path / "primary.db"
    backup_file = tmp_path / "backup.db"
    restored_file = tmp_path / "restored.db"

    cfg = Settings(env="test", database_url=f"sqlite:///{db_file}", storage_dir=tmp_path / "up")
    client = TestClient(create_app(cfg))
    assert (
        client.post(
            "/api/v1/auth/register", json={"email": "bak@example.com", "password": "BackupPassword#33"}
        ).status_code
        == 200
    )

    shutil.copy2(db_file, backup_file)
    bak_hash = sha256_file(backup_file)
    shutil.copy2(backup_file, restored_file)
    assert sha256_file(restored_file) == bak_hash

    restored_client = TestClient(
        create_app(Settings(env="test", database_url=f"sqlite:///{restored_file}", storage_dir=tmp_path / "up"))
    )
    login = restored_client.post(
        "/api/v1/auth/login", json={"email": "bak@example.com", "password": "BackupPassword#33"}
    )
    assert login.status_code == 200


def test_secret_scanner_clean() -> None:
    assert scan_repository(Path(".")) == []
