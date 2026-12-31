"""One place to ask for market data.

Order of work for a request: use stored bars if they are current, otherwise try each configured source in
turn, validate what comes back, store it, and label it. If no source can answer, raise
:class:`NoMarketDataError` with what each source said. A price is never invented, and simulated prices appear
only when the operator has switched them on.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, TypeVar

import httpx
from sqlalchemy import select

from core.configuration.settings import DEFAULT_MARKET_DATA_PROVIDERS, Settings
from core.contracts.market import CandleSeries, OrderBookSnapshot, Timeframe, TradePrint
from core.contracts.schemas import MarketClass, MarketQuote
from core.contracts.vocabulary import DataClass, PriceKind
from core.exceptions import (
    ConfigurationError,
    InsufficientDataError,
    InvalidRequestError,
    NoMarketDataError,
    StaleMarketDataError,
)
from core.observability import METRICS, TRACE, get_logger
from infrastructure.database.models import InstrumentMasterRecord
from infrastructure.database.session import DatabaseManager
from services.market_data import storage
from services.market_data.providers.base import (
    CircuitBreaker,
    Feature,
    MarketDataProvider,
    ProviderError,
    RawBars,
)
from services.market_data.providers.crypto import BinanceProvider, CoinbaseProvider, KrakenProvider
from services.market_data.providers.keyed import (
    AlphaVantageProvider,
    FrankfurterProvider,
    TwelveDataProvider,
    quote_from_last,
)
from services.market_data.providers.simulated import SimulatedProvider
from services.market_data.providers.upstox import UpstoxProvider
from services.market_data.quality import assess_quality, bar_close_time, clean_bars, expected_last_bar
from services.market_data.quarantine import Quarantine
from services.markets.calendars import active_fx_sessions
from services.markets.fx import CurrencyConverter, FxRate
from services.markets.instruments import (
    Instrument,
    find_instrument,
    get_instrument,
    normalize_symbol,
    standard_share,
)

log = get_logger(__name__)
T = TypeVar("T")

MAX_BARS = 20_000
#: The most requests for one series, so that a very long one cannot use up a source's quota.
_MAX_PAGES = 12


class _TimedCache:
    """Small thread-safe cache with an expiry per entry."""

    def __init__(self, capacity: int, clock: Callable[[], float]) -> None:
        self._capacity = capacity
        self._clock = clock
        self._items: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Hashable) -> Any | None:
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            if entry[0] <= self._clock():
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return entry[1]

    def put(self, key: Hashable, value: Any, ttl: float) -> None:
        with self._lock:
            self._items[key] = (self._clock() + ttl, value)
            self._items.move_to_end(key)
            while len(self._items) > self._capacity:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


class _KeyedLocks:
    """One caller fetches a given key; the others wait and then read the cache."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[Hashable, tuple[threading.Lock, int]] = {}

    def acquire(self, key: Hashable) -> threading.Lock:
        with self._guard:
            lock, users = self._locks.get(key, (threading.Lock(), 0))
            self._locks[key] = (lock, users + 1)
        lock.acquire()
        return lock

    def release(self, key: Hashable) -> None:
        with self._guard:
            lock, users = self._locks[key]
            if users <= 1:
                del self._locks[key]
            else:
                self._locks[key] = (lock, users - 1)
        lock.release()


@dataclass
class _ProviderState:
    provider: MarketDataProvider
    breaker: CircuitBreaker
    last_success: datetime | None = None
    last_failure: datetime | None = None
    last_error: str | None = None
    calls: int = 0
    failures: int = 0


def build_providers(settings: Settings, client: httpx.Client | None = None) -> list[MarketDataProvider]:
    """Instantiate the configured sources in order. ``stored`` is handled by the service itself."""
    timeout = settings.market_data_timeout_seconds
    factories: dict[str, Callable[[], MarketDataProvider]] = {
        "binance": lambda: BinanceProvider(timeout, client),
        "kraken": lambda: KrakenProvider(timeout, client),
        "coinbase": lambda: CoinbaseProvider(timeout, client),
        "twelve_data": lambda: TwelveDataProvider(settings.twelve_data_api_key, timeout, client),
        "alpha_vantage": lambda: AlphaVantageProvider(settings.alpha_vantage_api_key, timeout, client),
        "ecb": lambda: FrankfurterProvider(timeout, client),
        "upstox": lambda: UpstoxProvider(settings.upstox_private_use, timeout, client),
    }
    out: list[MarketDataProvider] = []
    for name in settings.market_data_providers:
        if name == "stored":
            continue
        if name not in factories:
            known = ", ".join(["stored", *factories])
            raise ConfigurationError(f"Unknown market data source '{name}'. Known sources: {known}.")
        out.append(factories[name]())
    if settings.simulation_enabled:
        out.append(SimulatedProvider(True))
    return out


