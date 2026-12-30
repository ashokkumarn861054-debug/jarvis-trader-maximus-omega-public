"""Sources that cover currencies and shares: Twelve Data, Alpha Vantage, and European Central Bank rates."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from core.contracts.market import Timeframe
from core.contracts.news import MediaReport
from core.contracts.schemas import MarketClass, MarketQuote
from core.contracts.vocabulary import DataClass, PriceKind
from services.market_data.providers.base import (
    Capabilities,
    Feature,
    JsonHttpClient,
    MarketDataProvider,
    ProviderError,
    RateGate,
    RawBars,
    from_epoch,
    to_float,
)
from services.markets.instruments import Instrument

#: A report counts for an instrument from this share of relevance on, as the news service measures it.
_RELEVANT = 0.3


def _day(raw: str) -> datetime:
    """A trading date as the platform's daily timestamp."""
    return datetime.combine(date.fromisoformat(raw[:10]), datetime.min.time(), tzinfo=UTC)


def quote_from_last(
    instrument: Instrument, price: float, at: datetime, source: str, data_class: DataClass
) -> MarketQuote:
    """Build a two-sided quote around a last price, using the instrument's typical spread.

    The result is marked as estimated. A last price alone would let paper orders fill with no spread.
    """
    if not price > 0:
        raise ProviderError(f"{source}: the price was not usable.")
    half = min(instrument.typical_spread / 2.0, price * 0.05)
    digits = instrument.precision + 2
    bid, ask = round(price - half, digits), round(price + half, digits)
    return MarketQuote(
        instrument=instrument.symbol,
        market=instrument.market,
        bid=bid,
        ask=ask,
        spread=round(ask - bid, digits),
        timestamp=at,
        provider=source,
        data_class=data_class,
        last=price,
        currency=instrument.quote_currency,
        spread_is_estimated=True,
        retrieved_at=datetime.now(UTC),
        is_verified_external=data_class.is_real,
    )


