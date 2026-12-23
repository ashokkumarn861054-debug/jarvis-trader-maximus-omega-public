"""Provider-independent market data service with staleness checks and honest provenance."""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from adapters.forex.registry import FOREX_INSTRUMENTS, get_instrument_spec
from core.contracts.schemas import MarketClass, MarketQuote, OHLCVCandle
from core.exceptions import InsufficientDataError, ProviderUnavailableError, StaleMarketDataError

TIMEFRAME_DELTA: dict[str, timedelta] = {
    "M1": timedelta(minutes=1),
    "M5": timedelta(minutes=5),
    "M15": timedelta(minutes=15),
    "M30": timedelta(minutes=30),
    "H1": timedelta(hours=1),
    "H4": timedelta(hours=4),
    "D1": timedelta(days=1),
    "W1": timedelta(weeks=1),
}

# Reference anchor prices used strictly for deterministic paper/research simulation fixtures.
# Tagged is_verified_external=False so they are NEVER presented as live external market quotes.
_SIMULATION_ANCHORS: dict[str, float] = {
    "EURUSD": 1.08500,
    "GBPUSD": 1.26800,
    "USDJPY": 152.400,
    "AUDUSD": 0.65400,
    "USDCAD": 1.38200,
    "USDCHF": 0.87900,
    "EURGBP": 0.85550,
}


class MarketDataService:
    """Provides validated quotes & OHLCV candles with explicit staleness and provenance checks."""

    def __init__(self, stale_threshold_seconds: int = 300, external_api_key: str | None = None) -> None:
        self.stale_threshold_seconds = stale_threshold_seconds
        self.external_api_key = external_api_key
        self._injected_quotes: dict[str, MarketQuote] = {}

    def inject_quote_for_testing(self, quote: MarketQuote) -> None:
        """Allow deterministic tests to inject fresh or stale quotes."""
        self._injected_quotes[quote.instrument.upper()] = quote

    def provider_health(self) -> dict[str, Any]:
        return {
            "primary_provider": "deterministic_forex_fixture",
            "validated_markets": ["forex"],
            "external_live_feed_configured": bool(self.external_api_key),
            "stale_threshold_seconds": self.stale_threshold_seconds,
            "note": (
                "Deterministic Forex simulation feed active for demo/research. "
                "Configure JARVIS_TWELVE_DATA_API_KEY or JARVIS_ALPHA_VANTAGE_API_KEY "
                "for live external market quotes."
            ),
        }

    def validate_quote_freshness(self, quote: MarketQuote, now: datetime | None = None) -> MarketQuote:
        ref = now or datetime.now(UTC)
        age = (ref - quote.timestamp).total_seconds()
        is_stale = age > self.stale_threshold_seconds or age < -60
        updated = quote.model_copy(update={"is_stale": is_stale, "staleness_seconds": round(age, 2)})
        if is_stale:
            raise StaleMarketDataError(
                f"Quote for {quote.instrument} is stale ({age:.1f}s > {self.stale_threshold_seconds}s)."
            )
        return updated

    def get_quote(self, instrument: str, require_fresh: bool = True) -> MarketQuote:
        sym = instrument.upper().replace("/", "")
        if sym in self._injected_quotes:
            q = self._injected_quotes[sym]
            return self.validate_quote_freshness(q) if require_fresh else q

        spec = FOREX_INSTRUMENTS.get(sym)
        if spec is None:
            raise ProviderUnavailableError(f"Instrument '{sym}' is not in the validated Forex adapter registry.")

        candles = self.get_ohlcv(sym, timeframe="H1", count=60)
        mid = candles[-1].close
        half_spread = (spec.typical_spread_pips * spec.pip_size) / 2.0
        bid = round(mid - half_spread, spec.precision)
        ask = round(mid + half_spread, spec.precision)
        quote = MarketQuote(
            instrument=sym,
            market=MarketClass.FOREX,
            bid=bid,
            ask=ask,
            spread=round(ask - bid, spec.precision),
            timestamp=datetime.now(UTC),
            provider="deterministic_forex_fixture",
            is_verified_external=False,
            is_stale=False,
            staleness_seconds=0.0,
        )
        return self.validate_quote_freshness(quote) if require_fresh else quote

    def get_ohlcv(
        self,
        instrument: str,
        timeframe: str = "H1",
        count: int = 120,
        regime: str = "trend_up",
    ) -> list[OHLCVCandle]:
        """Return deterministic reproducible OHLCV candles for validated Forex instruments."""
        sym = instrument.upper().replace("/", "")
        spec = get_instrument_spec(sym)
        if spec is None or not spec.validated:
            raise ProviderUnavailableError(
                f"Validated OHLCV feed is only available for Forex instruments; '{sym}' is unavailable."
            )
        if count < 10 or count > 2000:
            raise InsufficientDataError("Candle count must be between 10 and 2000.")
        delta = TIMEFRAME_DELTA.get(timeframe.upper(), timedelta(hours=1))
        anchor = _SIMULATION_ANCHORS[sym]
        pip = spec.pip_size
        seed = int(hashlib.sha256(f"{sym}:{timeframe}:{regime}".encode()).hexdigest()[:8], 16)

        now = datetime.now(UTC).replace(second=0, microsecond=0)
        start = now - delta * count
        candles: list[OHLCVCandle] = []
        price = anchor

        for i in range(count):
            # Deterministic smooth wave + gentle drift (no random global state)
            phase = (i + (seed % 37)) * 0.22
            if regime == "trend_up":
                drift = 0.8 * pip
            elif regime == "trend_down":
                drift = -0.8 * pip
            else:
                drift = 0.0
            wave = math.sin(phase) * 6.5 * pip + math.cos(phase * 0.45) * 3.0 * pip
            open_p = price
            close_p = max(pip * 10, open_p + drift + wave * 0.25)
            wick_up = abs(math.sin(phase * 1.7)) * 5.0 * pip + 1.5 * pip
            wick_dn = abs(math.cos(phase * 1.3)) * 5.0 * pip + 1.5 * pip
            high_p = max(open_p, close_p) + wick_up
            low_p = max(pip * 5, min(open_p, close_p) - wick_dn)
            vol = round(1200.0 + abs(math.sin(phase * 0.9)) * 900.0 + (i % 7) * 55.0, 2)

            candles.append(
                OHLCVCandle(
                    timestamp=start + delta * (i + 1),
                    open=round(open_p, spec.precision),
                    high=round(high_p, spec.precision),
                    low=round(low_p, spec.precision),
                    close=round(close_p, spec.precision),
                    volume=vol,
                )
            )
            price = close_p
        return candles
