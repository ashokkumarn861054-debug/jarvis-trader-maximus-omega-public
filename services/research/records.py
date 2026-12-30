"""What an experiment leaves behind: the exact prices it used, and each look at data that was kept unseen.

Prices are kept so that a result can be checked after its source has corrected its history or gone away. Looks are kept
because unseen data wears out: whoever tries thirty ideas on the same "unseen" year and keeps the best one has fitted
that year, even though no single test ever used it for tuning.
"""

from __future__ import annotations

import hashlib
import json
import zlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.contracts.market import CandleSeries, DataClass, PriceKind, Timeframe
from core.contracts.schemas import OHLCVCandle
from infrastructure.database.models import DataSnapshotRecord, HoldoutLookRecord

#: Two tests share their unseen data when at least this much of the new one was already looked at.
_SHARED = 0.5


def data_fingerprint(series: Sequence[CandleSeries]) -> str:
    digest = hashlib.sha256()
    for s in series:
        digest.update(f"{s.symbol}|{s.timeframe.value}|{s.source}|".encode())
        for values in (s.epochs, s.opens, s.highs, s.lows, s.closes, s.volumes):
            digest.update(np.ascontiguousarray(values).tobytes())
    return digest.hexdigest()


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def settings_mark(strategy: str, settings: Mapping[str, Any]) -> str:
    """The same strategy with the same settings always has the same mark."""
    return fingerprint({"strategy": strategy, "settings": {k: _plain(v) for k, v in settings.items()}})


def _plain(value: Any) -> Any:
    return float(value) if isinstance(value, int) and not isinstance(value, bool) else value


# Prices -------------------------------------------------------------------------------------------------------


def keep_prices(db: Session, series: Sequence[CandleSeries]) -> list[str]:
    """Store each price history once and return the names under which it can be read again."""
    marks = []
    for item in series:
        mark = data_fingerprint([item])
        marks.append(mark)
        if db.get(DataSnapshotRecord, mark) is not None:
            continue
        try:
            with db.begin_nested():
                db.add(_packed(mark, item))
        except IntegrityError:  # Another request stored the same prices a moment ago.
            continue
    return marks


def _packed(mark: str, item: CandleSeries) -> DataSnapshotRecord:
    epochs = item.epochs
    columns = [item.opens, item.highs, item.lows, item.closes, item.volumes]
    if item.taker_buy_volume is not None:
        columns.append(np.asarray(item.taker_buy_volume, dtype=np.float64))
    raw = epochs.astype("<i8").tobytes() + b"".join(np.asarray(c, dtype="<f8").tobytes() for c in columns)
    return DataSnapshotRecord(
        fingerprint=mark, symbol=item.symbol, timeframe=item.timeframe.value, source=item.source,
        data_class=item.data_class.value, bars=len(item), first_ts=int(epochs[0]), last_ts=int(epochs[-1]),
        details_json={
            "retrieved_at": item.retrieved_at.isoformat(), "has_volume": item.has_volume, "adjusted": item.adjusted,
            "notes": list(item.notes), "quality": item.quality, "columns": len(columns),
            "price_kind": item.price_kind.value, "currency": item.currency, "timezone": item.timezone,
            "source_symbol": item.source_symbol, "steps": list(item.steps),
        },
        content=zlib.compress(raw, 6),
    )  # fmt: skip


def stored_prices(db: Session, mark: str) -> CandleSeries | None:
    """The prices exactly as they were, or ``None`` when they were not kept or do not match their fingerprint."""
    row = db.get(DataSnapshotRecord, mark)
    if row is None:
        return None
    raw, count, details = zlib.decompress(row.content), row.bars, row.details_json
    epochs = np.frombuffer(raw, dtype="<i8", count=count)
    numbers = np.frombuffer(raw, dtype="<f8", offset=8 * count).reshape(details["columns"], count)
    candles = tuple(
        OHLCVCandle(timestamp=datetime.fromtimestamp(int(t), UTC), open=o, high=h, low=low, close=c, volume=v)
        for t, o, h, low, c, v in zip(epochs, *numbers[:5].tolist(), strict=True)
    )
    series = CandleSeries(
        symbol=row.symbol, timeframe=Timeframe(row.timeframe), candles=candles, source=row.source,
        data_class=DataClass(row.data_class), retrieved_at=datetime.fromisoformat(details["retrieved_at"]),
        has_volume=details["has_volume"], adjusted=details["adjusted"], notes=tuple(details["notes"]),
        quality=details["quality"],
        # Prices that an older version kept do not say these.
        price_kind=PriceKind(details.get("price_kind", PriceKind.LAST)), currency=details.get("currency"),
        timezone=details.get("timezone"), source_symbol=details.get("source_symbol"),
        steps=tuple(details.get("steps", ())),
        taker_buy_volume=tuple(numbers[5].tolist()) if details["columns"] > 5 else None,
    )  # fmt: skip
    return series if data_fingerprint([series]) == mark else None


# Looks at unseen data -----------------------------------------------------------------------------------------


def earlier_looks(db: Session, user_id: str, series: CandleSeries, first: int) -> dict[str, float]:
    """Settings that this person already judged on the bars from ``first`` on, with the Sharpe ratio they showed."""
    epochs = series.epochs
    begin, end = int(epochs[first]), int(epochs[-1])
    rows = db.execute(
        select(HoldoutLookRecord)
        .where(
            HoldoutLookRecord.user_id == user_id, HoldoutLookRecord.instrument == series.symbol,
            HoldoutLookRecord.timeframe == series.timeframe.value, HoldoutLookRecord.first_ts < end,
            HoldoutLookRecord.last_ts > begin,
        )
        .order_by(HoldoutLookRecord.id)
    ).scalars()  # fmt: skip
    span = max(1, end - begin)
    return {
        row.settings_fingerprint: row.sharpe
        for row in rows
        if (min(end, row.last_ts) - max(begin, row.first_ts)) / span >= _SHARED
    }


def note_look(
    db: Session, user_id: str, series: CandleSeries, first: int, *, strategy: str, settings: Mapping[str, Any],
    sharpe: float, experiment_id: str, now: datetime,
) -> None:  # fmt: skip
    epochs = series.epochs
    db.add(
        HoldoutLookRecord(
            user_id=user_id, instrument=series.symbol, timeframe=series.timeframe.value, strategy=strategy,
            settings_fingerprint=settings_mark(strategy, settings), experiment_id=experiment_id,
            first_ts=int(epochs[first]), last_ts=int(epochs[-1]), sharpe=sharpe, created_at=now,
        )
    )  # fmt: skip
