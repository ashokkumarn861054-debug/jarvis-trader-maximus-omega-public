"""Tests for v3.2.0: partial closes, account reset, paper analytics, 3-way ML regime, and provider diagnostics."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings


def test_v32_paper_lifecycle_analytics_ml_and_provider_diagnostics(tmp_path: Path) -> None:
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'v32.db'}",
        storage_dir=tmp_path / "uploads",
        rate_limit_per_minute=500,
    )
    client = TestClient(create_app(cfg))
    tok = client.post(
        "/api/v1/auth/register", json={"email": "v32@example.com", "password": "StrongPassword#32"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    # 1. Configurable starting balance
    rst = client.post("/api/v1/demo/account/reset", headers=headers, json={"starting_balance": 25000.0})
    assert rst.status_code == 200 and rst.json()["balance"] == 25000.0

    # 2. Submit paper order -> partial close -> full close -> analytics
    q = client.get("/api/v1/markets/quote/EURUSD").json()
    ord_res = client.post(
        "/api/v1/demo/orders",
        headers=headers,
        json={
            "instrument": "EURUSD",
            "side": "BUY",
            "quantity_lots": 0.20,
            "stop_loss": round(q["ask"] - 0.0020, 5),
            "take_profit": round(q["ask"] + 0.0040, 5),
            "idempotency_key": "v32_partial_order",
        },
    )
    assert ord_res.status_code == 200
    oid = ord_res.json()["order_id"]

    pc = client.post(f"/api/v1/demo/orders/{oid}/partial-close", headers=headers, json={"close_lots": 0.10})
    assert pc.status_code == 200 and pc.json()["remaining_lots"] == 0.10

    cl = client.post(f"/api/v1/demo/orders/{oid}/close", headers=headers)
    assert cl.status_code == 200 and cl.json()["status"] == "CLOSED"

    an = client.get("/api/v1/demo/analytics", headers=headers).json()
    assert an["total_closed_trades"] == 1
    assert len(an["equity_curve"]) == 2

    # 3. 3-way temporal ML regime with baselines, F1 & drift detection
    ml = client.post(
        "/api/v1/quant/ml-regime", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"}
    ).json()
    assert ml["training_samples"] > 0 and ml["validation_samples"] > 0 and ml["test_samples"] > 0
    assert 0.0 <= ml["majority_baseline_accuracy"] <= 1.0
    assert 0.0 <= ml["persistence_baseline_accuracy"] <= 1.0
    assert 0.0 <= ml["test_f1"] <= 1.0
    assert ml["feature_drift_zscore"] >= 0.0

    # 4. Provider diagnostics with explicit status enum
    diag = client.get("/api/v1/providers/diagnostics", headers=headers).json()
    assert diag["live_trading_enabled"] is False
    valid_states = {"CONNECTED", "DISCONNECTED", "INVALID_CREDENTIALS", "RATE_LIMITED", "DEGRADED", "DEMO_MODE"}
    for item in diag["providers"]:
        assert item["state"] in valid_states

    # 5. Workstation HTML loads cleanly
    html = client.get("/")
    assert html.status_code == 200 and "MAXIMUS OMEGA 3.4" in html.text