class TwelveDataProvider(MarketDataProvider):
    id = "twelve_data"
    title = "Twelve Data"
    HOST = "api.twelvedata.com"
    capabilities = Capabilities(
        features=frozenset({Feature.CANDLES, Feature.QUOTE}),
        timeframes=(
            Timeframe.M1,
            Timeframe.M5,
            Timeframe.M15,
            Timeframe.M30,
            Timeframe.H1,
            Timeframe.H2,
            Timeframe.H4,
            Timeframe.H8,
            Timeframe.D1,
            Timeframe.W1,
            Timeframe.MN1,
        ),
        max_bars_per_call=5000,
        data_class=DataClass.LIVE,
        requires_key=True,
        licence="Free keys are for personal or internal use: 8 calls a minute and 800 a day.",
        documentation="https://twelvedata.com/docs",
    )
    _INTERVALS: Mapping[Timeframe, str] = {
        Timeframe.M1: "1min",
        Timeframe.M5: "5min",
        Timeframe.M15: "15min",
        Timeframe.M30: "30min",
        Timeframe.H1: "1h",
        Timeframe.H2: "2h",
        Timeframe.H4: "4h",
        Timeframe.H8: "8h",
        Timeframe.D1: "1day",
        Timeframe.W1: "1week",
        Timeframe.MN1: "1month",
    }

    def __init__(self, api_key: str | None, timeout_seconds: float = 8.0, client: httpx.Client | None = None) -> None:
        self._api_key = api_key
        self.http = JsonHttpClient(
            "Twelve Data",
            self.HOST,
            timeout_seconds=timeout_seconds,
            gate=RateGate(((8, 60.0), (800, 86_400.0))),
            client=client,
        )

    def configured(self) -> bool:
        return bool(self._api_key)

    def not_configured_reason(self) -> str:
        return "Set APEX_TWELVE_DATA_API_KEY to use Twelve Data."

    def latency_ms(self) -> float | None:
        return self.http.last_latency_ms

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str, params: Mapping[str, Any]) -> dict[str, Any]:
        body = self.http.get(
            f"https://{self.HOST}/{path}", {**params, "apikey": self._api_key or ""}, accept_error_body=True
        )
        if not isinstance(body, dict):
            raise ProviderError("Twelve Data: unexpected response format.")
        if body.get("status") == "error" or ("code" in body and "message" in body):
            code = body.get("code")
            if code == 429:
                raise ProviderError("Twelve Data: rate limit reached.", retry_after=60.0)
            # The message can quote the request, so only the documented meaning of the code is shown.
            meaning = {
                400: "the request was not accepted",
                401: "the API key was not accepted",
                403: "the current plan does not include this data",
                404: "the symbol was not found",
                414: "the request was too long",
            }.get(code if isinstance(code, int) else 0, f"error code {code}")
            raise ProviderError(f"Twelve Data: {meaning}.", provider_fault=isinstance(code, int) and code >= 500)
        return body

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        params: dict[str, Any] = {
            "symbol": instrument.provider_symbols[self.id],
            "interval": self._INTERVALS[timeframe],
            "outputsize": min(count + 1, self.capabilities.max_bars_per_call),
            "timezone": "UTC",
        }
        if end is not None:
            params["end_date"] = end.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
        body = self._get("time_series", params)
        bars = RawBars()
        for row in body.get("values", []):
            raw = str(row["datetime"])
            # Daily and longer bars are always labelled with the exchange's own date.
            stamp = _day(raw) if len(raw) == 10 else datetime.fromisoformat(raw).replace(tzinfo=UTC)
            bars.add(stamp, row["open"], row["high"], row["low"], row["close"], row.get("volume"))
        return bars

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        body = self._get("quote", {"symbol": instrument.provider_symbols[self.id], "timezone": "UTC"})
        stamp = body.get("last_quote_at") or body.get("timestamp")
        if stamp is None:
            raise ProviderError("Twelve Data: the quote had no timestamp.")
        return quote_from_last(
            instrument, to_float(body.get("close")), from_epoch(float(stamp)), self.id, DataClass.LIVE
        )

    def price_kind_of(self, instrument: Instrument) -> PriceKind:
        """Currencies and metals have no single exchange, so their price is only what some dealers show."""
        loose = instrument.market in (MarketClass.FOREX, MarketClass.COMMODITIES)
        return PriceKind.INDICATIVE if loose else PriceKind.LAST


