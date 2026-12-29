"""Building blocks for tests that need prices.

Nothing here is a recording of a real market. Values are chosen so that expected results can be worked out by
hand, and every series says it is simulated unless a test needs to exercise the real-data path.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

import numpy as np

from core.contracts.market import CandleSeries, OrderBookSnapshot, Timeframe, TradePrint, series_from_arrays
from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataClass
from services.market_data.providers.base import (
    Capabilities,
    Feature,
    MarketDataProvider,
    ProviderError,
    RawBars,
)
from services.market_data.providers.simulated import bar_open_times
from services.market_data.quality import bar_close_time
from services.markets.instruments import Instrument, get_instrument

#: A Wednesday at 15:00 UTC: currencies, New York, and crypto are open, India is closed.
WEDNESDAY = datetime(2026, 6, 10, 15, 0, tzinfo=UTC)
#: The same Wednesday at 11:00 in Mumbai, when NSE is open.
NSE_OPEN = datetime(2026, 6, 10, 5, 30, tzinfo=UTC)
SATURDAY = datetime(2026, 6, 13, 12, 0, tzinfo=UTC)


class Clock:
    """A clock that moves only when told to."""

    def __init__(self, now: datetime = WEDNESDAY) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> datetime:
        self.now += timedelta(**kwargs)
        return self.now

    def monotonic(self) -> float:
        return self.now.timestamp()


class ScriptedProvider(MarketDataProvider):
    """A source whose prices the test sets. It claims to be real so that the real-data path is exercised."""

    title = "Scripted source"

    def __init__(
        self,
        clock: Clock,
        *,
        provider_id: str = "scripted",
        data_class: DataClass = DataClass.LIVE,
        features: frozenset[Feature] = frozenset({Feature.CANDLES, Feature.QUOTE, Feature.ORDER_BOOK, Feature.TRADES}),
        max_bars: int = 5000,
        may_store: bool = True,
        pages_back: bool = False,
    ) -> None:
        self.id = provider_id
        self.clock = clock
        self.capabilities = Capabilities(
            features=features,
            timeframes=tuple(Timeframe),
            max_bars_per_call=max_bars,
            data_class=data_class,
            has_bid_ask=True,
            may_store=may_store,
            pages_back=pages_back,
        )
        self.prices: dict[str, tuple[float, float]] = {}
        self.quote_age = timedelta(0)
        self.quote_time: datetime | None = None
        self.series: dict[tuple[str, Timeframe], RawBars] = {}
        self.books: dict[str, OrderBookSnapshot] = {}
        self.trades: dict[str, list[TradePrint]] = {}
        self.failure: Exception | None = None
        self.calls: list[str] = []
        self.is_configured = True

    def configured(self) -> bool:
        return self.is_configured

    def not_configured_reason(self) -> str:
        return "The scripted source is switched off."

    def supports(self, instrument: Instrument, feature: Feature) -> bool:
        return feature in self.capabilities.features

    def set_price(self, symbol: str, bid: float, ask: float | None = None) -> None:
        self.prices[symbol] = (bid, ask if ask is not None else bid)

    def set_closes(
        self, symbol: str, timeframe: Timeframe | str, closes: Sequence[float], *, volume: float = 1000.0
    ) -> None:
        """Bars ending at the newest completed bar, each opening at the previous close."""
        tf = Timeframe.parse(timeframe)
        calendar, now = get_instrument(symbol).calendar, self.clock()
        opens_at = [
            s for s in bar_open_times(calendar, tf, len(closes) + 1, now) if bar_close_time(s, tf, calendar) <= now
        ]
        bars = RawBars()
        previous = closes[0]
        for stamp, close in zip(opens_at[-len(closes) :], closes, strict=True):
            bars.add(stamp, previous, max(previous, close), min(previous, close), close, volume)
            previous = close
        self.series[(symbol, tf)] = bars

    def _maybe_fail(self, what: str) -> None:
        self.calls.append(what)
        if self.failure is not None:
            raise self.failure

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        self._maybe_fail(f"candles:{instrument.symbol}:{timeframe.value}")
        bars = self.series.get((instrument.symbol, timeframe))
        if bars is None:
            raise ProviderError("Scripted source has no such series.", provider_fault=False)
        keep = [i for i, s in enumerate(bars.stamps) if end is None or s <= end][-count:]
        out = RawBars()
        for i in keep:
            taker = bars.taker_buy[i] if bars.taker_buy is not None else None
            out.add(bars.stamps[i], bars.opens[i], bars.highs[i], bars.lows[i], bars.closes[i], bars.volumes[i], taker)
        return out

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        self._maybe_fail(f"quote:{instrument.symbol}")
        if instrument.symbol not in self.prices:
            raise ProviderError("Scripted source has no such price.", provider_fault=False)
        bid, ask = self.prices[instrument.symbol]
        return MarketQuote(
            instrument=instrument.symbol,
            market=instrument.market,
            bid=bid,
            ask=ask,
            spread=ask - bid,
            timestamp=self.quote_time or self.clock() - self.quote_age,
            provider=self.id,
            data_class=self.capabilities.data_class,
            last=(bid + ask) / 2.0,
            currency=instrument.quote_currency,
            retrieved_at=self.clock(),
            is_verified_external=self.capabilities.data_class.is_real,
        )

    def fetch_order_book(self, instrument: Instrument, depth: int) -> OrderBookSnapshot:
        self._maybe_fail(f"book:{instrument.symbol}")
        if instrument.symbol not in self.books:
            raise ProviderError("Scripted source has no such book.", provider_fault=False)
        return self.books[instrument.symbol]

    def fetch_trades(self, instrument: Instrument, limit: int) -> list[TradePrint]:
        self._maybe_fail(f"trades:{instrument.symbol}")
        return self.trades.get(instrument.symbol, [])[-limit:]


def random_walk(
    bars: int = 400,
    *,
    seed: int = 7,
    start: float = 100.0,
    drift: float = 0.0,
    volatility: float = 0.01,
    symbol: str = "BTCUSD",
    timeframe: str = "H1",
    data_class: DataClass = DataClass.SIMULATED,
    begin: datetime | None = None,
) -> CandleSeries:
    """Geometric random walk with consistent open, high, low, and close."""
    rng = np.random.default_rng(seed)
    steps = rng.normal(drift, volatility / 4.0, size=(bars, 16))
    path = start * np.exp(np.cumsum(steps.ravel())).reshape(bars, 16)
    closes = path[:, -1]
    opens = np.concatenate([[start], closes[:-1]])
    highs = np.maximum(path.max(axis=1), opens)
    lows = np.minimum(path.min(axis=1), opens)
    volumes = rng.lognormal(6.0, 0.4, size=bars)
    return series_from_arrays(
        symbol, timeframe, opens, highs, lows, closes, volumes, start=begin, data_class=data_class, source="fixture"
    )


def from_function(
    price: Callable[[int], float],
    bars: int,
    *,
    symbol: str = "BTCUSD",
    timeframe: str = "H1",
    wick: float = 0.001,
    volume: float = 1000.0,
) -> CandleSeries:
    """Bars whose closes follow ``price(i)``, with small wicks."""
    closes = [price(i) for i in range(bars)]
    opens = [closes[0], *closes[:-1]]
    highs = [max(o, c) * (1 + wick) for o, c in zip(opens, closes, strict=True)]
    lows = [min(o, c) * (1 - wick) for o, c in zip(opens, closes, strict=True)]
    return series_from_arrays(symbol, timeframe, opens, highs, lows, closes, [volume] * bars, source="fixture")
