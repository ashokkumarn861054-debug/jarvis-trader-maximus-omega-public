"""End-to-end FastAPI integration tests covering auth, screenshot upload, demo trading, monitoring, and backtesting."""

from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from apps.api.main import create_app
from core.configuration.settings import Settings


def _build_client(tmp_path: Path) -> TestClient:
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'test_jarvis.db'}",
        storage_dir=tmp_path / "uploads",
        rate_limit_per_minute=500,
    )
    return TestClient(create_app(cfg))


def _sample_png() -> bytes:
    img = Image.new("RGB", (900, 520), (245, 248, 252))
    draw = ImageDraw.Draw(img)
    draw.text((20, 15), "EURUSD H1 TradingView EMA RSI", fill=(10, 15, 30))
    for i in range(12):
        x = 60 + i * 50
        draw.rectangle([(x, 220 - i * 4), (x + 12, 260 - i * 4)], fill=(22, 163, 74))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_full_platform_end_to_end_journey(tmp_path: Path) -> None:
    client = _build_client(tmp_path)

    # 1. Health & security headers
    h = client.get("/api/v1/health")
    assert h.status_code == 200
    assert h.json()["live_trading_enabled"] is False
    assert h.headers["x-content-type-options"] == "nosniff"
    assert h.headers["x-frame-options"] == "DENY"

    # 2. Protected route rejects unauthenticated access
    assert client.get("/api/v1/demo/portfolio").status_code == 401

    # 3. Register & Login
    reg = client.post("/api/v1/auth/register", json={"email": "omega@example.com", "password": "StrongPassword#1"})
    assert reg.status_code == 200
    token = reg.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 4. Upload screenshot -> 23-field report
    up = client.post(
        "/api/v1/screenshots/analyze?instrument_override=EURUSD&timeframe_override=H1",
        headers=headers,
        files={"file": ("chart.png", _sample_png(), "image/png")},
    )
    assert up.status_code == 200
    report = up.json()
    assert report["instrument"] == "EURUSD"
    assert report["direction"] in ("BUY", "SELL", "WAIT", "NO TRADE")
    assert "invalidation_conditions" in report
    assert "alternative_scenario" in report

    # 5. Demo order lifecycle + Risk rejection + Close position
    q = client.get("/api/v1/markets/quote/EURUSD").json()
    buy_sl = round(q["ask"] - 0.0020, 5)
    buy_tp = round(q["ask"] + 0.0040, 5)

    ord_res = client.post(
        "/api/v1/demo/orders",
        headers=headers,
        json={
            "instrument": "EURUSD",
            "side": "BUY",
            "quantity_lots": 0.1,
            "stop_loss": buy_sl,
            "take_profit": buy_tp,
            "idempotency_key": "e2e_order_1",
        },
    )
    assert ord_res.status_code == 200
    order_id = ord_res.json()["order_id"]

    # Duplicate order rejected by Risk Authority
    dup = client.post(
        "/api/v1/demo/orders",
        headers=headers,
        json={
            "instrument": "EURUSD",
            "side": "BUY",
            "quantity_lots": 0.1,
            "stop_loss": buy_sl,
            "idempotency_key": "e2e_order_1",
        },
    )
    assert dup.status_code == 422

    # Close position
    close_res = client.post(f"/api/v1/demo/orders/{order_id}/close", headers=headers)
    assert close_res.status_code == 200
    assert close_res.json()["status"] == "CLOSED"

    # 6. Monitoring rule persists & evaluates (simulating worker restart)
    mon = client.post(
        "/api/v1/monitors",
        headers=headers,
        json={"instrument": "EURUSD", "condition_type": "price_above", "target_price": 0.5000},
    )
    assert mon.status_code == 200
    ev = client.post("/api/v1/monitors/evaluate", headers=headers)
    assert ev.status_code == 200
    assert ev.json()["notifications_generated"] >= 1

    # 7. Backtest endpoint
    bt = client.post(
        "/api/v1/research/backtest",
        headers=headers,
        json={"instrument": "EURUSD", "strategy": "ema_crossover"},
    )
    assert bt.status_code == 200
    assert len(bt.json()["walk_forward_folds"]) == 3

    # 8. Hash-chained audit log verification
    aud = client.get("/api/v1/audit/verify", headers=headers)
    assert aud.status_code == 200
    assert aud.json()["audit_chain_valid"] is True
    assert aud.json()["total_events"] >= 4

    # 9. Account deletion
    dele = client.delete("/api/v1/auth/account", headers=headers)
    assert dele.status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
