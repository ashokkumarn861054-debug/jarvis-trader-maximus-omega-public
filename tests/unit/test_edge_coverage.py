"""Comprehensive edge-case, directional setup, strategy, security, and limit/stop/journal tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.contracts.schemas import BacktestRequest, MarketClass, MarketQuote, OHLCVCandle, TradeAction
from core.exceptions import ConfigurationError, InsufficientDataError, RiskRejectionError, SecurityError
from core.security.guards import validate_outbound_url
from services.ai_gateway.gateway import AIGateway
from services.intelligence.engine import TradingIntelligenceEngine
from services.market_data.service import MarketDataService
from services.ocr.extractor import ChartOCRExtractor
from services.research.backtester import run_backtest
from services.vision.pipeline import VisionPipeline


def _trending_candles(up: bool = True, count: int = 120) -> list[OHLCVCandle]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    price = 1.08000 if up else 1.15000
    step = 0.00045 if up else -0.00045
    out: list[OHLCVCandle] = []
    for i in range(count):
        # Zigzag with clear HH/HL or LH/LL swings and steady trend
        cyc = i % 8
        wave = 0.0009 if cyc in (0, 1, 2, 3, 4) else -0.0007
        if not up:
            wave = -wave
        o = price
        c = max(0.5, o + step + wave)
        h = max(o, c) + 0.0005
        low_v = min(o, c) - 0.0005
        out.append(
            OHLCVCandle(
                timestamp=start + timedelta(hours=i),
                open=round(o, 5),
                high=round(h, 5),
                low=round(low_v, 5),
                close=round(c, 5),
                volume=1500.0 + (i % 5) * 100.0,
            )
        )
        price = c
    return out


def test_buy_and_sell_trade_decision_branches(tmp_path: Path) -> None:
    cfg = Settings(env="test", storage_dir=tmp_path / "up")
    eng = TradingIntelligenceEngine(
        VisionPipeline(cfg.storage_dir, cfg.encryption_key),
        ChartOCRExtractor(),
        MarketDataService(),
        AIGateway(cfg),
    )
    buy_rep = eng.generate_trade_report(instrument="EURUSD", timeframe="H1", candles=_trending_candles(up=True))
    assert buy_rep.direction in (TradeAction.BUY, TradeAction.WAIT)
    assert buy_rep.indicator_evidence

    sell_rep = eng.generate_trade_report(instrument="EURUSD", timeframe="H1", candles=_trending_candles(up=False))
    assert sell_rep.direction in (TradeAction.SELL, TradeAction.WAIT)
    assert sell_rep.indicator_evidence


def test_all_backtest_strategies_and_error_guards() -> None:
    mkt = MarketDataService()
    candles = mkt.get_ohlcv("EURUSD", "H1", count=240)
    for strat in ("ema_crossover", "rsi_mean_reversion", "breakout_atr"):
        rep = run_backtest(BacktestRequest(instrument="EURUSD", strategy=strat), candles)  # type: ignore[arg-type]
        assert rep.strategy == strat
        assert len(rep.walk_forward_folds) == 3

    with pytest.raises(InsufficientDataError):
        run_backtest(BacktestRequest(instrument="EURUSD"), candles[:40])


def test_settings_production_secret_and_ssrf_allowlist() -> None:
    with pytest.raises(ConfigurationError):
        Settings(env="production", secret_key="short")  # noqa: S106
    with pytest.raises(ConfigurationError):
        Settings(env="test", max_upload_bytes=0)

    assert validate_outbound_url("https://api.twelvedata.com/price", allowed_hosts={"api.twelvedata.com"})
    with pytest.raises(SecurityError):
        validate_outbound_url("https://evil.example.com/x", allowed_hosts={"api.twelvedata.com"})


def test_monitor_resilience_on_provider_error_and_sl_tp_auto_close(tmp_path: Path) -> None:
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'edge.db'}",
        storage_dir=tmp_path / "up",
        rate_limit_per_minute=500,
    )
    app = create_app(cfg)
    client = TestClient(app)
    tok = client.post(
        "/api/v1/auth/register", json={"email": "edge@example.com", "password": "EdgePassword#34"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    # Monitor on unsupported symbol generates warning notification instead of crashing
    assert (
        client.post(
            "/api/v1/monitors",
            headers=headers,
            json={"instrument": "AAPL", "condition_type": "price_above", "target_price": 100.0},
        ).status_code
        == 200
    )
    ev = client.post("/api/v1/monitors/evaluate", headers=headers).json()
    assert ev["notifications_generated"] >= 1

    # Open paper order, then inject quote hitting TP -> evaluate SL/TP auto-closes position
    q = client.get("/api/v1/markets/quote/EURUSD").json()
    tp_price = round(q["ask"] + 0.0020, 5)
    ord_res = client.post(
        "/api/v1/demo/orders",
        headers=headers,
        json={
            "instrument": "EURUSD",
            "side": "BUY",
            "quantity_lots": 0.1,
            "stop_loss": round(q["ask"] - 0.0020, 5),
            "take_profit": tp_price,
            "idempotency_key": "tp_auto_close_1",
        },
    ).json()
    oid = ord_res["order_id"]

    # Add trade journal note
    j = client.post(
        f"/api/v1/demo/orders/{oid}/journal",
        headers=headers,
        json={"note": "Entered on H1 EMA alignment with 1:1.5 R/R."},
    )
    assert j.status_code == 200 and j.json()["journal_saved"] is True

    # Inject quote above TP and trigger automatic SL/TP check
    app.state.container.market_data.inject_quote_for_testing(
        MarketQuote(
            instrument="EURUSD",
            market=MarketClass.FOREX,
            bid=tp_price + 0.0005,
            ask=tp_price + 0.0006,
            spread=0.0001,
            timestamp=datetime.now(UTC),
            provider="tp_trigger_test",
        )
    )
    auto = client.post("/api/v1/demo/orders/evaluate-triggers", headers=headers).json()
    assert auto["closed_count"] == 1

    # Emergency stop toggle via API + invalid partial close error path
    assert client.post("/api/v1/demo/emergency-stop", headers=headers, json={"active": True}).status_code == 200
    with pytest.raises(RiskRejectionError):
        with app.state.container.db.session() as db:
            app.state.container.demo_execution.reset_account_balance(db, "u1", 10.0)
