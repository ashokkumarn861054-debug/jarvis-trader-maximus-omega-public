"""Shared contract and safety equipment for market data providers.

A provider only translates one source into the platform's own types. Whether to call it, in which order, and
what to do when it fails is decided by :class:`services.market_data.service.MarketDataService`.
"""

from __future__ import annotations

import json
import random
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

import httpx

from core.contracts.market import CandleSeries, OrderBookSnapshot, Timeframe, TradePrint
from core.contracts.schemas import MarketQuote, OHLCVCandle
from core.contracts.vocabulary import DataClass, PriceKind
from core.exceptions import ProviderUnavailableError
from services.markets.instruments import Instrument


class Feature(StrEnum):
    CANDLES = "candles"
    QUOTE = "quote"
    ORDER_BOOK = "order_book"
    TRADES = "trades"
    STREAM = "stream"


class ProviderError(ProviderUnavailableError):
    """A provider call failed.

    ``provider_fault`` separates trouble at the source (timeouts, server errors, rate limits) from a request
    the source answered properly but could not satisfy (an unknown symbol). Only the first kind counts towards
    opening the circuit breaker.
    """

    def __init__(self, message: str, *, provider_fault: bool = True, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.provider_fault = provider_fault
        self.retry_after = retry_after


@dataclass(frozen=True)
class Capabilities:
    features: frozenset[Feature]
    timeframes: tuple[Timeframe, ...]
    max_bars_per_call: int
    data_class: DataClass
    requires_key: bool = False
    has_volume: bool = True
    has_bid_ask: bool = False
    licence: str = ""
    documentation: str = ""
    may_store: bool = True
    #: Whether a request can end in the past, so that older bars can be fetched page by page.
    pages_back: bool = False
    #: What a price from here is a price of.
    price_kind: PriceKind = PriceKind.LAST
    #: Whether older prices of a share are restated after a split or a bonus issue. False where that is not known.
    adjusts_splits: bool = False


class CircuitBreaker:
    """Stops calling a failing source, then lets one trial call through after a pause."""

    def __init__(
        self, threshold: int = 3, cooldown_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.threshold = threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_running = False
        self._cooldown = cooldown_seconds

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_at is None:
                return "closed"
            return "half_open" if self._clock() - self._opened_at >= self._cooldown else "open"

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if self._clock() - self._opened_at < self._cooldown or self._trial_running:
                return False
            self._trial_running = True
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
            self._trial_running = False
            self._cooldown = self.cooldown_seconds

    def record_failure(self, retry_after: float | None = None) -> None:
        with self._lock:
            self._failures += 1
            failed_trial = self._trial_running
            self._trial_running = False
            if failed_trial or self._failures >= self.threshold or retry_after is not None:
                self._opened_at = self._clock()
                # A source that keeps failing its trial call is left alone for longer each time.
                base = min(self._cooldown * 2, 1_800.0) if failed_trial else self.cooldown_seconds
                self._cooldown = max(base, retry_after or 0.0)

    def release(self) -> None:
        """End a trial that said nothing about the source's health, such as an unknown symbol."""
        with self._lock:
            self._trial_running = False


class RateGate:
    """Client-side limit so the platform never exceeds a provider's published quota."""

    def __init__(self, limits: tuple[tuple[int, float], ...], clock: Callable[[], float] = time.monotonic) -> None:
        self._limits = limits
        self._clock = clock
        self._lock = threading.Lock()
        self._calls: deque[float] = deque()

    def try_acquire(self) -> float:
        """Take a slot and return 0, or return the seconds to wait without taking one."""
        with self._lock:
            now = self._clock()
            longest = max((window for _, window in self._limits), default=0.0)
            while self._calls and now - self._calls[0] >= longest:
                self._calls.popleft()
            for maximum, window in self._limits:
                recent = [t for t in self._calls if now - t < window]
                if len(recent) >= maximum:
                    return max(0.001, window - (now - recent[-maximum]))
            self._calls.append(now)
            return 0.0

    def used(self, window: float) -> int:
        with self._lock:
            now = self._clock()
            return sum(1 for t in self._calls if now - t < window)


class JsonHttpClient:
    """GET requests for JSON with a time limit, a size limit, one retry, and no leaked keys.

    Redirects are refused: a market data endpoint has no reason to send the platform, or its API key,
    somewhere else.
    """

    MAX_BYTES = 16 * 1024 * 1024

    def __init__(
        self,
        provider: str,
        allowed_host: str,
        *,
        timeout_seconds: float = 8.0,
        gate: RateGate | None = None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.provider = provider
        self.allowed_host = allowed_host
        self.gate = gate
        self.last_latency_ms: float | None = None
        self._sleep = sleep
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds)),
            headers={"User-Agent": "apex-quantum", "Accept": "application/json"},
            follow_redirects=False,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )

    def close(self) -> None:
        self._client.close()

    def get(self, url: str, params: Mapping[str, Any] | None = None, *, accept_error_body: bool = False) -> Any:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != self.allowed_host:
            raise ProviderError(f"{self.provider}: refused to call an unexpected address.", provider_fault=False)
        last: ProviderError | None = None
        for attempt in range(2):
            if attempt:
                # Retry jitter, not a secret.
                self._sleep(0.2 + random.random() * 0.3)  # noqa: S311  # nosec B311
            try:
                return self._get_once(url, params, accept_error_body)
            except ProviderError as exc:
                last = exc
                if not exc.provider_fault or exc.retry_after is not None:
                    raise
        raise last or ProviderError(f"{self.provider}: request failed.")

    def _take_turn(self, gate: RateGate) -> None:
        """Wait briefly for a free slot. Another thread may take it first, so ask again, but not for long."""
        waited = 0.0
        while (wait := gate.try_acquire()) > 0:
            if wait > 2.0 or (waited > 0 and waited + wait > 1.5):
                raise ProviderError(
                    f"{self.provider}: the request quota is used up; next call in {max(1.0, wait):.0f} s.",
                    provider_fault=False,
                )
            self._sleep(wait)
            waited += wait

    def _get_once(self, url: str, params: Mapping[str, Any] | None, accept_error_body: bool) -> Any:
        if self.gate is not None:
            self._take_turn(self.gate)
        started = time.perf_counter()
        try:
            with self._client.stream("GET", url, params=dict(params or {})) as response:
                status = response.status_code
                retry_header = response.headers.get("retry-after", "")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > self.MAX_BYTES:
                        raise ProviderError(f"{self.provider}: the response was larger than allowed.")
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{self.provider}: no answer within the time limit.") from exc
        except httpx.HTTPError as exc:
            # The exception text can contain the full URL, including an API key, so only its type is reported.
            raise ProviderError(f"{self.provider}: connection failed ({type(exc).__name__}).") from exc
        finally:
            self.last_latency_ms = (time.perf_counter() - started) * 1000.0

        if status == 429:
            retry = float(retry_header) if retry_header.replace(".", "", 1).isdigit() else 60.0
            raise ProviderError(f"{self.provider}: rate limit reached.", retry_after=retry)
        if status >= 500:
            raise ProviderError(f"{self.provider}: server error {status}.")
        if 300 <= status < 400:
            raise ProviderError(f"{self.provider}: unexpected redirect refused.")
        try:
            payload = json.loads(bytes(body))
        except ValueError as exc:
            if status >= 400:
                raise ProviderError(f"{self.provider}: request refused with status {status}.") from exc
            raise ProviderError(f"{self.provider}: the response was not valid JSON.") from exc
        if status >= 400 and not accept_error_body:
            # 401, 403, and 404 repeat until something changes, so they do not count as an outage.
            raise ProviderError(f"{self.provider}: request refused with status {status}.", provider_fault=False)
        return payload


