"""Chart screenshots a person uploads.

A picture is measured, interpreted, and compared with real prices, and the three are kept apart. It cannot say where
the price will go, so nothing here gives a buy or sell view.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select

from core.contracts.vocabulary import Timeframe
from core.exceptions import NotFoundError
from infrastructure.database.models import AnalysisRecord, ScreenshotRecord
from infrastructure.database.session import DatabaseManager
from services.accounts.service import remove_files
from services.market_data.service import MarketDataService
from services.markets.instruments import get_instrument
from services.markets.names import instruments_in
from services.ocr.extractor import ChartOCRExtractor
from services.vision.annotator import render_annotated_chart
from services.vision.pipeline import VisionPipeline
from services.vision.reading import USUAL, ChartReader, read_chart

NOTE = (
    "A picture says what was, not where the price will go. Only the comparison rests on market data; the rest is read "
    "from the picture by fixed rules."
)
_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


class ScreenshotService:
    def __init__(
        self,
        db: DatabaseManager,
        storage_dir: Path,
        pipeline: VisionPipeline,
        clock: Callable[[], datetime],
        market_data: MarketDataService | None = None,
    ) -> None:
        self._db, self._dir, self._clock = db, storage_dir, clock
        self._pipeline = pipeline
        self._ocr = ChartOCRExtractor()
        self._reader = ChartReader(
            None if market_data is None
            else lambda symbol, frame, count: market_data.with_unfinished_bar(
                market_data.get_candles(symbol, frame, count, allow_simulated=False)
            )
        )  # fmt: skip

    def annotate(self, raw: bytes) -> bytes:
        """The picture with what was read drawn on it. Prices from outside have no part in it."""
        bgr, _ = self._pipeline.validate_and_decode(raw)
        reading = read_chart(bgr)
        return render_annotated_chart(bgr, reading, self._reader.report(reading, [], [])["zones"])

    def analyze(
        self, user_id: str, raw: bytes, *, instrument: str | None = None, timeframe: str | None = None
    ) -> dict[str, Any]:
        bgr, quality = self._pipeline.validate_and_decode(raw)
        enhanced = self._pipeline.normalize_and_enhance(bgr)
        elements = self._pipeline.extract_visual_elements(enhanced)
        text = self._ocr.extract(enhanced)
        chosen = get_instrument(instrument).symbol if instrument else None
        chart = read_chart(bgr)
        named = [text.detected_instrument] if text.detected_instrument else []
        others = [*chart.names, *named, *instruments_in(text.sanitized_text)]
        symbols = [chosen] if chosen else list(dict.fromkeys(others))[:3]
        read_size = text.detected_timeframe
        sizes = [Timeframe.parse(size) for size in (timeframe or read_size,) if size]
        if timeframe is None:
            sizes = list(dict.fromkeys([*sizes, *USUAL]))
        reading = self._reader.report(
            chart, symbols, sizes, frame_read=read_size if timeframe is None else None
        )  # fmt: skip
        found = reading["market"] if "likeness" in reading["market"] else None
        symbol = chosen or (found["instrument"] if found else symbols[0] if symbols else None)
        frame = timeframe or (found["timeframe"] if found else read_size)
        screenshot_id, filename = self._pipeline.store_encrypted(raw, quality.mime_type)
        missing = []
        if text.status != "read":
            missing.append("The text in the picture could not be read, because the text reader is not available.")
        if symbol is None:
            missing.append("No known instrument was found in the picture. Choose it yourself.")
        if frame is None:
            missing.append("No bar size was found in the picture.")
        warnings = list(quality.warnings)
        if text.prompt_injection_detected:
            warnings.append("The picture contains text that reads like instructions. It was removed and not followed.")
        report = {
            "analysis_id": f"shot_{uuid.uuid4().hex[:20]}",
            "screenshot_id": screenshot_id,
            "created_at": self._clock().isoformat(),
            "instrument": symbol,
            "instrument_from": "you" if chosen else "prices" if found else "picture" if symbol else None,
            "instrument_confidence": 1.0 if chosen else found["likeness"] if found else text.instrument_confidence,
            "timeframe": frame,
            "timeframe_from": "you" if timeframe else "prices" if found else "picture" if frame else None,
            "timeframe_confidence": 1.0 if timeframe else found["likeness"] if found else text.timeframe_confidence,
            "reading": reading,
            "quality": quality.model_dump(mode="json"),
            "picture": elements.model_dump(mode="json"),
            "text": {
                "status": text.status,
                "instruments": list(dict.fromkeys(others))[:5],
                "timeframe": text.detected_timeframe,
                "found": text.sanitized_text[:2_000],
                "prompt_injection_detected": text.prompt_injection_detected,
                "exchange_or_broker": text.detected_exchange_or_broker,
                "indicators": text.detected_indicators,
                "annotations": text.extracted_annotations,
                "price_labels": text.extracted_price_ticks,
            },
            "direction": None,
            "missing": missing,
            "warnings": warnings,
            "note": NOTE,
        }
        with self._db.session() as db:
            db.add(
                ScreenshotRecord(
                    id=screenshot_id,
                    user_id=user_id,
                    storage_filename=filename,
                    mime_type=quality.mime_type,
                    sha256=quality.sha256,
                    size_bytes=quality.file_size_bytes,
                    encrypted=True,
                    created_at=self._clock(),
                )  # fmt: skip
            )
            db.add(
                AnalysisRecord(
                    id=report["analysis_id"],
                    user_id=user_id,
                    screenshot_id=screenshot_id,
                    instrument=symbol or "-",
                    timeframe=frame or "-",
                    direction="not_judged",
                    report_json=report,
                    created_at=self._clock(),
                )  # fmt: skip
            )
        return report

    def list(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        query = (
            select(AnalysisRecord)
            .where(AnalysisRecord.user_id == user_id, AnalysisRecord.screenshot_id.is_not(None))
            .order_by(AnalysisRecord.created_at.desc())
            .limit(limit)
        )
        with self._db.read_session() as db:
            return [r.report_json for r in db.execute(query).scalars()]

    def _owned(self, user_id: str, screenshot_id: str) -> tuple[str, str]:
        with self._db.read_session() as db:
            row = db.get(ScreenshotRecord, screenshot_id)
            if row is None or row.user_id != user_id:
                raise NotFoundError("There is no screenshot with that id.")
            return row.storage_filename, row.mime_type

    def image(self, user_id: str, screenshot_id: str) -> tuple[bytes, str]:
        filename, mime = self._owned(user_id, screenshot_id)
        return self._pipeline.load_decrypted(screenshot_id, filename), mime

    def remove(self, user_id: str, screenshot_id: str) -> None:
        filename, _ = self._owned(user_id, screenshot_id)
        with self._db.session() as db:
            db.execute(delete(AnalysisRecord).where(AnalysisRecord.screenshot_id == screenshot_id))
            db.execute(delete(ScreenshotRecord).where(ScreenshotRecord.id == screenshot_id))
        remove_files(self._dir, [filename])
