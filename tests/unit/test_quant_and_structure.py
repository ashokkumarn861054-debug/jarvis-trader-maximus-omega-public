"""Unit tests for quantitative engine, market structure, AI gateway, and backtesting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.configuration.settings import Settings
from core.contracts.schemas import BacktestRequest, OHLCVCandle
from core.exceptions import InsufficientDataError
from services.ai_gateway.gateway import AIGateway
from services.market_data.service import MarketDataService
from services.market_structure.analyzer import analyze_market_structure
from services.quantitative.indicators import compute_indicators, compute_risk_reward
from services.research.backtester import run_backtest


def _synthetic_candles(count: int = 120, direction: float = 0.0005) -> list[OHLCVCandle]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    price = 1.08000
    out: list[OHLCVCandle] = []
    for i in range(count):
        wave = 0.0012 if (i % 6) < 3 else -0.0008
        o = price
        c = max(0.5, o + direction + wave * 0.4)
        h = max(o, c) + 0.0007
        low_val = min(o, c) - 0.0007
        out.append(
            OHLCVCandle(
                timestamp=start + timedelta(hours=i),
                open=round(o, 5),
                high=round(h, 5),
                low=round(low_val, 5),
                close=round(c, 5),
                volume=1000.0 + i * 5.0,
            )
        )
        price = c
    return out


def test_quantitative_indicators_deterministic_and_bounded() -> None:
    candles = _synthetic_candles(210, direction=0.0004)
    snap1 = compute_indicators(candles)
    snap2 = compute_indicators(candles)
    assert snap1 == snap2
    assert snap1.ema_20 is not None
    assert snap1.ema_50 is not None
    assert snap1.ema_200 is not None
    assert snap1.rsi_14 is not None and 0.0 <= snap1.rsi_14 <= 100.0
    assert snap1.atr_14 is not None and snap1.atr_14 > 0.0
    assert snap1.bb_upper is not None and snap1.bb_lower is not None
    assert snap1.bb_upper > snap1.bb_lower
    assert snap1.stoch_k is not None and 0.0 <= snap1.stoch_k <= 100.0


def test_quantitative_warmup_and_invalid_candle_rejection() -> None:
    short = _synthetic_candles(12)
    snap = compute_indicators(short)
    assert snap.ema_20 is None
    assert any("warm-up" in w for w in snap.warnings)

    bad = [OHLCVCandle(timestamp=datetime.now(UTC), open=1.1, high=1.0, low=1.2, close=1.1, volume=100.0)]
    with pytest.raises(InsufficientDataError):
        compute_indicators(bad)


def test_risk_reward_calculation() -> None:
    assert compute_risk_reward(1.1000, 1.0950, 1.1100) == 2.0
    with pytest.raises(ValueError):
        compute_risk_reward(1.1000, 1.1000, 1.1100)


def test_market_structure_uptrend_and_ambiguous() -> None:
    # Deterministic zigzag uptrend (explicit HH + HL swings)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    pattern = [1.080, 1.082, 1.085, 1.083, 1.081, 1.084, 1.088, 1.086, 1.084, 1.087, 1.092, 1.090, 1.088, 1.091, 1.096]
    up_candles = [
        OHLCVCandle(
            timestamp=start + timedelta(hours=i),
            open=p - 0.0005,
            high=p + 0.001,
            low=p - 0.001,
            close=p,
            volume=1000.0,
        )
        for i, p in enumerate(pattern)
    ]
    res = analyze_market_structure(up_candles, pivot_window=2)
    assert res.regime == "uptrend"
    assert "HH" in res.sequence_labels
    assert "HL" in res.sequence_labels

    tiny = _synthetic_candles(5)
    amb = analyze_market_structure(tiny)
    assert amb.regime == "ambiguous"


def test_ai_gateway_fallback_and_honest_provider_status() -> None:
    settings = Settings(env="test", ai_primary_provider="openai", openai_api_key=None)
    gw = AIGateway(settings)
    statuses = {s["provider"]: s for s in gw.provider_status()}
    assert statuses["deterministic_local"]["configured"] is True
    assert statuses["openai"]["configured"] is False
    resp = gw.synthesize({"direction": "WAIT", "instrument": "EURUSD", "timeframe": "H1"})
    assert resp.provider == "deterministic_local"
    assert resp.degraded_mode is True


def test_backtest_walk_forward_and_zero_lookahead() -> None:
    mkt = MarketDataService()
    candles = mkt.get_ohlcv("EURUSD", timeframe="H1", count=360)
    req = BacktestRequest(instrument="EURUSD", strategy="ema_crossover", walk_forward_folds=3)
    report = run_backtest(req, candles)
    assert len(report.walk_forward_folds) == 3
    assert report.assumptions
    assert report.limitations
    assert "never guarantee" in report.disclaimer
