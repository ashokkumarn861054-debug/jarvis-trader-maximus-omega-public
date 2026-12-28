"""Reads the labels of a chart screenshot with Tesseract. Text from a picture is data, never an instruction."""

from __future__ import annotations

import logging
import re

import cv2
import numpy as np
import pytesseract

from core.contracts.schemas import OCRExtractionResult
from core.security.guards import sanitize_untrusted_text
from services.agents.planner import find_instrument

log = logging.getLogger(__name__)

TIMEFRAME_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(1m|M1|1\s*min)\b", re.IGNORECASE), "M1"),
    (re.compile(r"\b(5m|M5|5\s*min)\b", re.IGNORECASE), "M5"),
    (re.compile(r"\b(15m|M15|15\s*min)\b", re.IGNORECASE), "M15"),
    (re.compile(r"\b(30m|M30|30\s*min)\b", re.IGNORECASE), "M30"),
    (re.compile(r"\b(1h|H1|60m|1\s*hour)\b", re.IGNORECASE), "H1"),
    (re.compile(r"\b(4h|H4|4\s*hour)\b", re.IGNORECASE), "H4"),
    (re.compile(r"\b(1D|D1|Daily)\b", re.IGNORECASE), "D1"),
    (re.compile(r"\b(1W|W1|Weekly)\b", re.IGNORECASE), "W1"),
)

BROKERS: tuple[str, ...] = (
    "TradingView",
    "OANDA",
    "FXCM",
    "MetaTrader",
    "Binance",
    "Coinbase",
    "Interactive Brokers",
    "NASDAQ",
    "NYSE",
    "PEPPERSTONE",
    "IG",
)

INDICATORS: tuple[str, ...] = (
    "EMA",
    "SMA",
    "RSI",
    "MACD",
    "ATR",
    "BOLLINGER",
    "BB",
    "STOCH",
    "VWAP",
    "VOLUME",
    "ICHIMOKU",
    "ADX",
)

ANNOTATION_KEYWORDS: tuple[str, ...] = (
    "ENTRY",
    "STOP LOSS",
    "SL",
    "TAKE PROFIT",
    "TP1",
    "TP2",
    "SUPPORT",
    "RESISTANCE",
    "BOS",
    "CHOCH",
    "FVG",
)


class ChartOCRExtractor:
    """Runs Tesseract OCR on preprocessed chart regions and parses structured chart labels."""

    def _prepare_for_ocr(self, bgr: np.ndarray) -> np.ndarray:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        if float(gray.mean()) < 110.0:
            gray = cv2.bitwise_not(gray)
        h, w = gray.shape[:2]
        if w < 1200:
            scale = min(2.0, 1200.0 / max(w, 1))
            gray = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_CUBIC)
        _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        return thresh

    def extract(self, bgr: np.ndarray) -> OCRExtractionResult:
        h, w = bgr.shape[:2]
        full_prep = self._prepare_for_ocr(bgr)
        header_prep = self._prepare_for_ocr(bgr[0 : max(40, int(h * 0.22)), 0:w])
        price_axis_prep = self._prepare_for_ocr(bgr[0:h, int(w * 0.80) : w])

        status = "read"
        try:
            header_text = pytesseract.image_to_string(header_prep, config="--psm 6", timeout=20)
            full_text = pytesseract.image_to_string(full_prep, config="--psm 6", timeout=20)
            axis_text = pytesseract.image_to_string(price_axis_prep, config="--psm 6", timeout=20)
        except pytesseract.TesseractNotFoundError:
            header_text, full_text, axis_text, status = "", "", "", "unavailable"
        except Exception as exc:
            log.warning("ocr_failed", extra={"error": type(exc).__name__})
            header_text, full_text, axis_text, status = "", "", "", "failed"

        raw_combined = "\n".join(part.strip() for part in (header_text, full_text) if part.strip())
        sanitized, inj_detected, inj_patterns = sanitize_untrusted_text(raw_combined)

        # EUR/USD and EUR-USD are written as EURUSD before looking the name up.
        header = re.sub(r"(?<=[A-Za-z])[/\-_](?=[A-Za-z])", "", sanitize_untrusted_text(header_text)[0])
        everything = re.sub(r"(?<=[A-Za-z])[/\-_](?=[A-Za-z])", "", sanitized)
        detected_instrument = find_instrument(header)
        instrument_conf = 0.8 if detected_instrument else 0.0
        if detected_instrument is None:
            detected_instrument = find_instrument(everything)
            instrument_conf = 0.5 if detected_instrument else 0.0

        detected_tf: str | None = None
        tf_conf = 0.0
        for pattern, canonical_tf in TIMEFRAME_PATTERNS:
            if pattern.search(header_text):
                detected_tf = canonical_tf
                tf_conf = 0.85
                break
        if detected_tf is None:
            for pattern, canonical_tf in TIMEFRAME_PATTERNS:
                if pattern.search(sanitized):
                    detected_tf = canonical_tf
                    tf_conf = 0.65
                    break

        detected_broker: str | None = None
        for broker in BROKERS:
            if re.search(rf"\b{re.escape(broker)}\b", sanitized, re.IGNORECASE):
                detected_broker = broker
                break

        found_indicators: list[str] = []
        for ind in INDICATORS:
            if re.search(rf"\b{re.escape(ind)}\b", sanitized, re.IGNORECASE):
                found_indicators.append(ind)

        found_annotations: list[str] = []
        for ann in ANNOTATION_KEYWORDS:
            if re.search(rf"\b{re.escape(ann)}\b", sanitized, re.IGNORECASE):
                found_annotations.append(ann)

        # Extract numeric price ticks strictly from price axis OCR (never presented as verified market data)
        raw_nums = re.findall(r"\b\d{1,6}\.\d{2,5}\b", axis_text)
        price_ticks: list[float] = []
        for token in raw_nums:
            try:
                val = float(token)
                if 0.0001 < val < 1_000_000.0 and val not in price_ticks:
                    price_ticks.append(val)
            except ValueError:
                continue
        price_ticks = sorted(price_ticks)[:20]

        return OCRExtractionResult(
            status=status,
            raw_text=raw_combined[:4000],
            sanitized_text=sanitized[:4000],
            prompt_injection_detected=inj_detected,
            injection_patterns_matched=inj_patterns,
            detected_instrument=detected_instrument,
            instrument_confidence=instrument_conf,
            detected_timeframe=detected_tf,
            timeframe_confidence=tf_conf,
            detected_exchange_or_broker=detected_broker,
            detected_indicators=sorted(set(found_indicators)),
            extracted_price_ticks=price_ticks,
            extracted_annotations=sorted(set(found_annotations)),
        )

