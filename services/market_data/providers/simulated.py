"""A made-up price path for development and demonstrations.

Off unless ``JARVIS_SIMULATION_ENABLED`` is true, and refused in production. Every value it produces is
labelled ``simulated`` and the decision engine never issues a buy or sell from it.

The path is a fixed function of the symbol and the clock, so a quote always agrees with the bar that contains
it, and asking twice gives the same answer. It has no predictive structure: it is noise with a realistic size.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import numpy as np
import numpy.typing as npt

from core.contracts.market import FloatArray, Timeframe
from core.contracts.schemas import MarketClass, MarketQuote
from core.contracts.vocabulary import DataClass
from services.market_data.providers.base import Capabilities, Feature, MarketDataProvider, RawBars
from services.markets.calendars import TradingCalendar
from services.markets.instruments import Instrument

_YEAR = 365.25 * 86_400.0
_PERIODS = (300.0, 900.0, 2_700.0, 8_100.0, 24_300.0, 72_900.0, 218_700.0, 656_100.0, 1_968_300.0, 5_904_900.0)
_SAMPLES_PER_BAR = 16

_ANCHORS: dict[str, float] = {
    "EURUSD": 1.0850,
    "GBPUSD": 1.2680,
    "USDJPY": 152.40,
    "AUDUSD": 0.6540,
    "USDCAD": 1.3820,
    "USDCHF": 0.8790,
    "EURGBP": 0.8555,
    "NZDUSD": 0.5980,
    "USDINR": 88.00,
    "EURINR": 95.50,
    "GBPINR": 111.60,
    "JPYINR": 0.5770,
    "EURJPY": 165.30,
    "GBPJPY": 193.20,
    "XAUUSD": 2650.0,
    "XAGUSD": 31.0,
    "BTCUSD": 95_000.0,
    "ETHUSD": 3_400.0,
    "USDTUSD": 1.0,
}
_ANNUAL_VOLATILITY = {
    MarketClass.FOREX: 0.08,
    MarketClass.CRYPTO: 0.60,
    MarketClass.INDICES: 0.16,
    MarketClass.COMMODITIES: 0.22,
}
#: Tether is meant to stay at one dollar, so it cannot swing like other coins.
_TETHER_VOLATILITY = 0.01


def _seed(symbol: str) -> int:
    return int.from_bytes(hashlib.sha256(f"jarvis-sim:{symbol}".encode()).digest()[:8], "big")


def _lattice(seed: int, index: npt.NDArray[np.int64]) -> FloatArray:
    """Repeatable pseudo-random values in [-1, 1] at integer positions (splitmix64)."""
    with np.errstate(over="ignore"):
        z = index.astype(np.uint64) + np.uint64(seed & 0xFFFFFFFFFFFFFFFF)
        z = z * np.uint64(0x9E3779B97F4A7C15)
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        z = z ^ (z >> np.uint64(31))
    return np.asarray(z.astype(np.float64) / float(2**64) * 2.0 - 1.0, dtype=np.float64)


def simulated_price(symbol: str, market: MarketClass, stamps: npt.NDArray[np.float64]) -> FloatArray:
    """Price at each UTC epoch second in ``stamps``."""
    seed = _seed(symbol)
    volatility = _TETHER_VOLATILITY if symbol == "USDTUSD" else _ANNUAL_VOLATILITY.get(market, 0.28)
    anchor = _ANCHORS.get(symbol) or 50.0 * math.exp(((seed >> 8) % 1000) / 1000.0 * 3.5)
    total = np.zeros_like(stamps)
    for octave, period in enumerate(_PERIODS):
        position = stamps / period
        left = np.floor(position)
        weight = position - left
        smooth = weight * weight * (3.0 - 2.0 * weight)
        base = left.astype(np.int64)
        a, b = _lattice(seed + octave * 7919, base), _lattice(seed + octave * 7919, base + 1)
        total += volatility * math.sqrt(period / _YEAR) * 0.9 * (a + (b - a) * smooth)
    return np.asarray(anchor * np.exp(total), dtype=np.float64)


def bar_open_times(calendar: TradingCalendar, timeframe: Timeframe, count: int, now: datetime) -> list[datetime]:
    """The newest ``count`` bar timestamps a venue would produce up to ``now``, including the open bar."""
    out: list[datetime] = []
    if timeframe.is_intraday and calendar.kind in ("continuous", "fx"):
        step = timeframe.seconds
        cursor = int(now.timestamp()) // step * step
        limit = cursor - step * count * 3 - 4 * 86_400
        while len(out) < count and cursor > limit:
            stamp = datetime.fromtimestamp(cursor, tz=UTC)
            if calendar.is_open(stamp):
                out.append(stamp)
            cursor -= step
        return out[::-1]
    day = now.astimezone(calendar.tz).date() + timedelta(days=1)
    seen: set[datetime] = set()
    for _ in range(count * 45 + 30):
        session = calendar.session(day)
        if session is not None and session.open <= now:
            if timeframe.is_intraday:
                opens: list[datetime] = []
                cursor_time = session.open
                while cursor_time < session.close and cursor_time <= now:
                    opens.append(cursor_time)
                    cursor_time += timeframe.delta
                out.extend(reversed(opens))
            else:
                label = session.day
                if timeframe is Timeframe.W1:
                    label = label - timedelta(days=label.weekday())
                elif timeframe is Timeframe.MN1:
                    label = label.replace(day=1)
                stamp = datetime.combine(label, datetime.min.time(), tzinfo=UTC)
                if stamp not in seen:
                    seen.add(stamp)
                    out.append(stamp)
        if len(out) >= count:
            break
        day -= timedelta(days=1)
    return out[:count][::-1]


class SimulatedProvider(MarketDataProvider):
    id = "simulated"
    title = "Simulated prices (not market data)"
    capabilities = Capabilities(
        features=frozenset({Feature.CANDLES, Feature.QUOTE}),
        timeframes=tuple(Timeframe),
        max_bars_per_call=5000,
        data_class=DataClass.SIMULATED,
        has_bid_ask=True,
        licence="Generated by this program.",
        may_store=False,
    )

    def __init__(self, enabled: bool, clock: Callable[[], datetime] | None = None) -> None:
        self._enabled = enabled
        self._clock = clock or (lambda: datetime.now(UTC))

    def configured(self) -> bool:
        return self._enabled

    def not_configured_reason(self) -> str:
        return "Simulated prices are switched off."

    def supports(self, instrument: Instrument, feature: Feature) -> bool:
        return feature in self.capabilities.features

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        now = end or self._clock()
        opens = bar_open_times(instrument.calendar, timeframe, count + 1, now)
        starts = np.array([s.timestamp() for s in opens], dtype=np.float64)
        span = float(timeframe.seconds)
        offsets = np.linspace(0.0, span, _SAMPLES_PER_BAR + 1)
        # The newest bar has only reached the present moment.
        grid = np.minimum(starts[:, None] + offsets[None, :], now.timestamp())
        prices = simulated_price(instrument.symbol, instrument.market, grid.ravel()).reshape(grid.shape)
        activity = 1.0 + 0.6 * _lattice(_seed(instrument.symbol) + 13, (starts // span).astype(np.int64))
        base_volume = 1_000.0 * math.sqrt(span / 3_600.0)
        bars = RawBars()
        for i, stamp in enumerate(opens):
            row = prices[i]
            o, c = instrument.round_price(float(row[0])), instrument.round_price(float(row[-1]))
            high = max(o, c, instrument.round_price(float(row.max())))
            low = min(o, c, instrument.round_price(float(row.min())))
            bars.add(stamp, o, high, low, c, round(base_volume * float(activity[i]), 2))
        return bars

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        now = self._clock()
        at = now
        if not instrument.calendar.is_open(now):
            session = instrument.calendar.last_completed_session(now)
            if session is not None:
                at = session.close
        mid = float(simulated_price(instrument.symbol, instrument.market, np.array([at.timestamp()]))[0])
        half = instrument.typical_spread / 2.0
        bid = instrument.round_price(max(instrument.tick_size, mid - half))
        ask = instrument.round_price(mid + half)
        return MarketQuote(
            instrument=instrument.symbol,
            market=instrument.market,
            bid=bid,
            ask=max(ask, bid),
            spread=max(ask, bid) - bid,
            timestamp=at,
            provider=self.id,
            data_class=DataClass.SIMULATED,
            last=instrument.round_price(mid),
            currency=instrument.quote_currency,
            retrieved_at=now,
            is_verified_external=False,
        )
