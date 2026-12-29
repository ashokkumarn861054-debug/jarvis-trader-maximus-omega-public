"""One person's whole visit, from sign-up to deleting the account, through the public routes only."""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image

import apps.api.main as main
from tests.support.server import PASSWORD, SHARE, running_server


def test_from_sign_up_to_account_deletion(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        client = server.client
        health = client.get("/api/v1/health")
        assert health.json()["version"] == "5.0.0" and client.get("/api/v1/ready").json()["ready"] is True
        assert health.headers["x-content-type-options"] == "nosniff"
        assert "default-src" in client.get("/").headers["content-security-policy"]
        assert client.get("/api/v1/demo/account").status_code == 401

        made = client.post("/api/v1/auth/register", json={"email": "journey@example.test", "password": PASSWORD})
        assert made.status_code == 200, made.text
        headers = {"Authorization": f"Bearer {made.json()['access_token']}"}

        picture = io.BytesIO()
        Image.new("RGB", (900, 500), "white").save(picture, "PNG")
        shot = client.post(
            "/api/v1/screenshots/analyze", files={"file": ("c.png", picture.getvalue(), "image/png")}, headers=headers
        )
        assert shot.status_code == 200 and shot.json()["direction"] is None

        assert client.get(f"/api/v1/markets/quote/{SHARE}", headers=headers).json()["provider"] == server.provider.id
        order = server.order(5)
        placed = client.post("/api/v1/demo/orders", json=order, headers=headers).json()
        assert placed["status"] == "FILLED"
        again = client.post("/api/v1/demo/orders", json=order, headers=headers).json()
        assert again["replayed"] is True and again["order_id"] == placed["order_id"]
        assert len(client.get("/api/v1/demo/orders", headers=headers).json()) == 1
        closed = client.post(f"/api/v1/demo/orders/{placed['order_id']}/close", headers=headers).json()
        assert closed["status"] == "CLOSED"

        rule = {"instrument": SHARE, "condition_type": "price_above", "target": 5000.0}
        assert client.post("/api/v1/monitors", json=rule, headers=headers).status_code == 200
        assert client.post("/api/v1/monitors/evaluate", headers=headers).json()["notifications_generated"] == 0
        test_run = client.post("/api/v1/research/backtest", json={"instrument": SHARE, "bars": 400}, headers=headers)
        assert test_run.status_code == 200 and test_run.json()["verdict"]["summary"]

        with ThreadPoolExecutor(max_workers=10) as pool:
            codes = list(pool.map(lambda _: client.get(f"/api/v1/markets/quote/{SHARE}", headers=headers), range(20)))
        assert {r.status_code for r in codes} == {200}

        assert client.get("/api/v1/history/export", headers=headers).json()["orders"]
        assert client.get("/api/v1/audit/verify", headers=headers).json()["audit_chain_valid"] is True

        gone = client.request("DELETE", "/api/v1/auth/account", json={"password": PASSWORD}, headers=headers)
        assert gone.status_code == 200, gone.text
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
        assert not list(server.container.settings.storage_dir.glob("*.enc")), "stored pictures go with the account"


def test_a_server_without_page_files_still_says_it_is_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "WEB_ROOT", tmp_path / "nothing-here")
    with running_server(tmp_path) as server:
        page = server.client.get("/")
        assert page.status_code == 200 and "page files are missing" in page.text
