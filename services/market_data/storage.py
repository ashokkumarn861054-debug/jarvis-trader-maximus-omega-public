"""Stored bars in the application database."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Table, and_, delete, func, not_, or_, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from core.contracts.market import CandleSeries, Timeframe
from core.contracts.schemas import OHLCVCandle
from core.contracts.vocabulary import DataClass
from infrastructure.database.models import CandleRecord

_BATCH = 500

#: Bars that builds of 28 December 2026 stored under rules which have changed since: currency rates averaged over
#: many central banks, and Kraken weeks that start on a Thursday. They stay in the table but are never read.
_RETIRED = or_(
    CandleRecord.source == "frankfurter", and_(CandleRecord.source == "kraken", CandleRecord.timeframe == "W1")
)


@dataclass(frozen=True)
class Coverage:
    symbol: str
    timeframe: str
    source: str
    data_class: str
    bars: int
    first: datetime
    last: datetime

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "source": self.source,
            "data_class": self.data_class,
            "bars": self.bars,
            "first_bar": self.first.isoformat(),
            "last_bar": self.last.isoformat(),
        }


def _batches(rows: Sequence[dict[str, Any]]) -> Iterator[Sequence[dict[str, Any]]]:
    for start in range(0, len(rows), _BATCH):
        yield rows[start : start + _BATCH]


def upsert_bars(db: Session, rows: Sequence[dict[str, Any]]) -> int:
    """Insert bars, updating any that already exist for the same symbol, timeframe, source, and time."""
    if not rows:
        return 0
    table = CandleRecord.__table__
    if not isinstance(table, Table):
        raise TypeError("The candle table is not a table.")
    dialect = db.get_bind().dialect.name
    insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
    now = datetime.now(UTC)
    for batch in _batches([{**row, "ingested_at": now} for row in rows]):
        statement = insert(table).values(list(batch))
        update = {
            name: statement.excluded[name]
            for name in ("open", "high", "low", "close", "volume", "data_class", "ingested_at")
        }
        db.execute(statement.on_conflict_do_update(index_elements=["symbol", "timeframe", "source", "ts"], set_=update))
    return len(rows)


def save_series(db: Session, series: CandleSeries) -> int:
    """Store completed bars. Simulated prices are never stored next to market data."""
    if not series.is_real:
        return 0
    return upsert_bars(
        db,
        [
            {
                "symbol": series.symbol,
                "timeframe": series.timeframe.value,
                "source": series.source,
                "data_class": series.data_class.value,
                "ts": int(c.timestamp.timestamp()),
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
            }
            for c in series.candles
        ],
    )


#: A source corrects a price by less than this. A split changes it by far more.
_RESTATED = 0.02


def restated_by(db: Session, series: CandleSeries) -> float | None:
    """By how much the source changed prices that it had sent before, which it does after a split or a bonus issue.

    The oldest bars that both have are compared, because such a change reaches back to the first bar.
    """
    closes = {int(c.timestamp.timestamp()): c.close for c in series.candles}
    if not closes:
        return None
    query = (
        select(CandleRecord.ts, CandleRecord.close)
        .where(*_same(series), CandleRecord.ts >= min(closes))
        .order_by(CandleRecord.ts)
        .limit(5)
    )
    ratios = sorted(closes[ts] / close for ts, close in db.execute(query) if ts in closes and close > 0)
    if not ratios or ratios[-1] / ratios[0] - 1.0 > _RESTATED:
        return None
    middle = ratios[len(ratios) // 2]
    return middle if abs(middle - 1.0) > _RESTATED else None


def drop_older(db: Session, series: CandleSeries) -> int:
    """Remove the stored bars before this series, because they are in the old scale."""
    if series.start is None:
        return 0
    result = db.execute(delete(CandleRecord).where(*_same(series), CandleRecord.ts < int(series.start.timestamp())))
    return int(getattr(result, "rowcount", 0) or 0)


def _same(series: CandleSeries) -> tuple[Any, ...]:
    return (
        CandleRecord.symbol == series.symbol,
        CandleRecord.timeframe == series.timeframe.value,
        CandleRecord.source == series.source,
    )


def coverage(db: Session, symbol: str | None = None, timeframe: str | None = None) -> list[Coverage]:
    query = (
        select(
            CandleRecord.symbol,
            CandleRecord.timeframe,
            CandleRecord.source,
            func.max(CandleRecord.data_class),
            func.count(),
            func.min(CandleRecord.ts),
            func.max(CandleRecord.ts),
        )
        .where(not_(_RETIRED))
        .group_by(CandleRecord.symbol, CandleRecord.timeframe, CandleRecord.source)
    )
    if symbol is not None:
        query = query.where(CandleRecord.symbol == symbol)
    if timeframe is not None:
        query = query.where(CandleRecord.timeframe == timeframe)
    return [
        Coverage(
            row[0],
            row[1],
            row[2],
            row[3],
            int(row[4]),
            datetime.fromtimestamp(row[5], tz=UTC),
            datetime.fromtimestamp(row[6], tz=UTC),
        )
        for row in db.execute(query.order_by(CandleRecord.symbol, CandleRecord.timeframe)).all()
    ]


def load_series(
    db: Session,
    symbol: str,
    timeframe: Timeframe,
    count: int,
    *,
    source: str | None = None,
    end: datetime | None = None,
) -> CandleSeries | None:
    """Newest ``count`` stored bars from one source. Bars from two sources are never joined."""
    options = [c for c in coverage(db, symbol, timeframe.value) if source is None or c.source == source]
    if not options:
        return None
    # Prefer the source that is most up to date, then the one with the longest history.
    best = max(options, key=lambda c: (c.last, min(c.bars, count), c.bars))
    query = select(CandleRecord).where(
        CandleRecord.symbol == symbol, CandleRecord.timeframe == timeframe.value, CandleRecord.source == best.source
    )
    if end is not None:
        query = query.where(CandleRecord.ts <= int(end.timestamp()))
    records = list(db.execute(query.order_by(CandleRecord.ts.desc()).limit(count)).scalars())
    if not records:
        return None
    records.reverse()
    return CandleSeries(
        symbol=symbol,
        timeframe=timeframe,
        candles=tuple(
            OHLCVCandle(
                timestamp=datetime.fromtimestamp(r.ts, tz=UTC),
                open=r.open,
                high=r.high,
                low=r.low,
                close=r.close,
                volume=r.volume,
            )
            for r in records
        ),
        source=best.source,
        data_class=DataClass(records[-1].data_class),
        retrieved_at=max(r.ingested_at for r in records),
        has_volume=any(r.volume > 0 for r in records),
        notes=("Read from the local database.",),
    )


def delete_bars(db: Session, symbol: str, source: str, timeframe: str | None = None) -> int:
    statement = delete(CandleRecord).where(CandleRecord.symbol == symbol, CandleRecord.source == source)
    if timeframe is not None:
        statement = statement.where(CandleRecord.timeframe == timeframe)
    return int(getattr(db.execute(statement), "rowcount", 0) or 0)