@dataclass
class RawBars:
    """Bars as read from a source, before cleaning. ``stamps`` follow the :class:`CandleSeries` convention."""

    stamps: list[datetime] = field(default_factory=list)
    opens: list[float] = field(default_factory=list)
    highs: list[float] = field(default_factory=list)
    lows: list[float] = field(default_factory=list)
    closes: list[float] = field(default_factory=list)
    volumes: list[float] = field(default_factory=list)
    taker_buy: list[float] | None = None

    def add(
        self, stamp: datetime, o: Any, h: Any, low: Any, c: Any, volume: Any = 0.0, taker_buy: Any | None = None
    ) -> None:
        self.stamps.append(stamp)
        self.opens.append(to_float(o))
        self.highs.append(to_float(h))
        self.lows.append(to_float(low))
        self.closes.append(to_float(c))
        self.volumes.append(to_float(volume, default=0.0))
        if taker_buy is not None:
            if self.taker_buy is None:
                self.taker_buy = []
            self.taker_buy.append(to_float(taker_buy, default=0.0))

    def __len__(self) -> int:
        return len(self.stamps)


def to_float(value: Any, default: float = float("nan")) -> float:
    """Numbers and numeric strings to float. Anything else becomes ``default`` and is dropped by validation."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def from_epoch(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, tz=UTC)


class MarketDataProvider:
    """Base class. Subclasses override the calls they support."""

    id: str = "base"
    title: str = "Base"
    capabilities: Capabilities

    def configured(self) -> bool:
        return True

    def not_configured_reason(self) -> str:
        return ""

    def supports(self, instrument: Instrument, feature: Feature) -> bool:
        return feature in self.capabilities.features and self.id in instrument.provider_symbols

    def price_kind_of(self, instrument: Instrument) -> PriceKind:
        return self.capabilities.price_kind

    def supports_timeframe(self, timeframe: Timeframe) -> bool:
        return timeframe in self.capabilities.timeframes

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        raise ProviderError(f"{self.title} does not supply bars.", provider_fault=False)

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        raise ProviderError(f"{self.title} does not supply quotes.", provider_fault=False)

    def fetch_order_book(self, instrument: Instrument, depth: int) -> OrderBookSnapshot:
        raise ProviderError(f"{self.title} does not supply order books.", provider_fault=False)

    def fetch_trades(self, instrument: Instrument, limit: int) -> list[TradePrint]:
        raise ProviderError(f"{self.title} does not supply trades.", provider_fault=False)

    def latency_ms(self) -> float | None:
        return None

    def close(self) -> None:
        return None


__all__ = [
    "Capabilities",
    "CandleSeries",
    "CircuitBreaker",
    "Feature",
    "JsonHttpClient",
    "MarketDataProvider",
    "OHLCVCandle",
    "ProviderError",
    "RateGate",
    "RawBars",
    "from_epoch",
    "to_float",
]
