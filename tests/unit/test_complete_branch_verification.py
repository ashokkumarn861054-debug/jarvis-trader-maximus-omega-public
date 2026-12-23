"""Comprehensive branch verification: error handlers, SELL/BUY triggers, WS error, auth edge cases & risk paths."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.contracts.schemas import DemoOrderRequest, MarketClass, MarketQuote, OHLCVCandle, OrderSide
from core.exceptions import (
    ConfigurationError,
    InsufficientDataError,
    ProviderUnavailableError,
    RiskRejectionError,
    SecurityError,
    StaleMarketDataError,
)
from core.security.crypto import decrypt_aes_256_gcm, encrypt_aes_256_gcm, verify_signed_token
from core.security.guards import detect_mime_from_magic, validate_outbound_url
from services.ai_gateway.advanced import CapabilityAwareMoERouter, ModelCapabilityProfile, SemanticCache
from services.market_data.adapters import active_fx_sessions, validate_candle_series_integrity
from services.market_data.service import MarketDataService
from services.market_structure.analyzer import analyze_market_structure
from services.monitoring.monitor import MonitoringService


def test_api_error_paths_auth_and_websocket_error(tmp_path: Path) -> None:
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'branch.db'}",
        storage_dir=tmp_path / "up",
        rate_limit_per_minute=200,
    )
    app = create_app(cfg)
    client = TestClient(app)

    # Invalid email, duplicate registration, invalid login
    assert (
        client.post("/api/v1/auth/register", json={"email": "notanemail", "password": "Password#123"}).status_code
        == 400
    )
    reg = client.post("/api/v1/auth/register", json={"email": "b@example.com", "password": "Password#123"})
    assert reg.status_code == 200
    assert (
        client.post("/api/v1/auth/register", json={"email": "b@example.com", "password": "Password#123"}).status_code
        == 409
    )
    assert (
        client.post("/api/v1/auth/login", json={"email": "b@example.com", "password": "WrongPassword#1"}).status_code
        == 401
    )
    login = client.post("/api/v1/auth/login", json={"email": "b@example.com", "password": "Password#123"})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # Unregistered API key & non-existent key revoke
    assert client.get("/api/v1/auth/me", headers={"X-API-Key": "jrv_invalid_key"}).status_code == 401
    assert client.delete("/api/v1/keys/key_missing", headers=headers).status_code == 404

    # Default preferences before update, then list analyses, list orders, list monitors, list notifications, providers
    assert client.get("/api/v1/preferences", headers=headers).json()["default_instrument"] == "EURUSD"
    assert (
        client.post(
            "/api/v1/analysis/market",
            headers=headers,
            json={"instrument": "EURUSD", "timeframe": "H1", "regime": "trend_down"},
        ).status_code
        == 200
    )
    assert len(client.get("/api/v1/analyses", headers=headers).json()) >= 1
    assert client.get("/api/v1/providers", headers=headers).status_code == 200
    assert client.get("/api/v1/demo/orders", headers=headers).status_code == 200
    assert client.get("/api/v1/monitors", headers=headers).status_code == 200
    assert client.get("/api/v1/notifications", headers=headers).status_code == 200
    assert client.get("/api/v1/markets/instruments").status_code == 200
    assert client.get("/api/v1/markets/ohlcv/EURUSD?timeframe=H1&count=60").status_code == 200

    # Non-existent order close / partial close / journal -> 422
    assert client.post("/api/v1/demo/orders/ord_missing/close", headers=headers).status_code == 422
    assert (
        client.post(
            "/api/v1/demo/orders/ord_missing/partial-close", headers=headers, json={"close_lots": 0.05}
        ).status_code
        == 422
    )
    assert (
        client.post("/api/v1/demo/orders/ord_missing/journal", headers=headers, json={"note": "x"}).status_code == 422
    )

    # Unsupported instrument quote -> 503
    assert client.get("/api/v1/markets/quote/UNKNOWNPAIR").status_code == 503

    # WebSocket error path on unsupported instrument
    with client.websocket_connect("/api/v1/ws/stream/UNKNOWNPAIR") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error"


def test_crypto_guards_adapters_and_router_edge_cases() -> None:
    with pytest.raises(SecurityError):
        encrypt_aes_256_gcm(b"x", b"short")
    with pytest.raises(SecurityError):
        decrypt_aes_256_gcm(b"short", b"0" * 32)
    with pytest.raises(SecurityError):
        verify_signed_token("no-dot-token", "secret")
    with pytest.raises(SecurityError):
        verify_signed_token("abc.def", "secret")

    # WebP & JPEG magic byte checks
    assert detect_mime_from_magic(b"RIFF\x00\x00\x00\x00WEBP1234") == "image/webp"
    assert detect_mime_from_magic(b"\xff\xd8\xff\xe0" + b"\x00" * 16) == "image/jpeg"
    with pytest.raises(SecurityError):
        validate_outbound_url("http:///no-host")

    # MoE router fallback & SemanticCache invalidation
    router = CapabilityAwareMoERouter(
        [
            ModelCapabilityProfile("p1", "m1", frozenset({"text_reasoning"}), 1000, 0.01, True),
            ModelCapabilityProfile("p2", "m2", frozenset({"text_reasoning"}), 2000, 0.02, True),
        ]
    )
    assert router.select_expert("text_reasoning", prefer_low_cost=False).provider == "p2"
    assert router.select_expert("multimodal_vision").provider == "deterministic_local"
    cache = SemanticCache()
    cache.put("a", {"v": 1})
    cache.invalidate_all()
    assert cache.get("a") is None

    # Candle integrity & FX sessions across hours
    assert validate_candle_series_integrity([])["valid"] is False
    now = datetime(2026, 1, 1, 14, 0, tzinfo=UTC)
    assert "London" in active_fx_sessions(now) and "New York" in active_fx_sessions(now)
    assert "Tokyo" in active_fx_sessions(datetime(2026, 1, 1, 3, 0, tzinfo=UTC))

    # MarketDataService staleness & count bounds
    mkt = MarketDataService(stale_threshold_seconds=30)
    with pytest.raises(InsufficientDataError):
        mkt.get_ohlcv("EURUSD", count=5)
    with pytest.raises(ProviderUnavailableError):
        mkt.get_ohlcv("AAPL", count=60)
    stale_q = MarketQuote(
        instrument="EURUSD",
        market=MarketClass.FOREX,
        bid=1.08,
        ask=1.0801,
        spread=0.0001,
        timestamp=datetime.now(UTC) - timedelta(seconds=120),
        provider="test",
    )
    with pytest.raises(StaleMarketDataError):
        mkt.validate_quote_freshness(stale_q)

    # Market structure liquidity sweep & downtrend
    start = datetime(2026, 1, 1, tzinfo=UTC)
    dn_prices = [
        1.120,
        1.118,
        1.114,
        1.116,
        1.119,
        1.115,
        1.110,
        1.112,
        1.114,
        1.109,
        1.104,
        1.106,
        1.108,
        1.103,
        1.098,
    ]
    dn_candles = [
        OHLCVCandle(
            timestamp=start + timedelta(hours=i), open=p + 0.0005, high=p + 0.001, low=p - 0.001, close=p, volume=1000.0
        )
        for i, p in enumerate(dn_prices)
    ]
    st = analyze_market_structure(dn_candles, pivot_window=2, higher_tf_regime="downtrend")
    assert st.regime == "downtrend"
    assert st.multi_timeframe_alignment == "aligned_downtrend"


def test_monitoring_invalid_condition_and_settings_env_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JARVIS_ENV", "invalid_env")
    with pytest.raises(ConfigurationError):
        Settings.from_env()
    monkeypatch.delenv("JARVIS_ENV", raising=False)

    cfg = Settings(env="test", database_url=f"sqlite:///{tmp_path / 'mon.db'}", storage_dir=tmp_path / "up")
    app = create_app(cfg)
    mon: MonitoringService = app.state.container.monitoring
    with app.state.container.db.session() as db:
        with pytest.raises(ValueError):
            mon.create_rule(db, "u1", "EURUSD", "bad_condition", 1.08)

    # Verify SELL order stop-loss validation
    with pytest.raises(RiskRejectionError):
        with app.state.container.db.session() as db:
            app.state.container.demo_execution.submit_order(
                db,
                "u1",
                DemoOrderRequest(
                    instrument="EURUSD",
                    side=OrderSide.SELL,
                    quantity_lots=0.1,
                    stop_loss=0.5000,  # Below entry -> invalid for SELL
                    idempotency_key="bad_sell_sl",
                ),
            )
