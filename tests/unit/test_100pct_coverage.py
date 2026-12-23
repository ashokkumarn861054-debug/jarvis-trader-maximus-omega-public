"""Exhaustive genuine branch tests pushing coverage across every subsystem toward 100%."""

from __future__ import annotations

import base64
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from PIL import Image

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.contracts.schemas import (
    BacktestRequest,
    DemoOrderRequest,
    MarketClass,
    MarketQuote,
    OHLCVCandle,
    OrderSide,
    TradeAction,
)
from core.events.bus import EventBus
from core.exceptions import (
    ConfigurationError,
    ImageValidationError,
    InsufficientDataError,
    LiveTradingDisabledError,
    ProviderUnavailableError,
    RiskRejectionError,
    SecurityError,
)
from core.security.crypto import (
    sign_ed25519,
    verify_ed25519,
    verify_password,
    verify_signed_token,
)
from core.security.guards import detect_mime_from_magic, safe_join_path
from services.ai_gateway.gateway import AIGateway
from services.intelligence.engine import TradingIntelligenceEngine
from services.intelligence.layered_engine import EightLayerIntelligenceEngine
from services.market_data.adapters import AlphaVantageAdapter, TwelveDataAdapter, validate_candle_series_integrity
from services.market_data.service import MarketDataService
from services.ocr.extractor import ChartOCRExtractor
from services.quantitative.advanced_indicators import (
    compute_advanced_quant,
    compute_adx,
    compute_wma,
    detect_order_blocks,
    detect_return_anomalies,
)
from services.quantitative.indicators import candles_to_dataframe, compute_indicators
from services.research.backtester import _simulate_slice, run_backtest
from services.risk.authority import IndependentRiskAuthority
from services.vision.pipeline import VisionPipeline


def _candle(ts: datetime, o: float, h: float, low_v: float, c: float, v: float = 1000.0) -> OHLCVCandle:
    return OHLCVCandle(timestamp=ts, open=o, high=h, low=low_v, close=c, volume=v)


def test_settings_env_b64_and_rate_limit_429(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JARVIS_ENCRYPTION_KEY_B64", "not-valid-base64!!!")
    with pytest.raises(ConfigurationError):
        Settings.from_env()
    good_b64 = base64.b64encode(b"1" * 32).decode("ascii")
    monkeypatch.setenv("JARVIS_ENCRYPTION_KEY_B64", good_b64)
    s = Settings.from_env()
    assert len(s.encryption_key) == 32
    monkeypatch.delenv("JARVIS_ENCRYPTION_KEY_B64", raising=False)

    with pytest.raises(ConfigurationError):
        Settings(env="test", encryption_key=b"short")

    # Rate limit 429 middleware branch
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'rl.db'}",
        storage_dir=tmp_path / "up",
        rate_limit_per_minute=2,
    )
    client = TestClient(create_app(cfg))
    assert client.get("/api/v1/ready").status_code == 200
    assert client.get("/api/v1/ready").status_code == 200
    assert client.get("/api/v1/ready").status_code == 429


def test_crypto_and_guards_all_error_branches(tmp_path: Path) -> None:
    assert verify_password("any", "corrupted-hash-format") is False

    # Non-Ed25519 RSA key passed to sign_ed25519 / verify_ed25519
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_priv_pem = rsa_priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    rsa_pub_pem = rsa_priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    with pytest.raises(SecurityError):
        sign_ed25519(b"msg", rsa_priv_pem)
    assert verify_ed25519(b"msg", b"0" * 64, rsa_pub_pem) is False

    # Corrupted base64 payload with valid signature
    import hashlib
    import hmac

    bad_payload = "!!!not-base64!!!"
    sig = hmac.new(b"secret", bad_payload.encode(), hashlib.sha256).hexdigest()
    with pytest.raises(SecurityError):
        verify_signed_token(f"{bad_payload}.{sig}", "secret")

    # Guards: tiny bytes, RIFF non-WEBP
    with pytest.raises(ImageValidationError):
        detect_mime_from_magic(b"tiny")
    with pytest.raises(ImageValidationError):
        detect_mime_from_magic(b"RIFF\x00\x00\x00\x00AVI 123456")
    assert safe_join_path(tmp_path, "valid.png").parent == tmp_path.resolve()


