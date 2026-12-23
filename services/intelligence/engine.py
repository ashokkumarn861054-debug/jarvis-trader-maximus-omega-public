"""Multimodal Screenshot Intelligence & 23-field Trade Decision Engine."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from adapters.forex.registry import get_instrument_spec
from core.contracts.schemas import (
    EvidenceCategory,
    EvidenceItem,
    IndicatorSnapshot,
    MarketClass,
    MarketStructureResult,
    OHLCVCandle,
    PriceRange,
    ScreenshotIntelligenceResult,
    TradeAction,
    TradeDecisionReport,
)
from services.ai_gateway.gateway import AIGateway
from services.market_data.service import MarketDataService
from services.market_structure.analyzer import analyze_market_structure
from services.ocr.extractor import ChartOCRExtractor, infer_market_class
from services.quantitative.indicators import compute_indicators, compute_risk_reward
from services.vision.pipeline import VisionPipeline


class TradingIntelligenceEngine:
    """Orchestrates UPLOAD -> UNDERSTAND -> ANALYSE -> VALIDATE -> 23-field TRADE REPORT."""

    def __init__(
        self,
        vision: VisionPipeline,
        ocr: ChartOCRExtractor,
        market_data: MarketDataService,
        ai_gateway: AIGateway,
    ) -> None:
        self.vision = vision
        self.ocr = ocr
        self.market_data = market_data
        self.ai_gateway = ai_gateway

    def inspect_screenshot(self, raw_bytes: bytes) -> tuple[ScreenshotIntelligenceResult, str]:
        """Run OpenCV vision + Tesseract OCR and store screenshot encrypted at rest."""
        bgr, quality = self.vision.validate_and_decode(raw_bytes)
        screenshot_id, storage_filename = self.vision.store_encrypted(raw_bytes, quality.mime_type)
        enhanced = self.vision.normalize_and_enhance(bgr)
        visual = self.vision.extract_visual_elements(enhanced)
        ocr_res = self.ocr.extract(bgr)

        instrument = ocr_res.detected_instrument
        market = infer_market_class(instrument)
        timeframe = ocr_res.detected_timeframe

        missing: list[str] = []
        ambiguous: list[str] = []
        if not instrument:
            missing.append("Trading instrument could not be confidently extracted via OCR.")
        if not timeframe:
            missing.append("Chart timeframe could not be confidently extracted via OCR.")
        if not ocr_res.extracted_price_ticks:
            missing.append("Numeric price axis ticks were not clearly readable.")
        if visual.chart_type_guess == "unknown":
            ambiguous.append("Chart type (candlestick vs line) is ambiguous.")
        if ocr_res.prompt_injection_detected:
            ambiguous.append("Suspicious directive text detected in screenshot and neutralized by security filter.")
        spec = get_instrument_spec(instrument) if instrument else None
        if instrument and (spec is None or not spec.validated):
            ambiguous.append(f"Instrument '{instrument}' is not yet backed by a validated market-data adapter.")

        evidence: list[EvidenceItem] = [
            EvidenceItem(
                category=EvidenceCategory.VISUAL_OBSERVATION,
                source="opencv_vision_pipeline",
                statement=(
                    f"Detected {visual.chart_type_guess} layout ({quality.width}x{quality.height}), "
                    f"~{visual.estimated_candle_count} candle clusters, "
                    f"green={visual.green_candle_ratio:.4f}, red={visual.red_candle_ratio:.4f}, "
                    f"horizontal_lines={visual.detected_horizontal_lines}, "
                    f"trendlines={visual.detected_trendlines}."
                ),
                confidence=0.8 if not quality.is_low_resolution else 0.45,
                region_bbox=visual.chart_bbox,
            )
        ]
        if ocr_res.detected_instrument:
            evidence.append(
                EvidenceItem(
                    category=EvidenceCategory.OCR_EXTRACTED_TEXT,
                    source="tesseract_ocr",
                    statement=f"OCR identified instrument '{ocr_res.detected_instrument}'.",
                    confidence=ocr_res.instrument_confidence,
                )
            )
        if ocr_res.detected_timeframe:
            evidence.append(
                EvidenceItem(
                    category=EvidenceCategory.OCR_EXTRACTED_TEXT,
                    source="tesseract_ocr",
                    statement=f"OCR identified timeframe '{ocr_res.detected_timeframe}'.",
                    confidence=ocr_res.timeframe_confidence,
                )
            )
        if ocr_res.detected_indicators:
            evidence.append(
                EvidenceItem(
                    category=EvidenceCategory.OCR_EXTRACTED_TEXT,
                    source="tesseract_ocr",
                    statement=f"Visible indicator labels: {', '.join(ocr_res.detected_indicators)}.",
                    confidence=0.75,
                )
            )

        result = ScreenshotIntelligenceResult(
            screenshot_id=screenshot_id,
            quality=quality,
            visual_elements=visual,
            ocr=ocr_res,
            possible_instrument=instrument,
            possible_market=market,
            possible_timeframe=timeframe,
            extraction_confidences={
                "instrument": ocr_res.instrument_confidence,
                "timeframe": ocr_res.timeframe_confidence,
                "image_quality": 0.35 if quality.is_low_resolution or quality.is_cropped_suspected else 0.85,
            },
            missing_information=missing,
            unsupported_or_ambiguous=ambiguous,
            evidence=evidence,
        )
        return result, storage_filename

    def generate_trade_report(
        self,
        instrument: str | None = None,
        timeframe: str | None = None,
        screenshot: ScreenshotIntelligenceResult | None = None,
        candles: list[OHLCVCandle] | None = None,
        account_balance: float = 10000.0,
        risk_pct: float = 0.01,
    ) -> TradeDecisionReport:
        """Produce a complete 23-field evidence-based TradeDecisionReport.

        Never manufactures certainty: returns WAIT or NO TRADE when evidence is insufficient.
        """
        analysis_id = f"anl_{uuid.uuid4().hex[:16]}"
        now = datetime.now(UTC)

        resolved_inst = (instrument or (screenshot.possible_instrument if screenshot else None) or "UNKNOWN").upper()
        resolved_tf = (timeframe or (screenshot.possible_timeframe if screenshot else None) or "UNKNOWN").upper()
        spec = get_instrument_spec(resolved_inst) if resolved_inst != "UNKNOWN" else None
        resolved_market = spec.market if spec else infer_market_class(resolved_inst)

        supporting: list[EvidenceItem] = []
        contradictory: list[EvidenceItem] = []
        missing_info: list[str] = []
        indicator_evidence: list[str] = []

        if screenshot:
            supporting.extend(screenshot.evidence)
            missing_info.extend(screenshot.missing_information)
            if screenshot.quality.warnings:
                for w in screenshot.quality.warnings:
                    contradictory.append(
                        EvidenceItem(
                            category=EvidenceCategory.VISUAL_OBSERVATION,
                            source="image_quality_check",
                            statement=w,
                        )
                    )
            if screenshot.ocr.prompt_injection_detected:
                contradictory.append(
                    EvidenceItem(
                        category=EvidenceCategory.OCR_EXTRACTED_TEXT,
                        source="security_sanitizer",
                        statement="Embedded prompt-injection directive neutralized; untrusted text ignored.",
                    )
                )

        # Fetch deterministic OHLCV candles if not supplied and instrument is a validated Forex pair
        data_freshness = "No external OHLCV dataset attached (screenshot-only inspection)."
        if candles is None and spec is not None and spec.validated and resolved_tf != "UNKNOWN":
            candles = self.market_data.get_ohlcv(resolved_inst, timeframe=resolved_tf, count=120)
            data_freshness = (
                f"Deterministic Forex fixture feed ({len(candles)} {resolved_tf} candles; "
                "not live external broker data)."
            )
            supporting.append(
                EvidenceItem(
                    category=EvidenceCategory.DETERMINISTIC_CALCULATION,
                    source="market_data_service",
                    statement=f"Loaded {len(candles)} reproducible {resolved_tf} candles for {resolved_inst}.",
                )
            )
        elif candles is not None:
            data_freshness = f"Caller-supplied OHLCV series ({len(candles)} candles)."

        # If instrument/timeframe missing or no OHLCV candles -> strict WAIT / NO TRADE
        if resolved_inst == "UNKNOWN" or resolved_tf == "UNKNOWN" or not candles or len(candles) < 30:
            missing_info.append("Verified OHLCV history (>=30 candles) required for numerical trade setup.")
            ai_resp = self.ai_gateway.synthesize(
                {
                    "direction": TradeAction.NO_TRADE.value,
                    "instrument": resolved_inst,
                    "timeframe": resolved_tf,
                    "trend": "unknown",
                    "missing_information": missing_info,
                }
            )
            supporting.append(
                EvidenceItem(
                    category=EvidenceCategory.AI_INTERPRETATION,
                    source=f"{ai_resp.provider}:{ai_resp.model}",
                    statement=ai_resp.summary,
                )
            )
            return self._build_report(
                analysis_id=analysis_id,
                instrument=resolved_inst,
                market=resolved_market,
                timeframe=resolved_tf,
                direction=TradeAction.NO_TRADE,
                entry_zone=None,
                confirmation_trigger="Supply a clear chart with instrument/timeframe and verified OHLCV data.",
                stop_loss=None,
                tp1=None,
                tp2=None,
                tp3=None,
                rr=None,
                sizing={"status": "not_calculated", "reason": "No valid trade setup."},
                market_trend="Insufficient data",
                market_structure="Not evaluable without verified OHLCV candles.",
                indicator_evidence=indicator_evidence,
                supporting=supporting,
                contradictory=contradictory,
                invalidation=["Analysis incomplete due to missing instrument, timeframe, or OHLCV data."],
                alternative=ai_resp.alternative_scenario,
                freshness=data_freshness,
                confidence="Low (uncalibrated) — insufficient verified evidence; NO TRADE enforced.",
                missing=sorted(set(missing_info)),
                timestamp=now,
                ai_provider=ai_resp.provider,
                screenshot=screenshot,
            )

        # Deterministic quantitative + market structure analysis
        precision = spec.precision if spec else 5
        snap: IndicatorSnapshot = compute_indicators(candles, precision=precision)
        struct: MarketStructureResult = analyze_market_structure(candles)

        if snap.ema_20 is not None and snap.ema_50 is not None:
            indicator_evidence.append(f"EMA20={snap.ema_20}, EMA50={snap.ema_50}, close={snap.last_close}")
        if snap.rsi_14 is not None:
            indicator_evidence.append(f"RSI(14)={snap.rsi_14}")
        if snap.macd_histogram is not None:
            indicator_evidence.append(f"MACD_hist={snap.macd_histogram}")
        if snap.atr_14 is not None:
            indicator_evidence.append(f"ATR(14)={snap.atr_14}")
        indicator_evidence.append(f"Last candle pattern={snap.last_candle_pattern}")

        # Score directional confluence deterministically
        bull_score = 0
        bear_score = 0
        if struct.regime == "uptrend":
            bull_score += 2
            supporting.append(
                EvidenceItem(
                    category=EvidenceCategory.DETERMINISTIC_CALCULATION,
                    source="market_structure",
                    statement=f"Market structure regime is uptrend ({', '.join(struct.sequence_labels[-4:])}).",
                )
            )
        elif struct.regime == "downtrend":
            bear_score += 2
            supporting.append(
                EvidenceItem(
                    category=EvidenceCategory.DETERMINISTIC_CALCULATION,
                    source="market_structure",
                    statement=f"Market structure regime is downtrend ({', '.join(struct.sequence_labels[-4:])}).",
                )
            )
        else:
            contradictory.append(
                EvidenceItem(
                    category=EvidenceCategory.DETERMINISTIC_CALCULATION,
                    source="market_structure",
                    statement=f"Market structure is '{struct.regime}' (no directional dominance).",
                )
            )

        if snap.ema_20 is not None and snap.ema_50 is not None:
            if snap.last_close > snap.ema_20 > snap.ema_50:
                bull_score += 2
            elif snap.last_close < snap.ema_20 < snap.ema_50:
                bear_score += 2
            else:
                contradictory.append(
                    EvidenceItem(
                        category=EvidenceCategory.DETERMINISTIC_CALCULATION,
                        source="quantitative_engine",
                        statement="Price and EMA20/EMA50 alignment is mixed.",
                    )
                )

        if snap.rsi_14 is not None:
            if 50.0 <= snap.rsi_14 <= 68.0:
                bull_score += 1
            elif 32.0 <= snap.rsi_14 <= 50.0:
                bear_score += 1
            elif snap.rsi_14 > 70.0:
                contradictory.append(
                    EvidenceItem(
                        category=EvidenceCategory.DETERMINISTIC_CALCULATION,
                        source="quantitative_engine",
                        statement=f"RSI(14)={snap.rsi_14} is overbought; chasing long carries elevated risk.",
                    )
                )
            elif snap.rsi_14 < 30.0:
                contradictory.append(
                    EvidenceItem(
                        category=EvidenceCategory.DETERMINISTIC_CALCULATION,
                        source="quantitative_engine",
                        statement=f"RSI(14)={snap.rsi_14} is oversold; chasing short carries elevated risk.",
                    )
                )

        if snap.macd_histogram is not None:
            if snap.macd_histogram > 0:
                bull_score += 1
            elif snap.macd_histogram < 0:
                bear_score += 1

        # Low-resolution or cropped screenshot forces conservative WAIT
        low_quality_block = bool(
            screenshot and (screenshot.quality.is_low_resolution or screenshot.quality.is_cropped_suspected)
        )

        direction = TradeAction.WAIT
        if not low_quality_block and snap.atr_14 and snap.atr_14 > 0:
            if bull_score >= 4 and bear_score <= 1:
                direction = TradeAction.BUY
            elif bear_score >= 4 and bull_score <= 1:
                direction = TradeAction.SELL

        atr = snap.atr_14 or (snap.last_close * 0.002)
        entry_zone: PriceRange | None = None
        sl: float | None = None
        tp1: float | None = None
        tp2: float | None = None
        tp3: float | None = None
        rr: float | None = None
        invalidation: list[str] = []
        sizing: dict[str, object] = {}

        if direction == TradeAction.BUY:
            entry_low = round(snap.last_close - 0.25 * atr, precision)
            entry_high = round(snap.last_close + 0.10 * atr, precision)
            entry_zone = PriceRange(low=entry_low, high=entry_high)
            sl = round(snap.last_close - 1.5 * atr, precision)
            tp1 = round(snap.last_close + 2.25 * atr, precision)
            tp2 = round(snap.last_close + 3.5 * atr, precision)
            tp3 = round(snap.last_close + 4.5 * atr, precision)
            rr = compute_risk_reward(snap.last_close, sl, tp1)
            invalidation = [
                f"Close below {sl:.{precision}f} invalidates bullish setup.",
                "Bearish CHoCH below latest confirmed swing low.",
            ]
            confirm = (
                f"Wait for bullish candle close inside "
                f"[{entry_low:.{precision}f}, {entry_high:.{precision}f}] with RSI > 50."
            )
        elif direction == TradeAction.SELL:
            entry_low = round(snap.last_close - 0.10 * atr, precision)
            entry_high = round(snap.last_close + 0.25 * atr, precision)
            entry_zone = PriceRange(low=entry_low, high=entry_high)
            sl = round(snap.last_close + 1.5 * atr, precision)
            tp1 = round(snap.last_close - 2.25 * atr, precision)
            tp2 = round(snap.last_close - 3.5 * atr, precision)
            tp3 = round(snap.last_close - 4.5 * atr, precision)
            rr = compute_risk_reward(snap.last_close, sl, tp1)
            invalidation = [
                f"Close above {sl:.{precision}f} invalidates bearish setup.",
                "Bullish CHoCH above latest confirmed swing high.",
            ]
            confirm = (
                f"Wait for bearish candle close inside "
                f"[{entry_low:.{precision}f}, {entry_high:.{precision}f}] with RSI < 50."
            )
        else:
            confirm = "Hold off until trend, market structure, and momentum indicators align without quality warnings."
            invalidation = ["Setup not active; reassess after clear BOS or CHoCH on verified candles."]

        if sl is not None and spec is not None:
            risk_usd = round(account_balance * risk_pct, 2)
            sl_pips = max(1.0, abs(snap.last_close - sl) / spec.pip_size)
            pip_value_per_lot = 10.0 if spec.quote_currency == "USD" else 9.0
            est_lots = round(max(spec.min_lot, min(spec.max_lot, risk_usd / (sl_pips * pip_value_per_lot))), 2)
            sizing = {
                "account_balance": account_balance,
                "risk_pct": risk_pct,
                "max_risk_usd": risk_usd,
                "stop_distance_pips": round(sl_pips, 1),
                "estimated_lots": est_lots,
            }
        else:
            sizing = {"status": "not_applicable", "reason": f"Decision is {direction.value}."}

        ai_resp = self.ai_gateway.synthesize(
            {
                "direction": direction.value,
                "instrument": resolved_inst,
                "timeframe": resolved_tf,
                "trend": struct.regime,
                "missing_information": missing_info,
            }
        )
        supporting.append(
            EvidenceItem(
                category=EvidenceCategory.AI_INTERPRETATION,
                source=f"{ai_resp.provider}:{ai_resp.model}",
                statement=ai_resp.summary,
            )
        )

        conf_note = (
            f"Rule-based confluence (bull={bull_score}/6, bear={bear_score}/6). "
            "Not a calibrated statistical win probability; backtest & demo validation required."
        )

        return self._build_report(
            analysis_id=analysis_id,
            instrument=resolved_inst,
            market=resolved_market,
            timeframe=resolved_tf,
            direction=direction,
            entry_zone=entry_zone,
            confirmation_trigger=confirm,
            stop_loss=sl,
            tp1=tp1,
            tp2=tp2,
            tp3=tp3,
            rr=rr,
            sizing=sizing,
            market_trend=f"{struct.regime} (trend_strength={snap.trend_strength_score})",
            market_structure=(
                f"Regime={struct.regime}; swings={len(struct.swing_highs)}H/{len(struct.swing_lows)}L; "
                f"events={[e.event_type for e in struct.events] or ['none']}"
            ),
            indicator_evidence=indicator_evidence,
            supporting=supporting,
            contradictory=contradictory,
            invalidation=invalidation,
            alternative=ai_resp.alternative_scenario,
            freshness=data_freshness,
            confidence=conf_note,
            missing=sorted(set(missing_info)),
            timestamp=now,
            ai_provider=ai_resp.provider,
            screenshot=screenshot,
        )

    def _build_report(
        self,
        *,
        analysis_id: str,
        instrument: str,
        market: MarketClass,
        timeframe: str,
        direction: TradeAction,
        entry_zone: PriceRange | None,
        confirmation_trigger: str,
        stop_loss: float | None,
        tp1: float | None,
        tp2: float | None,
        tp3: float | None,
        rr: float | None,
        sizing: dict[str, object],
        market_trend: str,
        market_structure: str,
        indicator_evidence: list[str],
        supporting: list[EvidenceItem],
        contradictory: list[EvidenceItem],
        invalidation: list[str],
        alternative: str,
        freshness: str,
        confidence: str,
        missing: list[str],
        timestamp: datetime,
        ai_provider: str,
        screenshot: ScreenshotIntelligenceResult | None,
    ) -> TradeDecisionReport:
        counts: dict[str, int] = {}
        for item in (*supporting, *contradictory):
            counts[item.category.value] = counts.get(item.category.value, 0) + 1
        return TradeDecisionReport(
            analysis_id=analysis_id,
            instrument=instrument,
            market=market,
            timeframe=timeframe,
            direction=direction,
            entry_zone=entry_zone,
            confirmation_trigger=confirmation_trigger,
            stop_loss=stop_loss,
            take_profit_1=tp1,
            take_profit_2=tp2,
            take_profit_3=tp3,
            risk_reward_ratio=rr,
            position_sizing_estimate=sizing,
            market_trend=market_trend,
            market_structure=market_structure,
            indicator_evidence=indicator_evidence,
            supporting_observations=supporting,
            contradictory_observations=contradictory,
            invalidation_conditions=invalidation,
            alternative_scenario=alternative,
            data_freshness=freshness,
            confidence_and_uncertainty=confidence,
            missing_information=missing,
            analysis_timestamp=timestamp,
            evidence_summary_by_category=counts,
            ai_provider_used=ai_provider,
            screenshot_intelligence=screenshot,
        )
