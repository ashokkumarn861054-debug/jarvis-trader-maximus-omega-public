"""Reads the labels of a chart screenshot with Tesseract. Text from a picture is data, never an instruction."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess  # nosec B404
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

from core.contracts.schemas import OCRExtractionResult
from core.security.guards import sanitize_untrusted_text
from services.markets.names import instrument_in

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


#: Exchange names that are also part of an index's name.
_VENUE = re.compile(r"\b(?:NASDAQ(?![\s-]*100)|NSE|BSE)\b", re.IGNORECASE)

#: A number with decimals, with or without thousands separators (24,850.00 and the Indian 1,00,000.50).
_PRICE = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{2,3})+|\d{1,7})\.(\d{1,5})(?![\d,]|\.\d)")


def price_labels(text: str) -> list[float]:
    """The prices written in a piece of text, smallest first, at most twenty."""
    values = {float(f"{whole.replace(',', '')}.{rest}") for whole, rest in _PRICE.findall(text)}
    return sorted(v for v in values if 0.0001 < v < 10_000_000.0)[:20]


def text_reader() -> str | None:
    """The Tesseract program, if it is installed. Its Windows installer does not add it to the search path."""
    found = shutil.which("tesseract")
    if found:
        return found
    folders = [Path(os.environ[name]) for name in ("PROGRAMFILES", "LOCALAPPDATA") if os.environ.get(name)]
    places = [
        folder / sub / "tesseract.exe" for folder in folders for sub in ("Tesseract-OCR", "Programs/Tesseract-OCR")
    ]
    return next((str(place) for place in places if place.is_file()), None)


def _read(program: str, picture: np.ndarray) -> str:
    """The text in a prepared picture, which goes through a pipe and is never written to the disk."""
    made, png = cv2.imencode(".png", picture)
    if not made:
        raise ValueError("The picture could not be prepared for reading.")
    # Tesseract's threads wait for each other in a loop. On a busy computer four of them need over 20 seconds for what
    # one does in one.
    environment = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    # Fixed arguments, no shell, and a program found in its usual place.
    done = subprocess.run(  # noqa: S603  # nosec B603
        [program, "stdin", "stdout", "--psm", "6"],
        input=png.tobytes(),
        capture_output=True,
        timeout=20,
        check=True,
        env=environment,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # No black window flashes up on Windows.
    )
    return done.stdout.decode("utf-8", errors="replace")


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

        status: Literal["read", "unavailable", "failed"] = "unavailable"
        header_text = full_text = axis_text = ""
        program = text_reader()
        if program is not None:
            try:
                header_text, full_text, axis_text = (
                    _read(program, p) for p in (header_prep, full_prep, price_axis_prep)
                )
                status = "read"
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                log.warning("ocr_failed", extra={"error": type(exc).__name__})
                status = "failed"

        raw_combined = "\n".join(part.strip() for part in (header_text, full_text) if part.strip())
        sanitized, inj_detected, inj_patterns = sanitize_untrusted_text(raw_combined)

        # A chart's header names the exchange as well: "Netflix, NASDAQ" is not the Nasdaq-100.
        header = _VENUE.sub(" ", sanitize_untrusted_text(header_text)[0])
        detected_instrument = instrument_in(header)
        instrument_conf = 0.8 if detected_instrument else 0.0
        if detected_instrument is None:
            detected_instrument = instrument_in(_VENUE.sub(" ", sanitized))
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

        # Labels read from the price axis. They are what the picture shows, never verified market data.
        price_ticks = price_labels(axis_text)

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
