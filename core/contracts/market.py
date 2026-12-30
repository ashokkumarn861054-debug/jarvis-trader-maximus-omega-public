"""Market data containers shared by every layer: bar series, order books, and trade prints."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import numpy as np
import numpy.typing as npt

from core.contracts.schemas import OHLCVCandle
from core.contracts.vocabulary import DataClass, DataState, EvidenceLabel, PriceKind, Timeframe
from core.exceptions import InsufficientDataError

__all__ = [
    "CandleSeries",
    "DataClass",
    "EvidenceLabel",
    "FloatArray",
    "OrderBookSnapshot",
    "PriceKind",
    "Timeframe",
    "TradePrint",
    "finite_or_none",
    "series_from_arrays",
]

FloatArray = npt.NDArray[np.float64]


@dataclass(frozen=True)
class CandleSeries:
    """An ordered run of bars together with where they came from.

    Conventions every provider adapter converts to:

    * Intraday bars carry their **open** time in UTC.
    * Daily and longer bars carry the exchange's trading date at 00:00 UTC, so the same day from two sources
      always has the same timestamp.
    * ``candles`` holds completed bars only. The bar still being formed, if the source reports one, is in
      ``forming`` and is never used for a signal, because its values can still change.
    """

    symbol: str
    timeframe: Timeframe
    candles: tuple[OHLCVCandle, ...]
    source: str
    data_class: DataClass
    retrieved_at: datetime
    has_volume: bool = True
    adjusted: bool = False
    notes: tuple[str, ...] = ()
    quality: dict[str, Any] = field(default_factory=dict)
    forming: OHLCVCandle | None = None
    #: Volume of buyer-initiated trades per bar, where the exchange reports it (Binance does).
    taker_buy_volume: tuple[float, ...] | None = None
    price_kind: PriceKind = PriceKind.LAST
    currency: str | None = None
    timezone: str | None = None
    #: The instrument's name at the source, and everything that was done to the numbers since they left it.
    source_symbol: str | None = None
    steps: tuple[str, ...] = ()
    #: Newer bars should exist, but no source gave them. These are the stored ones.
    outdated: bool = False

    def __len__(self) -> int:
        return len(self.candles)

    @property
    def is_real(self) -> bool:
        return self.data_class.is_real

    @property
    def opens(self) -> FloatArray:
        return np.fromiter((c.open for c in self.candles), dtype=np.float64, count=len(self.candles))

    @property
    def highs(self) -> FloatArray:
        return np.fromiter((c.high for c in self.candles), dtype=np.float64, count=len(self.candles))

    @property
    def lows(self) -> FloatArray:
        return np.fromiter((c.low for c in self.candles), dtype=np.float64, count=len(self.candles))

    @property
    def closes(self) -> FloatArray:
        return np.fromiter((c.close for c in self.candles), dtype=np.float64, count=len(self.candles))

    @property
    def volumes(self) -> FloatArray:
        return np.fromiter((c.volume for c in self.candles), dtype=np.float64, count=len(self.candles))

    @property
    def epochs(self) -> npt.NDArray[np.int64]:
        return np.fromiter(
            (int(c.timestamp.timestamp()) for c in self.candles), dtype=np.int64, count=len(self.candles)
        )

    @property
    def start(self) -> datetime | None:
        return self.candles[0].timestamp if self.candles else None

    @property
    def end(self) -> datetime | None:
        return self.candles[-1].timestamp if self.candles else None

    def tail(self, count: int) -> CandleSeries:
        return self.slice(max(0, len(self.candles) - count), len(self.candles))

    def head(self, count: int) -> CandleSeries:
        return self.slice(0, count)

    def slice(self, start: int, stop: int) -> CandleSeries:
        taker = self.taker_buy_volume
        ends_here = stop >= len(self.candles)
        return replace(
            self,
            candles=self.candles[start:stop],
            taker_buy_volume=taker[start:stop] if taker is not None else None,
            forming=self.forming if ends_here else None,
        )

    def require(self, minimum: int, purpose: str) -> CandleSeries:
        if len(self.candles) < minimum:
            raise InsufficientDataError(
                f"{purpose} needs at least {minimum} {self.timeframe.value} candles for {self.symbol}; "
                f"{len(self.candles)} available."
            )
        return self

    @property
    def state(self) -> DataState:
        """The one word that stands beside these bars. Finished bars are history, also those of a live source."""
        if not self.is_real:
            return DataState.SIMULATED
        return DataState.CACHED if self.outdated else DataState.HISTORICAL

    def provenance(self) -> dict[str, Any]:
        """Compact description attached to every result computed from this series."""
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe.value,
            "source": self.source,
            "data_class": self.data_class.value,
            "state": self.state.value,
            "is_real_market_data": self.is_real,
            "bars": len(self.candles),
            "first_bar": self.start.isoformat() if self.start else None,
            "last_bar": self.end.isoformat() if self.end else None,
            "retrieved_at": self.retrieved_at.isoformat(),
            "has_volume": self.has_volume,
            "adjusted": self.adjusted,
            "price_kind": self.price_kind.value,
            "currency": self.currency,
            "timezone": self.timezone,
            "source_symbol": self.source_symbol,
            "steps": list(self.steps),
            "quality": self.quality,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class OrderBookSnapshot:
    """Real exchange depth. Never constructed from candles."""

    symbol: str
    bids: tuple[tuple[float, float], ...]
    asks: tuple[tuple[float, float], ...]
    source: str
    retrieved_at: datetime
    sequence: int | None = None

    @property
    def best_bid(self) -> float:
        return self.bids[0][0]

    @property
    def best_ask(self) -> float:
        return self.asks[0][0]

    @property
    def mid(self) -> float:
        return (self.best_bid + self.best_ask) / 2.0


@dataclass(frozen=True)
class TradePrint:
    """One executed trade from an exchange tape. ``buyer_initiated`` is the reported aggressor side."""

    trade_id: str
    price: float
    quantity: float
    timestamp: datetime
    buyer_initiated: bool


def series_from_arrays(
    symbol: str,
    timeframe: Timeframe | str,
    opens: Sequence[float] | FloatArray,
    highs: Sequence[float] | FloatArray,
    lows: Sequence[float] | FloatArray,
    closes: Sequence[float] | FloatArray,
    volumes: Sequence[float] | FloatArray | None = None,
    *,
    start: datetime | None = None,
    source: str = "fixture",
    data_class: DataClass = DataClass.SIMULATED,
) -> CandleSeries:
    """Build a series from arrays. Used by fixtures and file imports, with evenly spaced bars."""
    tf = Timeframe.parse(timeframe)
    first = start or datetime(2024, 1, 1, tzinfo=UTC)
    vols = volumes if volumes is not None else [0.0] * len(closes)
    candles = tuple(
        OHLCVCandle(
            timestamp=first + tf.delta * i,
            open=float(opens[i]),
            high=float(highs[i]),
            low=float(lows[i]),
            close=float(closes[i]),
            volume=float(vols[i]),
        )
        for i in range(len(closes))
    )
    return CandleSeries(
        symbol=symbol,
        timeframe=tf,
        candles=candles,
        source=source,
        data_class=data_class,
        retrieved_at=datetime.now(UTC),
        has_volume=volumes is not None and any(v > 0 for v in vols),
    )


def finite_or_none(value: float | None, digits: int = 6) -> float | None:
    """Round for output, turning NaN and infinity into ``None`` so JSON never carries them."""
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)