class AlphaVantageProvider(MarketDataProvider):
    id = "alpha_vantage"
    title = "Alpha Vantage"
    HOST = "www.alphavantage.co"
    capabilities = Capabilities(
        features=frozenset({Feature.CANDLES, Feature.QUOTE}),
        timeframes=(Timeframe.D1,),
        max_bars_per_call=100,
        data_class=DataClass.END_OF_DAY,
        requires_key=True,
        licence="Free keys are for personal, non-commercial use and return the latest 100 days.",
        documentation="https://www.alphavantage.co/documentation/",
    )

    def __init__(self, api_key: str | None, timeout_seconds: float = 8.0, client: httpx.Client | None = None) -> None:
        self._api_key = api_key
        self.http = JsonHttpClient(
            "Alpha Vantage",
            self.HOST,
            timeout_seconds=timeout_seconds,
            gate=RateGate(((1, 1.2), (25, 86_400.0))),
            client=client,
        )

    def configured(self) -> bool:
        return bool(self._api_key)

    def not_configured_reason(self) -> str:
        return "Set APEX_ALPHA_VANTAGE_API_KEY to use Alpha Vantage."

    def latency_ms(self) -> float | None:
        return self.http.last_latency_ms

    def close(self) -> None:
        self.http.close()

    def _get(self, params: Mapping[str, Any], expected: str) -> dict[str, Any]:
        body = self.http.get(f"https://{self.HOST}/query", {**params, "apikey": self._api_key or ""})
        section = body.get(expected) if isinstance(body, dict) else None
        if isinstance(section, dict) and section:
            return section
        # Alpha Vantage reports limits, plan restrictions, and bad symbols as a 200 response with a message.
        # The text can contain the key, so only the message type is reported.
        keys = ", ".join(sorted(str(k) for k in body)) if isinstance(body, dict) else type(body).__name__
        limited = isinstance(body, dict) and bool({"Note", "Information"} & set(body))
        raise ProviderError(
            f"Alpha Vantage returned no '{expected}' (it answered with: {keys or 'nothing'}).",
            provider_fault=False,
            retry_after=3_600.0 if limited else None,
        )

    @staticmethod
    def news_name(instrument: Instrument) -> str | None:
        """What the news service calls an instrument. It covers US shares, coins, and currencies."""
        if instrument.market is MarketClass.CRYPTO:
            return f"CRYPTO:{instrument.base_currency}" if instrument.base_currency else None
        if instrument.market is MarketClass.FOREX:
            return f"FOREX:{instrument.base_currency}" if instrument.base_currency else None
        symbol = instrument.provider_symbols.get("alpha_vantage", "")
        return symbol if symbol.isalpha() else None

    def news(self, instrument: Instrument) -> list[MediaReport]:
        """Reports that are mostly about an instrument, with the service's own score of their tone for it.

        One reading takes one of the 25 requests that a free key has each day.
        """
        name = self.news_name(instrument)
        if name is None:
            return []
        body = self.http.get(
            f"https://{self.HOST}/query",
            {"function": "NEWS_SENTIMENT", "tickers": name, "limit": 50, "apikey": self._api_key or ""},
        )
        feed = body.get("feed") if isinstance(body, dict) else None
        if not isinstance(feed, list):
            # The text of the answer can contain the key, so it is not repeated.
            raise ProviderError(
                "Alpha Vantage returned no news. The key's daily limit may be used up.", provider_fault=False
            )
        found = []
        for row in feed:
            about = next(
                (t for t in row.get("ticker_sentiment") or [] if isinstance(t, dict) and t.get("ticker") == name), None
            )
            if about is None or not to_float(about.get("relevance_score")) >= _RELEVANT:
                continue
            try:
                at = datetime.strptime(str(row.get("time_published")), "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
            except ValueError:
                continue
            score = to_float(about.get("ticker_sentiment_score"))
            found.append(
                MediaReport(
                    str(row.get("title") or ""), str(row.get("url") or ""), at, str(row.get("source") or "Unnamed"),
                    max(-1.0, min(1.0, score)) if score == score else None,
                )
            )  # fmt: skip
        return found

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        if end is not None:
            raise ProviderError("Alpha Vantage free keys return the latest 100 days only.", provider_fault=False)
        symbol = instrument.provider_symbols[self.id]
        # No "outputsize": the default is the latest 100 days, which is what free keys are given.
        if instrument.market is MarketClass.FOREX:
            section = self._get(
                {"function": "FX_DAILY", "from_symbol": symbol[:3], "to_symbol": symbol[3:]}, "Time Series FX (Daily)"
            )
        else:
            section = self._get({"function": "TIME_SERIES_DAILY", "symbol": symbol}, "Time Series (Daily)")
        bars = RawBars()
        for day, row in section.items():
            bars.add(_day(day), row["1. open"], row["2. high"], row["3. low"], row["4. close"], row.get("5. volume"))
        return bars

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        symbol = instrument.provider_symbols[self.id]
        if instrument.market is MarketClass.FOREX:
            row = self._get(
                {"function": "CURRENCY_EXCHANGE_RATE", "from_currency": symbol[:3], "to_currency": symbol[3:]},
                "Realtime Currency Exchange Rate",
            )
            at = datetime.fromisoformat(str(row["6. Last Refreshed"])).replace(tzinfo=UTC)
            bid, ask = to_float(row.get("8. Bid Price")), to_float(row.get("9. Ask Price"))
            if not (0 < bid <= ask):
                return quote_from_last(instrument, to_float(row["5. Exchange Rate"]), at, self.id, DataClass.LIVE)
            return MarketQuote(
                instrument=instrument.symbol,
                market=instrument.market,
                bid=bid,
                ask=ask,
                spread=ask - bid,
                timestamp=at,
                provider=self.id,
                data_class=DataClass.LIVE,
                last=to_float(row["5. Exchange Rate"]),
                currency=instrument.quote_currency,
                retrieved_at=datetime.now(UTC),
                is_verified_external=True,
            )
        row = self._get({"function": "GLOBAL_QUOTE", "symbol": symbol}, "Global Quote")
        day = _day(str(row["07. latest trading day"]))
        session = instrument.calendar.session(day.date())
        return quote_from_last(
            instrument,
            to_float(row["05. price"]),
            session.close if session else day,
            self.id,
            DataClass.END_OF_DAY,
        )


class FrankfurterProvider(MarketDataProvider):
    """Daily reference rates of the European Central Bank, served by Frankfurter.

    One rate per working day, with no range and no bid or ask. Good for converting profit between currencies
    and for slow research. Not a dealing price.

    Without a named bank the service averages over a hundred of them and fills in weekends. That average moves
    about half as much as the traded market does, which would make every currency look calmer than it is.
    """

    id = "ecb"
    title = "European Central Bank (via Frankfurter)"
    HOST = "api.frankfurter.dev"
    BANK = "ECB"
    #: The service allows ten requests a minute for ranges that start more than about five years back.
    LONG_RANGE_YEARS = 5
    capabilities = Capabilities(
        features=frozenset({Feature.CANDLES}),
        timeframes=(Timeframe.D1,),
        max_bars_per_call=2000,
        data_class=DataClass.END_OF_DAY,
        has_volume=False,
        price_kind=PriceKind.REFERENCE,
        licence="Free, no key. Source: European Central Bank, for information only. Pairs without the euro are "
        "calculated from two of its rates.",
        documentation="https://frankfurter.dev/",
    )

    def __init__(self, timeout_seconds: float = 8.0, client: httpx.Client | None = None) -> None:
        self.http = JsonHttpClient(
            "Frankfurter", self.HOST, timeout_seconds=timeout_seconds, gate=RateGate(((5, 1.0),)), client=client
        )
        # Kept below the service's own limit, because reaching that would pause short requests as well.
        self._long_ranges = RateGate(((8, 60.0),))

    def latency_ms(self) -> float | None:
        return self.http.last_latency_ms

    def close(self) -> None:
        self.http.close()

    def supports(self, instrument: Instrument, feature: Feature) -> bool:
        return super().supports(instrument, feature) and instrument.market is MarketClass.FOREX

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        base, quote = instrument.provider_symbols[self.id].split("/")
        stop = (end or datetime.now(UTC)).date()
        # Five rates a week, with room for holidays.
        start = stop - timedelta(days=int(min(count, self.capabilities.max_bars_per_call) * 7 / 5) + 12)
        earliest = date(datetime.now(UTC).year - self.LONG_RANGE_YEARS, 1, 1)
        if start < earliest:
            wait = self._long_ranges.try_acquire()
            if wait > 0 and stop <= earliest:
                raise ProviderError(
                    f"Frankfurter: old rates are limited to a few requests a minute; next one in {wait:.0f} s.",
                    provider_fault=False,
                )
            if wait > 0:
                # Answer with the last five years now, and not with an error.
                start = earliest
        rows = self.http.get(
            f"https://{self.HOST}/v2/rates",
            {
                "from": start.isoformat(),
                "to": stop.isoformat(),
                "base": base,
                "quotes": quote,
                "providers": self.BANK,
            },
        )
        if not isinstance(rows, list):
            raise ProviderError("Frankfurter: unexpected response format.")
        bars = RawBars()
        for row in rows:
            if row.get("base") == base and row.get("quote") == quote:
                rate = row["rate"]
                bars.add(_day(str(row["date"])), rate, rate, rate, rate)
        return bars