def test_vision_pipeline_all_quality_and_storage_branches(tmp_path: Path) -> None:
    vp = VisionPipeline(tmp_path / "up", b"k" * 32, max_bytes=50_000)

    # Oversized upload
    with pytest.raises(ImageValidationError):
        vp.validate_and_decode(b"\x89PNG\r\n\x1a\n" + b"0" * 60_000)

    # Too small image (<64x64)
    tiny_buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 10, 10)).save(tiny_buf, format="PNG")
    with pytest.raises(ImageValidationError):
        vp.validate_and_decode(tiny_buf.getvalue())

    # Blurry & low-contrast dark image -> line/unknown chart
    dark_buf = io.BytesIO()
    Image.new("RGB", (700, 450), (20, 20, 20)).save(dark_buf, format="PNG")
    bgr, q = vp.validate_and_decode(dark_buf.getvalue())
    assert any("blurry" in w.lower() for w in q.warnings)
    assert any("contrast" in w.lower() for w in q.warnings)
    vis = vp.extract_visual_elements(bgr)
    assert vis.dark_theme_detected is True
    assert vis.chart_type_guess == "unknown"

    # Line chart (horizontal/diagonal lines without green/red candles)
    line_img = np.full((500, 800, 3), 245, dtype=np.uint8)
    cv2.line(line_img, (60, 150), (650, 150), (40, 40, 40), 2)
    cv2.line(line_img, (60, 350), (650, 200), (40, 40, 40), 2)
    vis2 = vp.extract_visual_elements(line_img)
    assert vis2.chart_type_guess == "line_or_area"

    # Missing file on load_decrypted
    with pytest.raises(ImageValidationError):
        vp.load_decrypted("scr_missing", "nonexistent.png.enc")

    # Dark theme OCR inversion path
    ocr = ChartOCRExtractor()
    res = ocr.extract(bgr)
    assert res.detected_instrument is None


def test_quant_patterns_order_blocks_anomalies_and_short_guards() -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(InsufficientDataError):
        candles_to_dataframe([])
    with pytest.raises(InsufficientDataError):
        candles_to_dataframe([_candle(t0, -1.0, 1.0, -2.0, 1.0)])

    # Candle patterns: doji, bullish engulfing, bearish engulfing, hammer, shooting star
    assert (
        compute_indicators(
            [_candle(t0, 1.0, 1.01, 0.99, 1.0001), _candle(t0 + timedelta(hours=1), 1.0, 1.02, 0.98, 1.0002)]
        ).last_candle_pattern
        == "doji"
    )
    assert (
        compute_indicators(
            [_candle(t0, 1.02, 1.03, 1.00, 1.01), _candle(t0 + timedelta(hours=1), 1.005, 1.04, 1.00, 1.03)]
        ).last_candle_pattern
        == "bullish_engulfing"
    )
    assert (
        compute_indicators(
            [_candle(t0, 1.01, 1.03, 1.00, 1.02), _candle(t0 + timedelta(hours=1), 1.025, 1.03, 0.99, 1.00)]
        ).last_candle_pattern
        == "bearish_engulfing"
    )
    assert (
        compute_indicators(
            [_candle(t0, 1.01, 1.015, 1.005, 1.012), _candle(t0 + timedelta(hours=1), 1.010, 1.013, 0.995, 1.012)]
        ).last_candle_pattern
        == "hammer"
    )
    assert (
        compute_indicators(
            [_candle(t0, 1.01, 1.015, 1.005, 1.012), _candle(t0 + timedelta(hours=1), 1.010, 1.030, 1.009, 1.013)]
        ).last_candle_pattern
        == "shooting_star"
    )

    # Advanced quant: order blocks (bullish + bearish impulse) & return anomaly spike
    bars: list[OHLCVCandle] = []
    p = 1.1000
    for i in range(40):
        ts = t0 + timedelta(hours=i)
        if i == 15:
            bars.append(_candle(ts, p, p + 0.0005, p - 0.001, p - 0.0008))  # bearish prior
        elif i == 16:
            bars.append(_candle(ts, p - 0.0008, p + 0.025, p - 0.001, p + 0.024))  # huge bullish impulse + anomaly
            p = p + 0.024
        elif i == 25:
            bars.append(_candle(ts, p, p + 0.001, p - 0.0005, p + 0.0008))  # bullish prior
        elif i == 26:
            bars.append(_candle(ts, p + 0.0008, p + 0.001, p - 0.025, p - 0.024))  # huge bearish impulse
            p = p - 0.024
        else:
            bars.append(_candle(ts, p, p + 0.0004, p - 0.0004, p + 0.0001))
            p += 0.0001
    df = candles_to_dataframe(bars)
    obs = detect_order_blocks(df)
    assert any(o.direction == "bullish" for o in obs)
    assert any(o.direction == "bearish" for o in obs)
    assert len(detect_return_anomalies(df)) >= 1
    assert compute_wma(df["close"].head(5), period=20) is None
    assert compute_adx(df.head(10), period=14) is None
    with pytest.raises(InsufficientDataError):
        compute_advanced_quant(bars[:10])


