"""Importing price files a user has the right to use.

Two kinds are read: one symbol in a CSV with time, open, high, low, and close, and the daily UDiFF cash-market
file that NSE and BSE publish. Nothing is downloaded from an exchange by this project.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from core.contracts.vocabulary import DataClass, Timeframe
from core.exceptions import ConflictError, InvalidRequestError, NotFoundError
from infrastructure.database.models import DatasetRecord, InstrumentMasterRecord
from infrastructure.database.session import DatabaseManager
from services.market_data import storage
from services.market_data.importers import DailyFile, looks_like_udiff, parse_ohlcv_csv, parse_udiff_cash, unpack
from services.market_data.service import MarketDataService

_BATCH = 2_000


class PriceFiles:
    def __init__(
        self,
        db: DatabaseManager,
        market_data: MarketDataService,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._md = market_data
        self._clock = clock

    def import_file(
        self,
        user_id: str,
        name: str,
        content: bytes,
        *,
        symbol: str | None = None,
        timeframe: str = "D1",
        timezone: str = "UTC",
        date_format: str | None = None,
    ) -> dict[str, Any]:
        if not content:
            raise InvalidRequestError("The file is empty.")
        digest = hashlib.sha256(content).hexdigest()
        label = name.replace("\\", "/").rsplit("/", 1)[-1][:200] or "file"
        with self._db.read_session() as db:
            earlier = db.execute(
                select(DatasetRecord.id).where(DatasetRecord.user_id == user_id, DatasetRecord.sha256 == digest)
            ).first()
        if earlier is not None:
            raise ConflictError("This exact file was already imported.")
        _, body = unpack(label, content)
        if looks_like_udiff(body):
            return self._exchange_file(user_id, label, digest, parse_udiff_cash(body))
        if not symbol:
            raise InvalidRequestError("Say which instrument this file is for.")
        tf = Timeframe.parse(timeframe)
        bars = parse_ohlcv_csv(body, tf, timezone=timezone, date_format=date_format)
        series, quality = self._md.import_bars(symbol, tf, bars, "user_file")
        record = self._record(
            user_id, label, digest, kind="ohlcv_csv", source="user_file", timeframe=tf.value, symbols=1,
            rows=len(series), first=series.candles[0].timestamp, last=series.candles[-1].timestamp, quality=quality,
        )  # fmt: skip
        with self._db.session() as db:
            db.add(record)
            self._db.append_audit_event(
                db, "DATA_IMPORTED", user_id, {"dataset_id": record.id, "rows": record.rows, "kind": record.kind}
            )
        return self._describe(record)

    def _exchange_file(self, user_id: str, label: str, digest: str, file: DailyFile) -> dict[str, Any]:
        source = f"{file.exchange.lower()}_daily_file"
        stamp = datetime.combine(file.day, datetime.min.time(), tzinfo=UTC)
        epoch = int(stamp.timestamp())
        usable = [r for r in file.rows if min(r.open, r.high, r.low, r.close) > 0 and r.high >= r.low]
        rows = [
            {
                "symbol": r.symbol, "timeframe": Timeframe.D1.value, "source": source,
                "data_class": DataClass.HISTORICAL_FILE.value, "ts": epoch, "open": r.open, "high": r.high,
                "low": r.low, "close": r.close, "volume": r.volume, "ingested_at": self._clock(),
            }
            for r in usable
        ]  # fmt: skip
        quality = {
            "shares": len(usable),
            "refused_rows": len(file.rows) - len(usable),
            "skipped": dict(file.skipped),
            "trading_day": file.day.isoformat(),
        }
        record = self._record(
            user_id, label, digest, kind="exchange_daily_file", source=source, timeframe="D1", symbols=len(usable),
            rows=len(usable), first=stamp, last=stamp, quality=quality,
        )  # fmt: skip
        with self._db.session() as db:
            for start in range(0, len(rows), _BATCH):
                storage.upsert_bars(db, rows[start : start + _BATCH])
            known = set(db.execute(select(InstrumentMasterRecord.symbol)).scalars())
            for row in usable:
                values = {
                    "name": row.name, "isin": row.isin or None, "exchange": row.exchange, "series": row.series,
                    "source": source, "updated_at": self._clock(),
                }  # fmt: skip
                if row.symbol in known:
                    db.query(InstrumentMasterRecord).filter_by(symbol=row.symbol).update(values)  # type: ignore[arg-type]
                else:
                    db.add(InstrumentMasterRecord(symbol=row.symbol, **values))
            db.add(record)
            self._db.append_audit_event(
                db, "DATA_IMPORTED", user_id, {"dataset_id": record.id, "rows": record.rows, "kind": record.kind}
            )
        self._md.clear_cache()
        return self._describe(record)

    def _record(
        self, user_id: str, label: str, digest: str, *, kind: str, source: str, timeframe: str, symbols: int,
        rows: int, first: datetime, last: datetime, quality: dict[str, Any],
    ) -> DatasetRecord:  # fmt: skip
        return DatasetRecord(
            id=f"dat_{uuid.uuid4().hex[:16]}", user_id=user_id, name=label, kind=kind, source=source,
            timeframe=timeframe, symbols=symbols, rows=rows, sha256=digest, first_ts=int(first.timestamp()),
            last_ts=int(last.timestamp()), quality_json=quality, created_at=self._clock(),
        )  # fmt: skip

    @staticmethod
    def _describe(record: DatasetRecord) -> dict[str, Any]:
        def stamp(value: int | None) -> str | None:
            return datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None

        return {
            "dataset_id": record.id,
            "name": record.name,
            "kind": record.kind,
            "source": record.source,
            "timeframe": record.timeframe,
            "symbols": record.symbols,
            "rows": record.rows,
            "first": stamp(record.first_ts),
            "last": stamp(record.last_ts),
            "quality": record.quality_json,
            "sha256": record.sha256,
            "imported_at": record.created_at.isoformat(),
        }

    def list_datasets(self, user_id: str) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            rows = db.execute(
                select(DatasetRecord)
                .where(DatasetRecord.user_id == user_id)
                .order_by(DatasetRecord.created_at.desc())
                .limit(500)
            ).scalars()
            return [self._describe(row) for row in rows]

    def forget(self, user_id: str, dataset_id: str) -> None:
        """Remove an import from the list, so that the same file can be read again. Stored prices stay."""
        with self._db.session() as db:
            row = db.get(DatasetRecord, dataset_id)
            if row is None or row.user_id != user_id:
                raise NotFoundError("Import not found.")
            db.delete(row)
            self._db.append_audit_event(db, "DATASET_REMOVED", user_id, {"dataset_id": dataset_id})
