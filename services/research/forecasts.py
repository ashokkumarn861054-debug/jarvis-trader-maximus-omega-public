"""Stored forecasts and, later, what happened. Without this record no forecast could be judged."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from core.contracts.market import CandleSeries
from core.contracts.vocabulary import Timeframe
from core.exceptions import JarvisError
from infrastructure.database.models import ForecastRecord
from infrastructure.database.session import DatabaseManager
from services.market_data.service import MarketDataService

log = logging.getLogger(__name__)


class ForecastBook:
    def __init__(
        self, db: DatabaseManager, market_data: MarketDataService, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._db, self._md = db, market_data
        self._clock = clock or (lambda: datetime.now(UTC))

    def record(
        self, user_id: str, series: CandleSeries, forecast: Mapping[str, Any]
    ) -> str | None:
        """Keep one forecast made from ``series``. The same model and last bar are recorded once."""
        if not series.is_real or len(series) == 0:
            return None
        made = int(series.epochs[-1])
        target = made + int(forecast["horizon_bars"]) * int(series.timeframe.delta.total_seconds())
        model = str(forecast["model"])[:64]
        low, high = forecast["range_80"]
        with self._db.session() as db:
            existing = db.execute(
                select(ForecastRecord.id).where(
                    ForecastRecord.user_id == user_id, ForecastRecord.instrument == series.symbol,
                    ForecastRecord.timeframe == series.timeframe.value, ForecastRecord.model == model,
                    ForecastRecord.made_at_ts == made, ForecastRecord.target_ts == target,
                )
            ).scalar()  # fmt: skip
            if existing is not None:
                return str(existing)
            record = ForecastRecord(
                id=f"fc_{uuid.uuid4().hex[:20]}", user_id=user_id, model=model, instrument=series.symbol,
                timeframe=series.timeframe.value, made_at_ts=made, target_ts=target,
                reference_price=float(series.closes[-1]), probability_up=float(forecast["probability_up"]),
                expected_return=float(forecast.get("expected_log_return") or 0.0), interval_low=float(low),
                interval_high=float(high), data_class=series.data_class.value, created_at=self._clock(),
            )  # fmt: skip
            db.add(record)
            return record.id

    def score_due(self, limit: int = 100) -> dict[str, int]:
        """Fill in the outcome of forecasts whose bars have closed."""
        now = int(self._clock().timestamp())
        with self._db.read_session() as db:
            due = db.execute(
                select(ForecastRecord)
                .where(ForecastRecord.scored_at.is_(None), ForecastRecord.target_ts <= now)
                .order_by(ForecastRecord.target_ts)
                .limit(limit)
            ).scalars().all()  # fmt: skip
        scored = waiting = 0
        series_cache: dict[tuple[str, str], CandleSeries | None] = {}
        for row in due:
            key = (row.instrument, row.timeframe)
            if key not in series_cache:
                try:
                    series_cache[key] = self._md.get_candles(
                        row.instrument, Timeframe.parse(row.timeframe), 1_000, allow_simulated=False
                    )
                except JarvisError as exc:
                    log.info("forecast_not_scored", extra={"instrument": row.instrument, "reason": exc.message})
                    series_cache[key] = None
            series = series_cache[key]
            outcome = _outcome(series, row) if series is not None else None
            if outcome is None:
                waiting += 1
                continue
            with self._db.session() as db:
                stored = db.get(ForecastRecord, row.id)
                if stored is not None and stored.scored_at is None:
                    stored.outcome_price, stored.scored_at = outcome, self._clock()
                    scored += 1
        return {"scored": scored, "waiting": waiting}

    def rows(self, user_id: str, limit: int = 1_000) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            found = db.execute(
                select(ForecastRecord)
                .where(ForecastRecord.user_id == user_id)
                .order_by(ForecastRecord.created_at.desc())
                .limit(limit)
            ).scalars().all()  # fmt: skip
        return [
            {
                "id": r.id, "model": r.model, "instrument": r.instrument, "timeframe": r.timeframe,
                "made_at_ts": r.made_at_ts, "target_ts": r.target_ts, "reference_price": r.reference_price,
                "probability_up": r.probability_up, "expected_return": r.expected_return,
                "interval_low": r.interval_low, "interval_high": r.interval_high, "outcome_price": r.outcome_price,
                "data_class": r.data_class,
            }
            for r in found
        ]  # fmt: skip


def _outcome(series: CandleSeries, row: ForecastRecord) -> float | None:
    """Close of the bar that lies the forecast's number of bars after the one it was made from."""
    horizon = max(1, round((row.target_ts - row.made_at_ts) / Timeframe.parse(row.timeframe).delta.total_seconds()))
    later = [i for i, stamp in enumerate(series.epochs) if int(stamp) > row.made_at_ts]
    if len(later) < horizon:
        return None
    # The history must reach back to the forecast, or bars in between could be missing.
    if int(series.epochs[0]) > row.made_at_ts:
        return None
    return float(series.closes[later[horizon - 1]])