def test_adapters_risk_budget_and_demo_sell_lifecycle(tmp_path: Path) -> None:
    import httpx

    # Adapter edge errors
    td_no_price = TwelveDataAdapter(
        api_key="k",
        client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"message": "err"}))),
    )
    with pytest.raises(ProviderUnavailableError):
        td_no_price.fetch_quote("EURUSD")

    av_bad_sym = AlphaVantageAdapter(api_key="k")
    with pytest.raises(ProviderUnavailableError):
        av_bad_sym.fetch_quote("BAD")

    av_missing = AlphaVantageAdapter(
        api_key="k",
        client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))),
    )
    with pytest.raises(ProviderUnavailableError):
        av_missing.fetch_quote("EURUSD")

    # Duplicate & gap candle detection
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    dup_bars = [
        _candle(t0, 1.1, 1.11, 1.09, 1.1),
        _candle(t0 + timedelta(hours=1), 1.1, 1.11, 1.09, 1.1),
        _candle(t0 + timedelta(hours=1), 1.1, 1.11, 1.09, 1.1),
        _candle(t0 + timedelta(hours=10), 1.1, 1.11, 1.09, 1.1),
    ]
    integ = validate_candle_series_integrity(dup_bars)
    assert integ["valid"] is False and integ["duplicates"] == 1 and integ["gaps"] == 1

    # AI Gateway daily budget exceeded -> degraded fallback
    gw = AIGateway(Settings(env="test", ai_daily_budget_usd=0.0))
    resp = gw.synthesize({"instrument": "EURUSD"})
    assert resp.degraded_mode is True

    # Risk authority: stale signal, negative equity, BUY SL >= entry, live mode
    auth = IndependentRiskAuthority()
    q = MarketQuote(
        instrument="EURUSD",
        market=MarketClass.FOREX,
        bid=1.0849,
        ask=1.0850,
        spread=0.0001,
        timestamp=datetime.now(UTC),
        provider="t",
    )
    bad_ord = DemoOrderRequest(
        instrument="EURUSD",
        side=OrderSide.BUY,
        quantity_lots=0.1,
        stop_loss=1.0900,
        signal_timestamp=datetime.now(UTC) - timedelta(seconds=900),
        idempotency_key="risk_edge_1",
    )
    dec = auth.evaluate_order(
        bad_ord,
        q,
        account_equity=-100.0,
        daily_realized_pnl=0.0,
        open_positions_count=0,
        current_exposure_lots=0.0,
        emergency_stop_active=False,
        is_duplicate_key=False,
    )
    assert dec.approved is False
    bad_live = bad_ord.model_copy(update={"account_mode": "live"})
    with pytest.raises(LiveTradingDisabledError):
        auth.evaluate_order(
            bad_live,
            q,
            account_equity=10000.0,
            daily_realized_pnl=0.0,
            open_positions_count=0,
            current_exposure_lots=0.0,
            emergency_stop_active=False,
            is_duplicate_key=False,
        )

    # SELL order partial close + SL/TP auto-close + invalid close_lots
    cfg = Settings(env="test", database_url=f"sqlite:///{tmp_path / 'sell.db'}", storage_dir=tmp_path / "up")
    app = create_app(cfg)
    eng = app.state.container.demo_execution
    with app.state.container.db.session() as db:
        q_live = app.state.container.market_data.get_quote("EURUSD")
        ord_rec, _ = eng.submit_order(
            db,
            "u_sell",
            DemoOrderRequest(
                instrument="EURUSD",
                side=OrderSide.SELL,
                quantity_lots=0.20,
                stop_loss=round(q_live.bid + 0.0020, 5),
                take_profit=round(q_live.bid - 0.0020, 5),
                idempotency_key="sell_full_1",
            ),
        )
        with pytest.raises(RiskRejectionError):
            eng.partial_close_position(db, "u_sell", ord_rec.id, 0.50)
        pc = eng.partial_close_position(db, "u_sell", ord_rec.id, 0.10)
        assert pc["remaining_lots"] == 0.10
        app.state.container.market_data.inject_quote_for_testing(
            MarketQuote(
                instrument="EURUSD",
                market=MarketClass.FOREX,
                bid=round(q_live.bid - 0.0030, 5),
                ask=round(q_live.bid - 0.0029, 5),
                spread=0.0001,
                timestamp=datetime.now(UTC),
                provider="sell_tp_hit",
            )
        )
        trig = eng.evaluate_sl_tp_triggers(db, "u_sell")
        assert trig["closed_count"] == 1

    # Short slice backtest branch (<35 rows)
    tiny_df = candles_to_dataframe([_candle(t0 + timedelta(hours=i), 1.1, 1.11, 1.09, 1.1) for i in range(10)])
    assert _simulate_slice(tiny_df, "ema_crossover", 0.0001, 10000.0, 0.01, 1.0, 0.3, 3.5).total_trades == 0
    rep_bt = run_backtest(
        BacktestRequest(instrument="EURUSD", strategy="rsi_mean_reversion"),
        MarketDataService().get_ohlcv("EURUSD", "H1", count=200),
    )
    assert rep_bt.strategy == "rsi_mean_reversion"

    # Layered engine with SELL/BUY & TradeAction verification
    mkt = MarketDataService()
    layered = EightLayerIntelligenceEngine(
        mkt,
        TradingIntelligenceEngine(
            VisionPipeline(cfg.storage_dir, cfg.encryption_key), ChartOCRExtractor(), mkt, AIGateway(cfg)
        ),
        IndependentRiskAuthority(),
        EventBus(),
    )
    lr = layered.analyze("EURUSD", "H1", regime_hint="trend_down", use_cache=False)
    assert lr.layer_8_final_decision.direction in (
        TradeAction.BUY,
        TradeAction.SELL,
        TradeAction.WAIT,
        TradeAction.NO_TRADE,
    )
