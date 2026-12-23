"""Comprehensive v3.0.0 integration, remediation, concurrency, and Alembic migration tests."""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.contracts.schemas import DemoOrderRequest, MarketClass, MarketQuote, OrderSide
from core.exceptions import LiveTradingDisabledError, ProviderUnavailableError
from services.execution.live_boundary import LiveExecutionBoundary
from services.market_data.adapters import AlphaVantageAdapter, TwelveDataAdapter
from services.risk.authority import IndependentRiskAuthority


def test_alembic_upgrade_and_downgrade_migration(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'alembic_test.db'}"
    env = {**os.environ, "JARVIS_DATABASE_URL": db_url, "PYTHONPATH": "."}
    up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], capture_output=True, text=True, env=env, check=False
    )
    assert up.returncode == 0, up.stderr
    down = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "base"], capture_output=True, text=True, env=env, check=False
    )
    assert down.returncode == 0, down.stderr


def test_remediation_stale_quote_rejected_by_demo_execution(tmp_path: Path) -> None:
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'stale.db'}",
        storage_dir=tmp_path / "up",
        market_data_stale_seconds=60,
        rate_limit_per_minute=500,
    )
    app = create_app(cfg)
    client = TestClient(app)
    tok = client.post(
        "/api/v1/auth/register", json={"email": "stale@example.com", "password": "StrongPassword#3"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    # Inject a stale quote whose is_stale flag was NOT manually set
    app.state.container.market_data.inject_quote_for_testing(
        MarketQuote(
            instrument="EURUSD",
            market=MarketClass.FOREX,
            bid=1.0849,
            ask=1.0850,
            spread=0.0001,
            timestamp=datetime.now(UTC) - timedelta(seconds=600),
            provider="stale_feed_test",
            is_stale=False,
        )
    )
    res = client.post(
        "/api/v1/demo/orders",
        headers=headers,
        json={
            "instrument": "EURUSD",
            "side": "BUY",
            "quantity_lots": 0.1,
            "stop_loss": 1.0800,
            "idempotency_key": "stale_order_1",
        },
    )
    assert res.status_code == 422
    assert "stale" in res.json()["detail"].lower()


def test_external_market_adapters_honest_unconfigured_behavior() -> None:
    td = TwelveDataAdapter(api_key=None)
    av = AlphaVantageAdapter(api_key=None)
    assert td.is_configured() is False
    assert av.is_configured() is False
    with pytest.raises(ProviderUnavailableError):
        td.fetch_quote("EURUSD")
    with pytest.raises(ProviderUnavailableError):
        av.fetch_quote("EURUSD")


def test_v3_expanded_risk_authority_and_live_boundary() -> None:
    auth = IndependentRiskAuthority()
    quote = MarketQuote(
        instrument="EURUSD",
        market=MarketClass.FOREX,
        bid=1.08495,
        ask=1.08505,
        spread=0.0001,
        timestamp=datetime.now(UTC),
        provider="deterministic_forex_fixture",
    )
    order = DemoOrderRequest(
        instrument="EURUSD",
        side=OrderSide.BUY,
        quantity_lots=0.1,
        stop_loss=1.08005,
        idempotency_key="risk_v3_check",
    )
    dec = auth.evaluate_order(
        order,
        quote,
        account_equity=8500.0,
        peak_equity=10000.0,  # 15% drawdown >= 10% limit
        daily_realized_pnl=0.0,
        open_positions_count=3,
        open_instruments=["EURUSD", "EURGBP", "EURJPY"],
        current_exposure_lots=3.5,  # 3.6 lots * 100k / 8500 = 42.3x > 30x leverage
        recent_orders_last_hour=10,
        emergency_stop_active=False,
        is_duplicate_key=False,
    )
    assert dec.approved is False
    joined = " ".join(dec.reasons).lower()
    assert "drawdown" in joined
    assert "leverage" in joined
    assert "frequency" in joined
    assert "concentration" in joined

    boundary = LiveExecutionBoundary(Settings(env="test"))
    chk = boundary.evaluate_readiness(audit_chain_valid=True, emergency_stop_active=False)
    assert chk.ready is False
    assert chk.live_trading_enabled is False
    with pytest.raises(LiveTradingDisabledError):
        boundary.assert_live_allowed()


def test_v3_full_api_specialists_quant_news_keys_preferences_export_and_concurrency(tmp_path: Path) -> None:
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'v3.db'}",
        storage_dir=tmp_path / "uploads",
        rate_limit_per_minute=1000,
    )
    client = TestClient(create_app(cfg))

    assert client.get("/api/v1/ready").json()["ready"] is True
    assert client.get("/api/v1/health").json()["version"] == cfg.version

    tok = client.post(
        "/api/v1/auth/register", json={"email": "v3@example.com", "password": "StrongPassword#300"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    # API Key lifecycle
    k = client.post("/api/v1/keys", headers=headers, json={"name": "ci-bot"}).json()
    assert client.get("/api/v1/auth/me", headers={"X-API-Key": k["api_key"]}).status_code == 200
    assert client.delete(f"/api/v1/keys/{k['key_id']}", headers=headers).status_code == 200
    assert client.get("/api/v1/auth/me", headers={"X-API-Key": k["api_key"]}).status_code == 401

    # Preferences & Export
    assert (
        client.put(
            "/api/v1/preferences",
            headers=headers,
            json={
                "default_instrument": "GBPUSD",
                "default_timeframe": "H4",
                "default_risk_pct": 0.015,
                "watchlist": ["GBPUSD"],
            },
        ).status_code
        == 200
    )
    assert client.get("/api/v1/preferences", headers=headers).json()["default_instrument"] == "GBPUSD"

    # News ingestion & deduplication
    ing = client.post(
        "/api/v1/news/ingest",
        headers=headers,
        json={
            "items": [
                {
                    "headline": "ECB delivers hawkish growth surprise",
                    "source": "Reuters",
                    "currencies": ["EUR"],
                    "impact": "HIGH",
                },
                {
                    "headline": "ECB delivers hawkish growth surprise",
                    "source": "Reuters",
                    "currencies": ["EUR"],
                    "impact": "HIGH",
                },
            ]
        },
    ).json()
    assert ing["added"] == 1 and ing["duplicates_filtered"] == 1
    news = client.get("/api/v1/news/EURUSD", headers=headers).json()
    assert news["high_impact_event_risk"] is True

    # Advanced quant & robustness
    aq = client.post("/api/v1/quant/advanced", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"}).json()
    assert aq["wma_20"] is not None and aq["vwap"] is not None and "0.618" in aq["fibonacci_levels"]

    rob = client.post("/api/v1/research/robustness", headers=headers, json={"instrument": "EURUSD"}).json()
    assert len(rob["sensitivity_grid"]) == 9

    # 10-specialist autonomous orchestrator
    sp = client.post(
        "/api/v1/agent/specialists", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"}
    ).json()
    assert len(sp["specialists"]) == 10
    assert sp["consolidated_decision"] == "WAIT"  # High-impact news triggers contradiction -> WAIT

    # Live readiness & audit logs & export
    assert client.get("/api/v1/live/readiness", headers=headers).json()["ready"] is False
    assert len(client.get("/api/v1/audit/logs", headers=headers).json()) >= 2
    assert "analyses" in client.get("/api/v1/history/export", headers=headers).json()

    # Concurrency test (10 parallel health/quote requests)
    with ThreadPoolExecutor(max_workers=5) as ex:
        results = list(ex.map(lambda _: client.get("/api/v1/markets/quote/EURUSD").status_code, range(10)))
    assert all(code == 200 for code in results)
