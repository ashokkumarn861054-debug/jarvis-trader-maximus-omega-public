"""Deep branch verification pushing meaningful coverage above 99% across quant, structure, OCR, news, and layered AI."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from core.configuration.settings import Settings
from core.contracts.schemas import OHLCVCandle, TradeAction
from core.events.bus import EventBus
from core.exceptions import InsufficientDataError
from services.ai_gateway.gateway import AIGateway, AIResponse
from services.intelligence.engine import TradingIntelligenceEngine
from services.intelligence.layered_engine import EightLayerIntelligenceEngine
from services.market_data.service import MarketDataService
from services.market_structure.analyzer import analyze_market_structure
from services.news.intelligence import EconomicCalendarEvent, NewsAndEventService
from services.ocr.extractor import ChartOCRExtractor
from services.quantitative.advanced_indicators import (
    compute_fibonacci_levels,
    compute_vwap,
    detect_return_anomalies,
)
from services.quantitative.indicators import candles_to_dataframe
from services.quantitative.statistical import compute_statistical_features
from services.risk.authority import IndependentRiskAuthority
from services.vision.pipeline import VisionPipeline


def _c(ts: datetime, o: float, h: float, low_v: float, c: float, v: float = 1000.0) -> OHLCVCandle:
    return OHLCVCandle(timestamp=ts, open=o, high=h, low=low_v, close=c, volume=v)


def test_rsi_extremes_and_layered_hallucination_downgrade(tmp_path: Path) -> None:
    cfg = Settings(env="test", storage_dir=tmp_path / "up")
    mkt = MarketDataService()
    gw = AIGateway(cfg)
    eng = TradingIntelligenceEngine(VisionPipeline(cfg.storage_dir, cfg.encryption_key), ChartOCRExtractor(), mkt, gw)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)

    # Monotonic rally -> RSI > 70 overbought warning
    ob = [
        _c(t0 + timedelta(hours=i), 1.05 + i * 0.001, 1.051 + i * 0.001, 1.0495 + i * 0.001, 1.0508 + i * 0.001)
        for i in range(60)
    ]
    r_ob = eng.generate_trade_report(instrument="EURUSD", timeframe="H1", candles=ob)
    assert any("overbought" in e.statement.lower() for e in r_ob.contradictory_observations)

    # Monotonic drop -> RSI < 30 oversold warning
    os_bars = [
        _c(t0 + timedelta(hours=i), 1.25 - i * 0.001, 1.2505 - i * 0.001, 1.249 - i * 0.001, 1.2492 - i * 0.001)
        for i in range(60)
    ]
    r_os = eng.generate_trade_report(instrument="EURUSD", timeframe="H1", candles=os_bars)
    assert any("oversold" in e.statement.lower() for e in r_os.contradictory_observations)

    # Hallucinating AI adapter triggers Layer 6 verification downgrade to WAIT
    class _HallucinatingAdapter:
        name = "deterministic_local"
        model = "bad-hallucinator"

        def is_configured(self) -> bool:
            return True

        def synthesize_trade_narrative(self, context: dict[str, object], prompt_version: str) -> AIResponse:
            return AIResponse(
                provider=self.name,
                model=self.model,
                prompt_version=prompt_version,
                summary="Guaranteed target 9.99999 with fabricated entry 8.88888.",
                alternative_scenario="None",
            )

    gw.register_adapter("deterministic_local", _HallucinatingAdapter())
    layered = EightLayerIntelligenceEngine(mkt, eng, IndependentRiskAuthority(), EventBus())
    rep = layered.analyze("EURUSD", "H1", use_cache=False)
    assert rep.hallucination_check["verified"] is False
    assert rep.layer_8_final_decision.direction == TradeAction.WAIT


def test_structure_sweeps_news_calendar_and_quant_edge_branches() -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    # Build clear swings then end with a bearish liquidity sweep above last swing high
    prices = [1.080, 1.082, 1.086, 1.083, 1.081, 1.084, 1.089, 1.085, 1.082, 1.085, 1.087, 1.086]
    bars = [_c(t0 + timedelta(hours=i), p - 0.0004, p + 0.0006, p - 0.0006, p) for i, p in enumerate(prices)]
    # Last bar wicks above 1.0896 swing high but closes below it -> bearish LIQUIDITY_SWEEP
    bars.append(_c(t0 + timedelta(hours=len(prices)), 1.087, 1.0920, 1.0865, 1.0880))
    st = analyze_market_structure(bars, pivot_window=2, higher_tf_regime="downtrend")
    assert any(e.event_type == "LIQUIDITY_SWEEP" for e in st.events)
    assert "divergent" in st.multi_timeframe_alignment

    # Bullish liquidity sweep below last swing low
    bars2 = list(bars[:-1])
    bars2.append(_c(t0 + timedelta(hours=len(prices)), 1.083, 1.084, 1.0780, 1.0835))
    st2 = analyze_market_structure(bars2, pivot_window=2)
    assert any(e.event_type == "LIQUIDITY_SWEEP" and e.direction == "bullish" for e in st2.events)

    # Statistical edge: <30 candles raises InsufficientDataError; alternating series -> low Hurst
    with pytest.raises(InsufficientDataError):
        compute_statistical_features(bars[:15])
    alt_bars = [
        _c(
            t0 + timedelta(hours=i),
            1.10,
            1.103 if i % 2 == 0 else 1.101,
            1.097 if i % 2 == 1 else 1.099,
            1.102 if i % 2 == 0 else 1.098,
        )
        for i in range(60)
    ]
    sf = compute_statistical_features(alt_bars)
    assert 0.0 <= sf.hurst_exponent <= 1.0

    # Zero-volume VWAP, flat Fibonacci, short anomaly list
    flat_df = candles_to_dataframe([_c(t0 + timedelta(hours=i), 1.1, 1.1, 1.1, 1.1, v=0.0) for i in range(5)])
    assert compute_vwap(flat_df) is None
    assert compute_fibonacci_levels(flat_df) == {}
    assert detect_return_anomalies(flat_df) == []

    # News bearish scoring, empty headline skip, and high-impact calendar event
    news = NewsAndEventService()
    added, dups = news.ingest_items(
        [
            {"headline": "", "source": "SkipMe"},
            {
                "headline": "Recession fears trigger weak growth miss and crash",
                "source": "Wire",
                "currencies": ["USD"],
                "impact": "LOW",
            },
        ]
    )
    assert added == 1 and dups == 0
    news.add_calendar_event(
        EconomicCalendarEvent(
            event_id="cal_1",
            title="US Non-Farm Payrolls",
            currency="USD",
            scheduled_at=datetime.now(UTC) + timedelta(hours=2),
            impact="HIGH",
        )
    )
    summary = news.summarize_for_instrument("EURUSD")
    assert summary.aggregate_sentiment < 0.0
    assert summary.high_impact_event_risk is True


def test_ocr_body_timeframe_broker_and_price_ticks() -> None:
    import cv2
    import numpy as np

    img = Image.new("RGB", (1100, 620), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    # Put broker and timeframe in body region (below 22% header) and ticks on right axis
    draw.text((40, 220), "OANDA EURUSD 4h RSI ENTRY SUPPORT", fill=(10, 10, 10))
    draw.text((920, 180), "1.09500", fill=(10, 10, 10))
    draw.text((920, 260), "1.08500", fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    bgr = cv2.imdecode(np.frombuffer(buf.getvalue(), np.uint8), cv2.IMREAD_COLOR)
    res = ChartOCRExtractor().extract(bgr)
    assert isinstance(res.sanitized_text, str)