class MarketDataService:
    """Validated prices with provenance. Safe to share between threads."""

    def __init__(
        self,
        providers: Iterable[MarketDataProvider] = (),
        *,
        db: DatabaseManager | None = None,
        stale_after_seconds: float = 300.0,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        breaker_threshold: int = 3,
        breaker_cooldown_seconds: float = 60.0,
    ) -> None:
        self._states = [
            _ProviderState(p, CircuitBreaker(breaker_threshold, breaker_cooldown_seconds, monotonic)) for p in providers
        ]
        self._db = db
        self.stale_after_seconds = stale_after_seconds
        self._clock = clock or (lambda: datetime.now(UTC))
        self._cache = _TimedCache(512, monotonic)
        self._locks = _KeyedLocks()
        self.quarantine = Quarantine(db, self._clock)

    @classmethod
    def from_settings(
        cls, settings: Settings, db: DatabaseManager | None = None, client: httpx.Client | None = None
    ) -> MarketDataService:
        return cls(
            build_providers(settings, client), db=db, stale_after_seconds=float(settings.market_data_stale_seconds)
        )

    # Instruments --------------------------------------------------------------------------------------

    def resolve(self, symbol: str) -> Instrument:
        """Instrument details, completed with an ISIN learned from imported exchange files."""
        instrument = find_instrument(symbol) or self._from_file(symbol) or get_instrument(symbol)
        if instrument.isin is None and instrument.exchange in ("XNSE", "XBOM") and self._db is not None:
            with self._db.read_session() as db:
                row = db.execute(
                    select(InstrumentMasterRecord.isin, InstrumentMasterRecord.name).where(
                        InstrumentMasterRecord.symbol == instrument.symbol
                    )
                ).one_or_none()
            if row is not None and row[0]:
                segment = "NSE_EQ" if instrument.exchange == "XNSE" else "BSE_EQ"
                return replace(
                    instrument,
                    isin=row[0],
                    name=row[1],
                    provider_symbols={**instrument.provider_symbols, "upstox": f"{segment}|{row[0]}"},
                )
        return instrument

    def _from_file(self, symbol: str) -> Instrument | None:
        """A share that is on no list any more, but in a file that somebody imported."""
        key = normalize_symbol(symbol)
        if self._db is None or not key.endswith((".NS", ".BO")):
            return None
        with self._db.read_session() as db:
            return standard_share(key) if db.get(InstrumentMasterRecord, key) is not None else None

    # Calls to sources -----------------------------------------------------------------------------------

    def _call(self, state: _ProviderState, action: Callable[[], T], attempts: list[dict[str, str]]) -> T | None:
        provider = state.provider
        if not provider.configured():
            attempts.append({"source": provider.id, "outcome": provider.not_configured_reason()})
            return None
        if not state.breaker.allow():
            attempts.append(
                {
                    "source": provider.id,
                    "outcome": f"{provider.title} is paused after repeated failures. Last error: {state.last_error}",
                }
            )
            return None
        state.calls += 1
        started = time.perf_counter()

        def note(outcome: str, *, is_problem: bool = False, detail: str | None = None) -> None:
            took = (time.perf_counter() - started) * 1000.0
            TRACE.add("source", provider.id, outcome, is_problem=is_problem, duration_ms=took, detail=detail)

        try:
            with METRICS.timer("market_data_call_ms", provider=provider.id):
                result = action()
        except ProviderError as exc:
            # "It has no such instrument" is an answer. A problem is what the source or the connection did wrong.
            wrong = exc.provider_fault or exc.retry_after is not None
            note("failed" if wrong else "no answer", is_problem=wrong, detail=exc.message)
            if wrong:
                state.last_error = exc.message
                state.last_failure = self._clock()
                state.failures += 1
                state.breaker.record_failure(exc.retry_after)
            else:
                state.breaker.release()
            METRICS.increment("market_data_failures_total", provider=provider.id)
            attempts.append({"source": provider.id, "outcome": exc.message})
            return None
        except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
            # The source changed its format. Treat it as an outage and say so, without echoing the payload.
            message = f"{provider.title}: the response was not in the expected format ({type(exc).__name__})."
            note("failed", is_problem=True, detail=message)
            state.last_error = message
            state.last_failure = self._clock()
            state.failures += 1
            state.breaker.record_failure()
            METRICS.increment("market_data_failures_total", provider=provider.id)
            log.warning("provider_format_error", extra={"provider": provider.id, "error": type(exc).__name__})
            attempts.append({"source": provider.id, "outcome": message})
            return None
        state.breaker.record_success()
        state.last_success = self._clock()
        METRICS.increment("market_data_success_total", provider=provider.id)
        note("ok")
        return result

    def _candidates(self, instrument: Instrument, feature: Feature, *, simulated: bool) -> list[_ProviderState]:
        return [
            s
            for s in self._states
            if s.provider.supports(instrument, feature)
            and (s.provider.capabilities.data_class is DataClass.SIMULATED) == simulated
        ]

    def features_for(self, symbol: str) -> list[str]:
        """The kinds of real data that the configured sources offer for an instrument."""
        instrument = self.resolve(symbol)
        return [
            f.value
            for f in Feature
            if any(s.provider.configured() for s in self._candidates(instrument, f, simulated=False))
        ]

    @property
    def simulation_enabled(self) -> bool:
        return any(
            s.provider.capabilities.data_class is DataClass.SIMULATED and s.provider.configured() for s in self._states
        )

    # Bars -----------------------------------------------------------------------------------------------

    def get_candles(
        self,
        symbol: str,
        timeframe: str | Timeframe = "H1",
        count: int = 300,
        *,
        end: datetime | None = None,
        allow_simulated: bool = True,
        simulated_only: bool = False,
    ) -> CandleSeries:
        """The newest ``count`` completed bars, or the newest completed by ``end``."""
        if not 1 <= count <= MAX_BARS:
            raise InvalidRequestError(f"Bar count must be between 1 and {MAX_BARS:,}.")
        tf = Timeframe.parse(timeframe)
        instrument = self.resolve(symbol)
        key = ("bars", instrument.symbol, tf, count, end, allow_simulated, simulated_only)
        cached = self._cache.get(key)
        if isinstance(cached, CandleSeries):
            return cached
        self._locks.acquire(key)
        try:
            cached = self._cache.get(key)
            if isinstance(cached, CandleSeries):
                return cached
            series = self._load_candles(instrument, tf, count, end, allow_simulated, simulated_only)
            ttl = 900.0 if not tf.is_intraday else max(2.0, min(60.0, tf.seconds / 10.0))
            if self._is_behind(series, instrument):
                ttl = min(ttl, 60.0)
            self._cache.put(key, series, ttl)
            return series
        finally:
            self._locks.release(key)

    def with_unfinished_bar(self, series: CandleSeries) -> CandleSeries:
        """The same bars, with the newest state of the one that is still being formed, from the same source.

        Bars that are read from the local database come without it. It is for showing only: nothing decides on a bar
        that can still change, so nobody else needs to spend a request on it.
        """
        instrument, tf = self.resolve(series.symbol), series.timeframe
        state = next((s for s in self._states if s.provider.id == series.source), None)
        if state is None or not series.is_real or series.end is None or self._is_behind(series, instrument):
            return series
        newest: CandleSeries | None = None
        if tf in (Timeframe.W1, Timeframe.MN1):
            # Not every source counts today in its week, so the week is put together from its days.
            try:
                days = self.with_unfinished_bar(self.get_candles(series.symbol, "D1", 32, allow_simulated=False))
            except NoMarketDataError:
                return series
            today = () if days.forming is None else (days.forming,)
            if days.source == series.source:
                whole = replace(days, candles=days.candles + today, taker_buy_volume=None)
                newest = resample(whole, tf, instrument, self._clock())
        else:
            newest = self._newest_bars(state, instrument, series)
        if newest is None or newest.forming is None or newest.forming.timestamp <= series.end:
            return series
        # A bar that was completed a moment ago would be missing in between. The next request brings both.
        skips_one = newest.end is not None and newest.end > series.end
        return series if skips_one else replace(series, forming=newest.forming)

    def _newest_bars(self, state: _ProviderState, instrument: Instrument, series: CandleSeries) -> CandleSeries | None:
        """The last bars and the unfinished one while the market is open, asked for once a minute at most."""
        tf, calendar, now = series.timeframe, instrument.calendar, self._clock()
        source, auction = state.provider.capabilities, timedelta(minutes=calendar.closing_auction_minutes)
        if source.data_class is DataClass.END_OF_DAY or not (calendar.is_open(now) or calendar.is_open(now - auction)):
            return None
        # A source that needs a key counts its requests per day.
        pause = 900.0 if source.requires_key else max(2.0, min(60.0, tf.seconds / 10.0))
        if series.forming is not None and now - series.retrieved_at < timedelta(seconds=pause):
            return None
        key = ("newest", instrument.symbol, tf, state.provider.id)
        self._locks.acquire(key)
        try:
            known: tuple[CandleSeries | None] | None = self._cache.get(key)
            if known is None:
                known = (self._from_provider(state, instrument, tf, 2, None, []),)
                self._cache.put(key, known, pause)
            return known[0]
        finally:
            self._locks.release(key)

    def _is_behind(self, series: CandleSeries, instrument: Instrument) -> bool:
        expected = expected_last_bar(series.timeframe, instrument.calendar, self._clock())
        return expected is not None and (series.end is None or series.end < expected)

    def _load_candles(
        self,
        instrument: Instrument,
        tf: Timeframe,
        count: int,
        end: datetime | None,
        allow_simulated: bool,
        simulated_only: bool,
    ) -> CandleSeries:
        attempts: list[dict[str, str]] = []
        stored: CandleSeries | None = None
        if not simulated_only:
            stored = self._stored(instrument, tf, count, end)
            if stored is not None and len(stored) >= count and not self._is_behind(stored, instrument):
                return stored
            best: CandleSeries | None = None
            for state in self._candidates(instrument, Feature.CANDLES, simulated=False):
                series = self._from_provider(state, instrument, tf, count, end, attempts)
                if series is not None and (
                    best is None or self._worth(series, instrument) > self._worth(best, instrument)
                ):
                    best = series
                if best is not None and len(best) >= count:
                    break
            if best is not None:
                # A source may answer from a copy that was made before its last bar was added.
                kept = self._stored(instrument, tf, count, end) if self._is_behind(best, instrument) else None
                if kept is not None and len(kept) >= len(best) and not self._is_behind(kept, instrument):
                    return kept
                return best
            if stored is not None:
                note = "No source could supply newer bars, so these may be out of date."
                return replace(stored, notes=(*stored.notes, note), outdated=self._is_behind(stored, instrument))
        if allow_simulated or simulated_only:
            for state in self._candidates(instrument, Feature.CANDLES, simulated=True):
                series = self._from_provider(state, instrument, tf, count, end, attempts)
                if series is not None:
                    return series
        raise self._no_data(instrument, f"{tf.value} bars", attempts)

    def _worth(self, series: CandleSeries, instrument: Instrument) -> tuple[bool, int]:
        """Up to date first, then long: one source may serve fewer old bars than another."""
        return not self._is_behind(series, instrument), len(series)

    def _stored(self, instrument: Instrument, tf: Timeframe, count: int, end: datetime | None) -> CandleSeries | None:
        if self._db is None:
            return None
        with self._db.read_session() as db:
            series = storage.load_series(db, instrument.symbol, tf, count, end=end)
        if series is not None:
            series = self.quarantine.screen(self._with_origin(series, instrument), instrument, newest=False)
        if series is None and tf in (Timeframe.W1, Timeframe.MN1):
            weekly, monthly = (7, 31) if instrument.calendar.kind == "continuous" else (5, 23)
            days = min(MAX_BARS, (count + 1) * (weekly if tf is Timeframe.W1 else monthly))
            with self._db.read_session() as db:
                daily = storage.load_series(db, instrument.symbol, Timeframe.D1, days, end=end)
            if daily is not None:
                daily = self.quarantine.screen(self._with_origin(daily, instrument), instrument, newest=False)
                series = resample(daily, tf, instrument, self._clock())
        return self._scored(series.tail(count), instrument, count, {}) if series is not None and len(series) else None

    def _scored(
        self, series: CandleSeries, instrument: Instrument, requested: int, dropped: dict[str, int]
    ) -> CandleSeries:
        report = assess_quality(
            series.candles,
            series.timeframe,
            instrument.calendar,
            self._clock(),
            requested=requested,
            dropped=dropped,
            expects_volume=instrument.market not in (MarketClass.FOREX, MarketClass.INDICES),
        )
        aside = series.quality.get("set_aside", 0)
        return replace(series, quality=report.with_set_aside(aside).as_dict() if aside else report.as_dict())

    def _with_origin(self, series: CandleSeries, instrument: Instrument) -> CandleSeries:
        """What the numbers are, beside where they came from. Stored bars get it from their source again."""
        provider = next((s.provider for s in self._states if s.provider.id == series.source), None)
        return replace(
            series,
            price_kind=provider.price_kind_of(instrument) if provider is not None else PriceKind.LAST,
            adjusted=provider is not None
            and provider.capabilities.adjusts_splits
            and instrument.market in (MarketClass.STOCKS, MarketClass.ETFS),
            currency=instrument.quote_currency,
            timezone=instrument.calendar.timezone,
            source_symbol=instrument.provider_symbols.get(series.source),
            steps=(*series.steps, "Read from the local database") if series.notes else series.steps,
        )

    def _from_provider(
        self,
        state: _ProviderState,
        instrument: Instrument,
        tf: Timeframe,
        count: int,
        end: datetime | None,
        attempts: list[dict[str, str]],
    ) -> CandleSeries | None:
        provider = state.provider
        source_tf, multiple = tf, 1
        if not provider.supports_timeframe(tf):
            base = _resample_base(tf, provider)
            if base is None:
                attempts.append({"source": provider.id, "outcome": f"{provider.title} has no {tf.value} bars."})
                return None
            source_tf, multiple = base
        # Combining bars drops the first group, which may be incomplete, so ask for one group more.
        needed = count if multiple == 1 else (count + 1) * multiple
        wanted = min(needed, provider.capabilities.max_bars_per_call)
        raw = self._call(state, partial(provider.fetch_candles, instrument, source_tf, wanted, end), attempts)
        if raw is None:
            return None
        series = self._series_from_raw(raw, instrument, source_tf, provider, newest=end is None)
        bad = sum(n for why, n in series.quality.get("dropped_rows", {}).items() if why != "duplicate_timestamp")
        broken = self.quarantine.broken(len(raw), bad)
        if broken is not None:
            attempts.append({"source": provider.id, "outcome": f"{provider.title}: {broken}"})
            return None
        if not len(series):
            attempts.append({"source": provider.id, "outcome": f"{provider.title} returned no completed bars."})
            return None
        self._keep(series, provider)
        if len(series) < needed:
            series = self._with_older_bars(series, state, instrument, needed, attempts)
        if source_tf is not tf:
            series = resample(series, tf, instrument, self._clock())
        return self._scored(series.tail(count), instrument, count, series.quality.get("dropped_rows", {}))

    def _keep(self, series: CandleSeries, provider: MarketDataProvider) -> None:
        if self._db is not None and provider.capabilities.may_store and series.is_real:
            self._store(self._db, series)

    @staticmethod
    def _store(database: DatabaseManager, series: CandleSeries) -> None:
        """Keep the bars. Older ones are removed first when the source has since changed the scale of its prices."""
        with database.session() as db:
            factor = storage.restated_by(db, series)
            if factor is not None:
                details = {
                    "instrument": series.symbol, "timeframe": series.timeframe.value, "source": series.source,
                    "factor": round(factor, 6), "removed_bars": storage.drop_older(db, series),
                }  # fmt: skip
                database.append_audit_event(db, "PRICE_HISTORY_RESTATED", "system", details)
                log.info("price_history_restated", extra=details)
            storage.save_series(db, series)

    def _with_older_bars(
        self,
        series: CandleSeries,
        state: _ProviderState,
        instrument: Instrument,
        needed: int,
        attempts: list[dict[str, str]],
    ) -> CandleSeries:
        """Extends one page to the length asked for: with bars stored earlier from the same source, or more pages."""
        provider, tf = state.provider, series.timeframe
        pages = provider.capabilities.pages_back
        may_store = self._db is not None and provider.capabilities.may_store and series.is_real
        for _ in range(_MAX_PAGES):
            missing = needed - len(series)
            if missing <= 0 or series.start is None:
                break
            start, older = series.start, None
            before = start - timedelta(seconds=1)
            if may_store and self._db is not None:
                with self._db.read_session() as db:
                    older = storage.load_series(db, instrument.symbol, tf, missing, source=provider.id, end=before)
            if pages and older is not None and older.end is not None:
                # Bars that were stored long ago leave a hole, which the next page fills.
                older = older if start - older.end <= timedelta(seconds=3 * tf.seconds) else None
            if pages and older is None:
                size = min(missing + 1, provider.capabilities.max_bars_per_call)
                raw = self._call(state, partial(provider.fetch_candles, instrument, tf, size, before), attempts)
                older = self._series_from_raw(raw, instrument, tf, provider) if raw is not None else None
                if older is not None:
                    older = replace(older, candles=tuple(c for c in older.candles if c.timestamp < start))
                    self._keep(older, provider)
            if older is None or not len(older):
                break
            joined = f"{len(older):,} older bars from the same source put in front"
            aside = series.quality.get("set_aside", 0) + older.quality.get("set_aside", 0)
            series = replace(
                series, candles=older.candles + series.candles, taker_buy_volume=None, steps=(*series.steps, joined),
                quality={**series.quality, "set_aside": aside},
            )  # fmt: skip
            if not pages:
                break
        return series

    def _series_from_raw(
        self, raw: RawBars, instrument: Instrument, tf: Timeframe, provider: MarketDataProvider, *, newest: bool = False
    ) -> CandleSeries:
        now = self._clock()
        cleaned = clean_bars(raw, tf, instrument.calendar, now)
        data_class = provider.capabilities.data_class
        if data_class is DataClass.LIVE and not tf.is_intraday:
            data_class = DataClass.END_OF_DAY
        if cleaned.refused and data_class.is_real:
            self.quarantine.write(instrument.symbol, tf.value, provider.id, cleaned.refused)
        lost = sum(cleaned.dropped.values())
        series = CandleSeries(
            symbol=instrument.symbol,
            timeframe=tf,
            candles=cleaned.candles,
            source=provider.id,
            data_class=data_class,
            retrieved_at=now,
            has_volume=provider.capabilities.has_volume and any(c.volume > 0 for c in cleaned.candles),
            quality={"dropped_rows": cleaned.dropped},
            forming=cleaned.forming,
            taker_buy_volume=cleaned.taker_buy,
            steps=(
                f"{len(raw):,} {tf.value} bars received from {provider.title}",
                *((f"{lost} impossible or repeated rows left out",) if lost else ()),
            ),
        )
        return self.quarantine.screen(self._with_origin(series, instrument), instrument, newest=newest)

    def import_bars(
        self, symbol: str, timeframe: Timeframe, raw: RawBars, source: str
    ) -> tuple[CandleSeries, dict[str, Any]]:
        """Validate and store bars read from a user's file."""
        if self._db is None:
            raise ConfigurationError("Importing needs a database.")
        instrument = self.resolve(symbol)
        cleaned = clean_bars(raw, timeframe, instrument.calendar, self._clock())
        if not cleaned.candles:
            raise InsufficientDataError("The file had no usable completed bars.")
        series = CandleSeries(
            symbol=instrument.symbol,
            timeframe=timeframe,
            candles=cleaned.candles,
            source=source,
            data_class=DataClass.HISTORICAL_FILE,
            retrieved_at=self._clock(),
            has_volume=any(c.volume > 0 for c in cleaned.candles),
        )
        series = self._scored(series, instrument, len(cleaned.candles), cleaned.dropped)
        with self._db.session() as db:
            storage.save_series(db, series)
        self._cache.clear()
        return series, series.quality

    def backfill(self, symbol: str, timeframe: str | Timeframe, bars: int) -> dict[str, Any]:
        """Fetch history in pages, oldest limit first reached, and store it."""
        if self._db is None:
            raise ConfigurationError("Storing history needs a database.")
        if not 1 <= bars <= 200_000:
            raise InvalidRequestError("History size must be between 1 and 200,000 bars.")
        tf = Timeframe.parse(timeframe)
        instrument = self.resolve(symbol)
        attempts: list[dict[str, str]] = []
        for state in self._candidates(instrument, Feature.CANDLES, simulated=False):
            provider = state.provider
            if not provider.supports_timeframe(tf) or not provider.capabilities.may_store:
                continue
            collected = 0
            end: datetime | None = None
            oldest: datetime | None = None
            while collected < bars:
                page = min(bars - collected, provider.capabilities.max_bars_per_call)
                raw = self._call(state, partial(provider.fetch_candles, instrument, tf, page, end), attempts)
                if raw is None or not len(raw):
                    break
                series = self._series_from_raw(raw, instrument, tf, provider)
                if not len(series) or series.start is None:
                    break
                self._store(self._db, series)
                collected += len(series)
                if oldest is not None and series.start >= oldest:
                    break
                oldest = series.start
                end = oldest - timedelta(seconds=1)
            if collected:
                self._cache.clear()
                return {"symbol": instrument.symbol, "timeframe": tf.value, "source": provider.id, "bars": collected}
        raise self._no_data(instrument, f"{tf.value} history", attempts)

    def stored_coverage(self, symbol: str | None = None) -> list[dict[str, Any]]:
        if self._db is None:
            return []
        with self._db.read_session() as db:
            return [c.as_dict() for c in storage.coverage(db, symbol)]

    # Quotes ---------------------------------------------------------------------------------------------

    def get_quote(
        self, symbol: str, *, require_fresh: bool = False, allow_simulated: bool = True, simulated_only: bool = False
    ) -> MarketQuote:
        """The best available price. With ``require_fresh`` a stale price raises instead of returning."""
        instrument = self.resolve(symbol)
        key = ("quote", instrument.symbol, allow_simulated, simulated_only)
        quote = self._cache.get(key)
        if not isinstance(quote, MarketQuote):
            self._locks.acquire(key)
            try:
                quote = self._cache.get(key)
                if not isinstance(quote, MarketQuote):
                    quote = self._load_quote(instrument, allow_simulated, simulated_only)
                    self._cache.put(key, quote, 2.0 if quote.data_class is DataClass.LIVE else 30.0)
            finally:
                self._locks.release(key)
        annotated = self.annotate_quote(quote, instrument)
        if require_fresh and annotated.is_stale:
            raise StaleMarketDataError(f"The {instrument.symbol} price is stale: {annotated.stale_reason}")
        return annotated

    def _load_quote(self, instrument: Instrument, allow_simulated: bool, simulated_only: bool) -> MarketQuote:
        attempts: list[dict[str, str]] = []
        doubtful: MarketQuote | None = None
        if not simulated_only:
            for state in self._candidates(instrument, Feature.QUOTE, simulated=False):
                provider = state.provider
                quote = self._call(state, partial(provider.fetch_quote, instrument), attempts)
                if quote is None:
                    continue
                quote = self.screen_quote(quote, instrument)
                if quote.doubt is None:
                    return self._or_newer_close(quote, instrument)
                # Another source may confirm the price or have the right one.
                doubtful = doubtful or quote
            if doubtful is not None:
                return doubtful
            fallback = self._quote_from_daily(instrument)
            if fallback is not None:
                return fallback
        if allow_simulated or simulated_only:
            for state in self._candidates(instrument, Feature.QUOTE, simulated=True):
                provider = state.provider
                quote = self._call(state, partial(provider.fetch_quote, instrument), attempts)
                if quote is not None:
                    return quote
        raise self._no_data(instrument, "price", attempts)

    def screen_quote(self, quote: MarketQuote, instrument: Instrument) -> MarketQuote:
        """A new price with what it is a price of, and with the reason when it is not believed yet."""
        provider = next((s.provider for s in self._states if s.provider.id == quote.provider), None)
        return quote.model_copy(
            update={
                "price_kind": provider.price_kind_of(instrument) if provider is not None else quote.price_kind,
                "source_symbol": instrument.provider_symbols.get(quote.provider),
                "doubt": self.quarantine.judge(instrument, quote, partial(self._last_close, instrument)),
            }
        )

    def _last_close(self, instrument: Instrument) -> float | None:
        """The newest stored daily close, as a yardstick for a new price. It is read, never fetched."""
        stored = self._stored(instrument, Timeframe.D1, 1, None)
        fresh = stored is not None and stored.end is not None and self._clock() - stored.end <= timedelta(days=12)
        return stored.candles[-1].close if stored is not None and fresh else None

    def _or_newer_close(self, quote: MarketQuote, instrument: Instrument) -> MarketQuote:
        """The daily bars' close instead, when it is newer than the end-of-day price that a source gave."""
        if quote.data_class in (DataClass.LIVE, DataClass.DELAYED):
            return quote
        session = instrument.calendar.last_completed_session(self._clock())
        if session is None or trading_day(quote.timestamp, instrument) >= session.day:
            return quote
        daily = self._quote_from_daily(instrument)
        return daily if daily is not None and daily.timestamp > quote.timestamp else quote

    def _quote_from_daily(self, instrument: Instrument) -> MarketQuote | None:
        """Last daily close as an end-of-day quote, when no source has a current price."""
        try:
            series = self.get_candles(instrument.symbol, Timeframe.D1, 5, allow_simulated=False)
        except NoMarketDataError:
            return None
        last = series.candles[-1]
        at = bar_close_time(last.timestamp, Timeframe.D1, instrument.calendar)
        data_class = series.data_class if series.data_class is not DataClass.LIVE else DataClass.END_OF_DAY
        try:
            made = quote_from_last(instrument, last.close, at, series.source, data_class)
            kind = PriceKind.CLOSE if series.price_kind is PriceKind.LAST else series.price_kind
            return made.model_copy(update={"price_kind": kind, "source_symbol": series.source_symbol})
        except ProviderError:
            return None

    def annotate_quote(self, quote: MarketQuote, instrument: Instrument | None = None) -> MarketQuote:
        """Work out whether a quote is current, given its kind and the venue's hours."""
        inst = instrument or self.resolve(quote.instrument)
        calendar = inst.calendar
        now = self._clock()
        age = (now - quote.timestamp).total_seconds()
        is_open = calendar.is_open(now)
        reason: str | None = None
        if quote.doubt is not None:
            reason = quote.doubt
        elif age < -60:
            reason = "its timestamp is in the future, so a clock is wrong"
        elif quote.data_class in (DataClass.LIVE, DataClass.DELAYED, DataClass.SIMULATED):
            allowed = self.stale_after_seconds * (4 if quote.data_class is DataClass.DELAYED else 1)
            if is_open:
                if age > allowed:
                    reason = f"it is {_describe_age(age)} old while the market is open"
            else:
                session = calendar.last_completed_session(now)
                if session is None or quote.timestamp < session.close - timedelta(seconds=max(allowed, 3_600)):
                    reason = "it is from before the last session's close"
        else:
            expected = calendar.last_completed_session(now - timedelta(hours=6))
            if expected is not None and trading_day(quote.timestamp, inst) < expected.day:
                reason = f"the newest close available is from {trading_day(quote.timestamp, inst):%d %b %Y}"
        return quote.model_copy(
            update={
                "is_stale": reason is not None,
                "stale_reason": reason,
                "staleness_seconds": round(age, 2),
                "session_open": is_open,
            }
        )

    # Depth and trades -----------------------------------------------------------------------------------

    def get_order_book(self, symbol: str, depth: int = 50) -> OrderBookSnapshot:
        instrument = self.resolve(symbol)
        attempts: list[dict[str, str]] = []
        for state in self._candidates(instrument, Feature.ORDER_BOOK, simulated=False):
            provider = state.provider
            book = self._call(state, partial(provider.fetch_order_book, instrument, depth), attempts)
            if book is not None:
                return book
        raise self._no_data(instrument, "order book", attempts)

    def get_trades(self, symbol: str, limit: int = 500) -> list[TradePrint]:
        instrument = self.resolve(symbol)
        attempts: list[dict[str, str]] = []
        for state in self._candidates(instrument, Feature.TRADES, simulated=False):
            provider = state.provider
            trades = self._call(state, partial(provider.fetch_trades, instrument, limit), attempts)
            if trades:
                return trades
        raise self._no_data(instrument, "trade feed", attempts)

    # Currency conversion --------------------------------------------------------------------------------

    def converter(self, *, simulated: bool = False) -> CurrencyConverter:
        """Exchange rates from the same kind of data as the position, so real and simulated never mix."""

        def lookup(base: str, quote: str) -> FxRate | None:
            instrument = find_instrument(f"{base}{quote}")
            # Tether is a coin, but it is also the money that Binance prices its pairs in.
            if instrument is None or not (instrument.market is MarketClass.FOREX or base == "USDT"):
                return None
            try:
                price = self.get_quote(instrument.symbol, allow_simulated=simulated, simulated_only=simulated)
            except NoMarketDataError:
                return None
            # A reference rate a few days old is fine for conversion; an ancient one is not.
            if price.staleness_seconds > 10 * 86_400:
                return None
            return FxRate(base, quote, price.mid, price.timestamp, price.provider, price.data_class)

        return CurrencyConverter(lookup)

    # Status ---------------------------------------------------------------------------------------------

    def source(self, name: str) -> MarketDataProvider | None:
        """One of the sources in use, for what it offers beside prices. ``None`` when it is not set up."""
        found = next((s.provider for s in self._states if s.provider.id == name), None)
        return found if found is not None and found.configured() else None

    def provider_status(self) -> list[dict[str, Any]]:
        """State of each source. ``connected`` means a real call succeeded within the last hour."""
        now = self._clock()
        out: list[dict[str, Any]] = []
        for state in self._states:
            provider = state.provider
            caps = provider.capabilities
            if not provider.configured():
                status = "not_configured"
            elif state.last_success is None and state.last_failure is None:
                status = "not_tested"
            elif state.breaker.state == "open":
                status = "paused"
            elif state.last_success is not None and (
                state.last_failure is None or state.last_success >= state.last_failure
            ):
                recent = now - state.last_success < timedelta(hours=1)
                status = "connected" if recent else "idle"
            else:
                status = "failing"
            if caps.data_class is DataClass.SIMULATED:
                status = "simulated"
            out.append(
                {
                    "id": provider.id,
                    "title": provider.title,
                    "status": status,
                    "detail": provider.not_configured_reason() if not provider.configured() else state.last_error,
                    "data_class": caps.data_class.value,
                    "features": sorted(f.value for f in caps.features),
                    "timeframes": [t.value for t in caps.timeframes],
                    "requires_key": caps.requires_key,
                    "licence": caps.licence,
                    "documentation": caps.documentation,
                    "circuit_breaker": state.breaker.state,
                    "last_success_at": state.last_success.isoformat() if state.last_success else None,
                    "last_failure_at": state.last_failure.isoformat() if state.last_failure else None,
                    "calls": state.calls,
                    "failures": state.failures,
                    "latency_ms": round(latency, 1) if (latency := provider.latency_ms()) is not None else None,
                }
            )
        return out

    _PROBES = {
        "binance": "BTCUSDT",
        "kraken": "BTCUSD",
        "coinbase": "BTCUSD",
        "twelve_data": "AAPL",
        "alpha_vantage": "IBM",
        "ecb": "EURUSD",
        "upstox": "RELIANCE.NS",
        "simulated": "EURUSD",
    }

    def test_connections(self) -> list[dict[str, Any]]:
        """Make one real call to every configured source and report what happened."""
        results: list[dict[str, Any]] = []
        for state in self._states:
            provider = state.provider
            symbol = self._PROBES.get(provider.id, "BTCUSD")
            attempts: list[dict[str, str]] = []
            instrument = get_instrument(symbol)
            raw = self._call(state, partial(provider.fetch_candles, instrument, Timeframe.D1, 5), attempts)
            series = self._series_from_raw(raw, instrument, Timeframe.D1, provider) if raw is not None else None
            ok = series is not None and len(series) > 0
            results.append(
                {
                    "id": provider.id,
                    "ok": ok,
                    "checked_symbol": symbol,
                    "bars": len(series) if series is not None else 0,
                    "newest_bar": series.end.isoformat() if series is not None and series.end else None,
                    "detail": None if ok else (attempts[-1]["outcome"] if attempts else "returned no bars"),
                }
            )
        return results

    def summary(self) -> dict[str, Any]:
        statuses = self.provider_status()
        real = [s for s in statuses if s["data_class"] != DataClass.SIMULATED.value]
        return {
            "sources": statuses,
            "connected_sources": [s["id"] for s in real if s["status"] == "connected"],
            "simulation_enabled": self.simulation_enabled,
            "active_fx_sessions": active_fx_sessions(self._clock()),
            "stale_after_seconds": self.stale_after_seconds,
        }

    def clear_cache(self) -> None:
        self._cache.clear()

    def close(self) -> None:
        for state in self._states:
            state.provider.close()

    @staticmethod
    def _no_data(instrument: Instrument, what: str, attempts: Sequence[dict[str, str]]) -> NoMarketDataError:
        METRICS.increment("market_data_unavailable_total")
        if not attempts and what in ("order book", "trade feed"):
            hint = "No source for this market gives one."
        elif not attempts:
            hint = "No configured source covers it. Import a price file, or configure a source that does."
        else:
            hint = " ".join(a["outcome"].rstrip(".") + "." for a in attempts)
        return NoMarketDataError(f"No {what} for {instrument.symbol}. {hint}", list(attempts))


