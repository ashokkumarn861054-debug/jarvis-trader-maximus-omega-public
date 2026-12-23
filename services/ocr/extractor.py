"""Tesseract OCR adapter with structured chart metadata extraction and prompt-injection defense."""

from __future__ import annotations

import re

import cv2
import numpy as np
import pytesseract

from core.contracts.schemas import MarketClass, OCRExtractionResult
from core.security.guards import sanitize_untrusted_text

KNOWN_INSTRUMENTS: dict[str, MarketClass] = {
    "EURUSD": MarketClass.FOREX,
    "GBPUSD": MarketClass.FOREX,
    "USDJPY": MarketClass.FOREX,
    "AUDUSD": MarketClass.FOREX,
    "USDCAD": MarketClass.FOREX,
    "USDCHF": MarketClass.FOREX,
    "EURGBP": MarketClass.FOREX,
    "NZDUSD": MarketClass.FOREX,
    "EURJPY": MarketClass.FOREX,
    "GBPJPY": MarketClass.FOREX,
    "XAUUSD": MarketClass.COMMODITIES,
    "XAGUSD": MarketClass.COMMODITIES,
    "WTICOUSD": MarketClass.COMMODITIES,
    "BTCUSD": MarketClass.CRYPTO,
    "ETHUSD": MarketClass.CRYPTO,
    "BTCUSDT": MarketClass.CRYPTO,
    "ETHUSDT": MarketClass.CRYPTO,
    "SPX": MarketClass.INDICES,
    "US500": MarketClass.INDICES,
    "NAS100": MarketClass.INDICES,
    "SPY": MarketClass.ETFS,
    "QQQ": MarketClass.ETFS,
    "AAPL": MarketClass.STOCKS,
    "MSFT": MarketClass.STOCKS,
    "NVDA": MarketClass.STOCKS,
    "TSLA": MarketClass.STOCKS,
}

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

        try:
            header_text = pytesseract.image_to_string(header_prep, config="--psm 6")
            full_text = pytesseract.image_to_string(full_prep, config="--psm 6")
            axis_text = pytesseract.image_to_string(price_axis_prep, config="--psm 6")
        except Exception:
            header_text, full_text, axis_text = "", "", ""

        raw_combined = "\n".join(part.strip() for part in (header_text, full_text) if part.strip())
        sanitized, inj_detected, inj_patterns = sanitize_untrusted_text(raw_combined)

        # Normalize slash pairs like EUR/USD -> EURUSD
        compact_upper = re.sub(r"[/\-_]", "", sanitized.upper())

        detected_instrument: str | None = None
        instrument_conf = 0.0
        for symbol in KNOWN_INSTRUMENTS:
            if re.search(rf"\b{re.escape(symbol)}\b", compact_upper):
                detected_instrument = symbol
                instrument_conf = 0.85 if symbol in re.sub(r"[/\-_]", "", header_text.upper()) else 0.70
                break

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


def infer_market_class(instrument: str | None) -> MarketClass:
    if not instrument:
        return MarketClass.UNKNOWN
    return KNOWN_INSTRUMENTS.get(instrument.upper(), MarketClass.UNKNOWN)
