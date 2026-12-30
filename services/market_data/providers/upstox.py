"""Upstox historical and intraday bars for NSE and BSE.

Off by default. Upstox's API usage policy allows storing the data, back-testing, and paper trading for
private use only, forbids showing it to other people, and expects the user to hold an Upstox account. Setting
``APEX_UPSTOX_PRIVATE_USE_ACK=true`` confirms that, and the application then refuses new registrations once
one account exists.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote as url_quote
from zoneinfo import ZoneInfo

import httpx

from core.contracts.market import Timeframe
from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataClass
from services.market_data.providers.base import (
    Capabilities,
    Feature,
    JsonHttpClient,
    MarketDataProvider,
    ProviderError,
    RateGate,
    RawBars,
)
from services.market_data.providers.keyed import quote_from_last
from services.markets.instruments import Instrument

_IST = ZoneInfo("Asia/Kolkata")


class UpstoxProvider(MarketDataProvider):
    id = "upstox"
    title = "Upstox market data"
    HOST = "api.upstox.com"
    capabilities = Capabilities(
        features=frozenset({Feature.CANDLES, Feature.QUOTE}),
        timeframes=(
            Timeframe.M1,
            Timeframe.M3,
            Timeframe.M5,
            Timeframe.M15,
            Timeframe.M30,
            Timeframe.H1,
            Timeframe.H2,
            Timeframe.H4,
            Timeframe.D1,
            Timeframe.W1,
            Timeframe.MN1,
        ),
        max_bars_per_call=5000,
        data_class=DataClass.LIVE,
        # Its documents do not say so. Read from its history on 30 December 2026: no break at the splits or bonus issues
        # of Reliance and Nestlé (2024), HDFC Bank (2025), Bajaj Finserv and Tata Steel (2022), and IRCTC (2021).
        adjusts_splits=True,
        licence="Private use only, with an Upstox account. Must not be shown to other people.",
        documentation="https://upstox.com/developer/api-documentation/v3/get-historical-candle-data",
    )
    _UNITS: Mapping[Timeframe, tuple[str, int]] = {
        Timeframe.M1: ("minutes", 1),
        Timeframe.M3: ("minutes", 3),
        Timeframe.M5: ("minutes", 5),
        Timeframe.M15: ("minutes", 15),
        Timeframe.M30: ("minutes", 30),
        Timeframe.H1: ("hours", 1),
        Timeframe.H2: ("hours", 2),
        Timeframe.H4: ("hours", 4),
        Timeframe.D1: ("days", 1),
        Timeframe.W1: ("weeks", 1),
        Timeframe.MN1: ("months", 1),
    }

    def __init__(
        self, private_use_confirmed: bool, timeout_seconds: float = 8.0, client: httpx.Client | None = None
    ) -> None:
        self._confirmed = private_use_confirmed
        self.http = JsonHttpClient(
            "Upstox",
            self.HOST,
            timeout_seconds=timeout_seconds,
            gate=RateGate(((20, 1.0), (400, 60.0), (1800, 1800.0))),
            client=client,
        )

    def configured(self) -> bool:
        return self._confirmed

    def not_configured_reason(self) -> str:
        return (
            "Upstox data is for private use by an Upstox account holder. "
            "Set APEX_UPSTOX_PRIVATE_USE_ACK=true to confirm that and switch it on."
        )

    def latency_ms(self) -> float | None:
        return self.http.last_latency_ms

    def close(self) -> None:
        self.http.close()

    def _candles(self, path: str) -> list[list[Any]]:
        body = self.http.get(f"https://{self.HOST}/v3/historical-candle/{path}", accept_error_body=True)
        if not isinstance(body, dict) or body.get("status") != "success":
            errors = body.get("errors") if isinstance(body, dict) else None
            first = errors[0] if isinstance(errors, list) and errors else {}
            code = str(first.get("errorCode") or first.get("error_code") or "unknown")[:20]
            raise ProviderError(
                f"Upstox refused the request ({code}): {str(first.get('message', 'no detail'))[:120]}",
                provider_fault=False,
            )
        candles = (body.get("data") or {}).get("candles")
        if not isinstance(candles, list):
            raise ProviderError("Upstox: unexpected response format.")
        return candles

    @staticmethod
    def _longest_span(timeframe: Timeframe) -> timedelta:
        """Documented maximum range of one call."""
        if timeframe.seconds <= 900:
            return timedelta(days=28)
        if timeframe.is_intraday:
            return timedelta(days=88)
        return timedelta(days=3_640)

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        key = url_quote(instrument.provider_symbols[self.id], safe="")
        unit, interval = self._UNITS[timeframe]
        stop: date = (end or datetime.now(UTC)).astimezone(_IST).date()
        rows: list[list[Any]] = []
        if end is None and timeframe.seconds <= 86_400:
            # The current session is served by a separate endpoint and is absent from the history.
            rows.extend(self._candles(f"intraday/{key}/{unit}/{interval}"))
        per_day = instrument.calendar.session_seconds() / timeframe.seconds if timeframe.is_intraday else 1.0
        span = self._longest_span(timeframe)
        needed_days = {Timeframe.W1: count * 7, Timeframe.MN1: count * 31}.get(
            timeframe, int(count / max(1.0, per_day) * 365.25 / 245) + 8
        )
        # A weekly or monthly request that begins before the first day of the archive is refused as a whole.
        archive = date(2022, 1, 1) if timeframe.is_intraday else date(2000, 1, 1)
        earliest = max(archive, stop - timedelta(days=needed_days))
        for _ in range(12):
            if stop < earliest:
                break
            begin = max(earliest, stop - span)
            chunk = self._candles(f"{key}/{unit}/{interval}/{stop.isoformat()}/{begin.isoformat()}")
            rows.extend(chunk)
            if begin <= earliest or not chunk or len(rows) >= count + 1:
                break
            stop = begin - timedelta(days=1)
        bars = RawBars()
        for row in rows:
            local = datetime.fromisoformat(str(row[0]))
            stamp = (
                local.astimezone(UTC)
                if timeframe.is_intraday
                else datetime.combine(local.astimezone(_IST).date(), datetime.min.time(), tzinfo=UTC)
            )
            bars.add(stamp, row[1], row[2], row[3], row[4], row[5])
        return bars

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        """Last traded price from the newest one-minute bar. Upstox's quote endpoint needs a login."""
        key = url_quote(instrument.provider_symbols[self.id], safe="")
        rows = self._candles(f"intraday/{key}/minutes/1")
        live = True
        if not rows:
            stop = datetime.now(_IST).date()
            rows = self._candles(f"{key}/days/1/{stop.isoformat()}/{(stop - timedelta(days=12)).isoformat()}")
            live = False
        if not rows:
            raise ProviderError("Upstox returned no recent price for this symbol.", provider_fault=False)
        newest = max(rows, key=lambda row: str(row[0]))
        start = datetime.fromisoformat(str(newest[0]))
        if live:
            # The minute bar's close is at most one minute after its start, and never in the future.
            at = min(start.astimezone(UTC) + timedelta(minutes=1), datetime.now(UTC))
            return quote_from_last(instrument, float(newest[4]), at, self.id, DataClass.LIVE)
        session = instrument.calendar.session(start.astimezone(_IST).date())
        at = session.close if session else start.astimezone(UTC)
        return quote_from_last(instrument, float(newest[4]), at, self.id, DataClass.END_OF_DAY)