def trading_day(stamp: datetime, instrument: Instrument) -> date:
    """The day a price belongs to, by the venue's own clock."""
    local = stamp.astimezone(instrument.calendar.tz)
    return (local - timedelta(seconds=1)).date() if instrument.calendar.kind == "continuous" else local.date()


def _describe_age(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:.0f} seconds"
    if seconds < 7_200:
        return f"{seconds / 60:.0f} minutes"
    if seconds < 172_800:
        return f"{seconds / 3_600:.0f} hours"
    return f"{seconds / 86_400:.0f} days"


def _resample_base(target: Timeframe, provider: MarketDataProvider) -> tuple[Timeframe, int] | None:
    """The coarsest bar a source has that divides ``target`` exactly."""
    for tf in sorted(provider.capabilities.timeframes, key=lambda t: -t.seconds):
        if target is Timeframe.W1 and tf is Timeframe.D1:
            return tf, 5 if provider.id not in ("kraken", "coinbase", "binance") else 7
        if target is Timeframe.MN1 and tf is Timeframe.D1:
            return tf, 31
        if target.is_intraday and tf.seconds < target.seconds and target.seconds % tf.seconds == 0:
            return tf, target.seconds // tf.seconds
    return None


def resample(series: CandleSeries, target: Timeframe, instrument: Instrument, now: datetime) -> CandleSeries:
    """Combine short bars into longer ones, dropping any period that is not finished."""
    if target.seconds <= series.timeframe.seconds:
        raise InvalidRequestError("Bars can only be combined into a longer timeframe.")
    calendar = instrument.calendar
    groups: OrderedDict[datetime, list[int]] = OrderedDict()
    for i, candle in enumerate(series.candles):
        stamp = candle.timestamp
        if target.is_intraday:
            anchor = datetime(1970, 1, 1, tzinfo=UTC)
            if calendar.kind == "session":
                session = calendar.current_session(stamp)
                if session is not None:
                    anchor = session.open
            steps = int((stamp - anchor).total_seconds() // target.seconds)
            key = anchor + timedelta(seconds=steps * target.seconds)
        else:
            day = stamp.date()
            if target is Timeframe.W1:
                day -= timedelta(days=day.weekday())
            elif target is Timeframe.MN1:
                day = day.replace(day=1)
            key = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
        groups.setdefault(key, []).append(i)
    raw = RawBars()
    taker = series.taker_buy_volume
    for key, members in groups.items():
        rows = [series.candles[i] for i in members]
        raw.add(
            key,
            rows[0].open,
            max(r.high for r in rows),
            min(r.low for r in rows),
            rows[-1].close,
            sum(r.volume for r in rows),
            sum(taker[i] for i in members) if taker is not None else None,
        )
    # The first group may be missing its opening bars.
    cleaned = clean_bars(raw, target, calendar, now)
    drop_first = 1 if len(cleaned.candles) > 1 else 0
    return replace(
        series,
        timeframe=target,
        candles=cleaned.candles[drop_first:],
        forming=cleaned.forming,
        taker_buy_volume=cleaned.taker_buy[drop_first:] if cleaned.taker_buy is not None else None,
        notes=(*series.notes, f"Built from {series.timeframe.value} bars."),
        steps=(*series.steps, f"{series.timeframe.value} bars combined into {target.value} bars"),
    )


__all__ = ["DEFAULT_MARKET_DATA_PROVIDERS", "MAX_BARS", "MarketDataService", "build_providers", "resample"]
