"""Synthetic series with known properties, for checking the maths."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np

from core.contracts.market import CandleSeries, FloatArray, Timeframe, series_from_arrays


def from_closes(
    closes: FloatArray | list[float],
    *,
    spread: float = 0.002,
    volumes: FloatArray | list[float] | None = None,
    timeframe: str = "1d",
    symbol: str = "TEST",
    start: datetime | None = None,
    seed: int = 3,
) -> CandleSeries:
    """Bars that open at the last close and reach a little beyond both ends."""
    close = np.asarray(closes, dtype=np.float64)
    opens = np.concatenate([[close[0]], close[:-1]])
    rng = np.random.default_rng(seed)
    up, down = rng.uniform(0, spread, len(close)), rng.uniform(0, spread, len(close))
    return series_from_arrays(
        symbol,
        Timeframe.parse(timeframe),
        opens,
        np.maximum(opens, close) * (1 + up),
        np.minimum(opens, close) * (1 - down),
        close,
        volumes,
        start=start or datetime(2024, 1, 1, tzinfo=UTC),
    )


def random_walk(
    count: int, *, drift: float = 0.0, volatility: float = 0.01, seed: int = 1, start: float = 100.0
) -> FloatArray:
    rng = np.random.default_rng(seed)
    return np.asarray(start * np.exp(np.cumsum(rng.normal(drift, volatility, count))), dtype=np.float64)


def walk_series(count: int = 300, *, seed: int = 1, timeframe: str = "1d", **options: float) -> CandleSeries:
    rng = np.random.default_rng(seed + 100)
    return from_closes(
        random_walk(count, seed=seed, **options),
        volumes=rng.lognormal(10, 0.5, count),
        timeframe=timeframe,
        spread=0.006,
        seed=seed,
    )
