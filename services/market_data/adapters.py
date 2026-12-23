"""External market-data adapters (Twelve Data, Alpha Vantage) with injectable HTTPX client & circuit breaker."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

from core.contracts.schemas import MarketClass, MarketQuote, OHLCVCandle
from core.exceptions import ProviderUnavailableError


class ExternalMarketAdapter(Protocol):
    name: str

    def is_configured(self) -> bool: ...

    def health(self) -> dict[str, Any]: ...

    def fetch_quote(self, instrument: str) -> MarketQuote: ...


@dataclass
class CircuitBreakerState:
    failures: int = 0
    open_until: float = 0.0
    threshold: int = 3
    cooldown_seconds: float = 60.0

    def is_open(self) -> bool:
        return self.failures >= self.threshold and time.monotonic() < self.open_until

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            self.open_until = time.monotonic() + self.cooldown_seconds

    def record_success(self) -> None:
        self.failures = 0
        self.open_until = 0.0


@dataclass
class TwelveDataAdapter:
    """Optional Twelve Data REST adapter (requires JARVIS_TWELVE_DATA_API_KEY)."""

    api_key: str | None
    base_url: str = "https://api.twelvedata.com"
    timeout_seconds: float = 5.0
    name: str = "twelve_data"
    breaker: CircuitBreakerState = field(default_factory=CircuitBreakerState)
    client: httpx.Client | None = None

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def health(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "configured": self.is_configured(),
            "circuit_open": self.breaker.is_open(),
            "status": "ready_for_external_activation" if self.is_configured() else "awaiting_credentials",
        }

    def fetch_quote(self, instrument: str) -> MarketQuote:
        if not self.api_key:
            raise ProviderUnavailableError("Twelve Data API key is not configured.")
        if self.breaker.is_open():
            raise ProviderUnavailableError("Twelve Data circuit breaker is open.")
        symbol = f"{instrument[:3]}/{instrument[3:]}" if len(instrument) == 6 else instrument
        try:
            getter = self.client.get if self.client is not None else httpx.get
            resp = getter(
                f"{self.base_url}/price",
                params={"symbol": symbol, "apikey": self.api_key},
                timeout=self.timeout_seconds,
            )
            resp.raise_for_status()
            data = resp.json()
            if "price" not in data:
                raise ProviderUnavailableError(f"Twelve Data error: {data.get('message', 'no price field')}")
            price = float(data["price"])
            self.breaker.record_success()
            return MarketQuote(
                instrument=instrument.upper(),
                market=MarketClass.FOREX,
                bid=price,
                ask=price,
                spread=0.0,
                timestamp=datetime.now(UTC),
                provider=self.name,
                is_verified_external=True,
                is_stale=False,
                staleness_seconds=0.0,
            )
        except Exception as exc:
            self.breaker.record_failure()
            raise ProviderUnavailableError(f"Twelve Data fetch failed: {exc}") from exc


@dataclass
class AlphaVantageAdapter:
    """Optional Alpha Vantage FX REST adapter (requires JARVIS_ALPHA_VANTAGE_API_KEY)."""

    api_key: str | None
    base_url: str = "https://www.alphavantage.co/query"
    timeout_seconds: float = 5.0
    name: str = "alpha_vantage"
    breaker: CircuitBreakerState = field(default_factory=CircuitBreakerState)
    client: httpx.Client | None = None

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def health(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "configured": self.is_configured(),
            "circuit_open": self.breaker.is_open(),
            "status": "ready_for_external_activation" if self.is_configured() else "awaiting_credentials",
        }

    def fetch_quote(self, instrument: str) -> MarketQuote:
        if not self.api_key:
            raise ProviderUnavailableError("Alpha Vantage API key is not configured.")
        if self.breaker.is_open():
            raise ProviderUnavailableError("Alpha Vantage circuit breaker is open.")
        sym = instrument.upper()
        if len(sym) != 6:
            raise ProviderUnavailableError(f"Alpha Vantage FX adapter requires 6-char pair, got '{sym}'.")
        try:
            getter = self.client.get if self.client is not None else httpx.get
            resp = getter(
                self.base_url,
                params={
                    "function": "CURRENCY_EXCHANGE_RATE",
                    "from_currency": sym[:3],
                    "to_currency": sym[3:],
                    "apikey": self.api_key,
                },
                timeout=self.timeout_seconds,
            )
            resp.raise_for_status()
            body = resp.json().get("Realtime Currency Exchange Rate", {})
            if "8. Bid Price" not in body or "9. Ask Price" not in body:
                raise ProviderUnavailableError("Alpha Vantage response missing bid/ask fields.")
            bid = float(body["8. Bid Price"])
            ask = float(body["9. Ask Price"])
            self.breaker.record_success()
            return MarketQuote(
                instrument=sym,
                market=MarketClass.FOREX,
                bid=bid,
                ask=ask,
                spread=round(max(0.0, ask - bid), 5),
                timestamp=datetime.now(UTC),
                provider=self.name,
                is_verified_external=True,
                is_stale=False,
                staleness_seconds=0.0,
            )
        except Exception as exc:
            self.breaker.record_failure()
            raise ProviderUnavailableError(f"Alpha Vantage fetch failed: {exc}") from exc


def validate_candle_series_integrity(candles: list[OHLCVCandle]) -> dict[str, Any]:
    if not candles:
        return {"valid": False, "duplicates": 0, "gaps": 0, "count": 0}
    seen: set[datetime] = set()
    duplicates = 0
    gaps = 0
    prev_ts: datetime | None = None
    expected_step: float | None = None
    for c in candles:
        if c.timestamp in seen:
            duplicates += 1
        seen.add(c.timestamp)
        if prev_ts is not None:
            step = (c.timestamp - prev_ts).total_seconds()
            if expected_step is None and step > 0:
                expected_step = step
            elif expected_step and step > expected_step * 2.5:
                gaps += 1
        prev_ts = c.timestamp
    return {"valid": duplicates == 0, "duplicates": duplicates, "gaps": gaps, "count": len(candles)}


def active_fx_sessions(now: datetime | None = None) -> list[str]:
    ref = now or datetime.now(UTC)
    hour = ref.hour
    sessions: list[str] = []
    if hour >= 22 or hour < 7:
        sessions.append("Sydney")
    if 0 <= hour < 9:
        sessions.append("Tokyo")
    if 7 <= hour < 16:
        sessions.append("London")
    if 12 <= hour < 21:
        sessions.append("New York")
    return sessions or ["Off-Peak"]
