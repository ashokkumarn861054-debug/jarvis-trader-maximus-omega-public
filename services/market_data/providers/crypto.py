"""Public crypto market data: Binance, Kraken, and Coinbase Exchange.

Written from each exchange's public API documentation and compared with live answers on 29 December 2026.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from core.contracts.market import OrderBookSnapshot, Timeframe, TradePrint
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
    from_epoch,
    to_float,
)
from services.markets.instruments import Instrument


def _levels(rows: Any, depth: int) -> tuple[tuple[float, float], ...]:
    out: list[tuple[float, float]] = []
    for row in rows if isinstance(rows, list) else []:
        price, size = to_float(row[0]), to_float(row[1])
        if price > 0 and size > 0:
            out.append((price, size))
    return tuple(out[:depth])


def build_order_book(
    symbol: str, bids: Any, asks: Any, source: str, depth: int, sequence: int | None = None
) -> OrderBookSnapshot:
    book = OrderBookSnapshot(
        symbol=symbol,
        bids=tuple(sorted(_levels(bids, depth), key=lambda level: -level[0])),
        asks=tuple(sorted(_levels(asks, depth), key=lambda level: level[0])),
        source=source,
        retrieved_at=datetime.now(UTC),
        sequence=sequence,
    )
    if not book.bids or not book.asks:
        raise ProviderError(f"{source}: the order book was empty.")
    if book.best_bid >= book.best_ask:
        raise ProviderError(f"{source}: the order book was crossed.")
    return book


def _quote(
    instrument: Instrument, bid: float, ask: float, last: float | None, at: datetime, source: str
) -> MarketQuote:
    if not (bid > 0 and ask > 0 and ask >= bid):
        raise ProviderError(f"{source}: the quote was not usable.")
    return MarketQuote(
        instrument=instrument.symbol,
        market=instrument.market,
        bid=bid,
        ask=ask,
        spread=ask - bid,
        timestamp=at,
        provider=source,
        data_class=DataClass.LIVE,
        last=last,
        currency=instrument.quote_currency,
        retrieved_at=datetime.now(UTC),
        is_verified_external=True,
    )


class BinanceProvider(MarketDataProvider):
    id = "binance"
    title = "Binance public market data"
    HOST = "data-api.binance.vision"
    STREAM_HOST = "data-stream.binance.vision"
    capabilities = Capabilities(
        features=frozenset({Feature.CANDLES, Feature.QUOTE, Feature.ORDER_BOOK, Feature.TRADES, Feature.STREAM}),
        timeframes=(
            Timeframe.S1,
            Timeframe.M1,
            Timeframe.M3,
            Timeframe.M5,
            Timeframe.M15,
            Timeframe.M30,
            Timeframe.H1,
            Timeframe.H2,
            Timeframe.H4,
            Timeframe.H8,
            Timeframe.H12,
            Timeframe.D1,
            Timeframe.W1,
            Timeframe.MN1,
        ),
        max_bars_per_call=1000,
        data_class=DataClass.LIVE,
        pages_back=True,
        has_bid_ask=True,
        licence="Public endpoints, no key. Binance's terms apply.",
        documentation="https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints",
    )
    _INTERVALS: Mapping[Timeframe, str] = {
        Timeframe.S1: "1s",
        Timeframe.M1: "1m",
        Timeframe.M3: "3m",
        Timeframe.M5: "5m",
        Timeframe.M15: "15m",
        Timeframe.M30: "30m",
        Timeframe.H1: "1h",
        Timeframe.H2: "2h",
        Timeframe.H4: "4h",
        Timeframe.H8: "8h",
        Timeframe.H12: "12h",
        Timeframe.D1: "1d",
        Timeframe.W1: "1w",
        Timeframe.MN1: "1M",
    }

    def __init__(self, timeout_seconds: float = 8.0, client: httpx.Client | None = None) -> None:
        self.http = JsonHttpClient(
            "Binance", self.HOST, timeout_seconds=timeout_seconds, gate=RateGate(((600, 60.0),)), client=client
        )

    def latency_ms(self) -> float | None:
        return self.http.last_latency_ms

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str, params: Mapping[str, Any]) -> Any:
        body = self.http.get(f"https://{self.HOST}/api/v3/{path}", params, accept_error_body=True)
        if isinstance(body, dict) and "code" in body and "msg" in body:
            raise ProviderError(f"Binance refused the request: {str(body['msg'])[:120]}", provider_fault=False)
        return body

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        params: dict[str, Any] = {
            "symbol": instrument.provider_symbols[self.id],
            "interval": self._INTERVALS[timeframe],
            "limit": min(count + 1, self.capabilities.max_bars_per_call),
        }
        if end is not None:
            params["endTime"] = int(end.timestamp() * 1000)
        rows = self._get("klines", params)
        if not isinstance(rows, list):
            raise ProviderError("Binance: unexpected bar format.")
        bars = RawBars()
        for row in rows:
            bars.add(from_epoch(row[0] / 1000.0), row[1], row[2], row[3], row[4], row[5], row[9])
        return bars

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        body = self._get("ticker/24hr", {"symbol": instrument.provider_symbols[self.id]})
        return _quote(
            instrument,
            to_float(body.get("bidPrice")),
            to_float(body.get("askPrice")),
            to_float(body.get("lastPrice")),
            from_epoch(float(body["closeTime"]) / 1000.0),
            self.id,
        )

    def fetch_order_book(self, instrument: Instrument, depth: int) -> OrderBookSnapshot:
        allowed = next((n for n in (5, 10, 20, 50, 100, 500, 1000) if n >= depth), 1000)
        body = self._get("depth", {"symbol": instrument.provider_symbols[self.id], "limit": allowed})
        return build_order_book(
            instrument.symbol, body.get("bids"), body.get("asks"), self.id, depth, body.get("lastUpdateId")
        )

    def fetch_trades(self, instrument: Instrument, limit: int) -> list[TradePrint]:
        rows = self._get("aggTrades", {"symbol": instrument.provider_symbols[self.id], "limit": min(limit, 1000)})
        return [
            TradePrint(
                trade_id=str(row["a"]),
                price=float(row["p"]),
                quantity=float(row["q"]),
                timestamp=from_epoch(row["T"] / 1000.0),
                # "m" is true when the buyer was the resting order, so the seller started the trade.
                buyer_initiated=not row["m"],
            )
            for row in rows
        ]


class KrakenProvider(MarketDataProvider):
    id = "kraken"
    title = "Kraken public market data"
    HOST = "api.kraken.com"
    capabilities = Capabilities(
        features=frozenset({Feature.CANDLES, Feature.QUOTE, Feature.ORDER_BOOK, Feature.TRADES}),
        timeframes=(
            Timeframe.M1,
            Timeframe.M5,
            Timeframe.M15,
            Timeframe.M30,
            Timeframe.H1,
            Timeframe.H4,
            Timeframe.D1,
            # Kraken's own weekly bars run from Thursday to Wednesday, so weeks are built from its daily bars.
        ),
        max_bars_per_call=720,
        data_class=DataClass.LIVE,
        has_bid_ask=True,
        licence="Public endpoints, no key. Kraken's terms apply.",
        documentation="https://docs.kraken.com/api/docs/rest-api/get-ohlc-data",
    )
    _MINUTES: Mapping[Timeframe, int] = {
        Timeframe.M1: 1,
        Timeframe.M5: 5,
        Timeframe.M15: 15,
        Timeframe.M30: 30,
        Timeframe.H1: 60,
        Timeframe.H4: 240,
        Timeframe.D1: 1440,
    }

    def __init__(self, timeout_seconds: float = 8.0, client: httpx.Client | None = None) -> None:
        self.http = JsonHttpClient(
            "Kraken", self.HOST, timeout_seconds=timeout_seconds, gate=RateGate(((1, 1.0),)), client=client
        )

    def latency_ms(self) -> float | None:
        return self.http.last_latency_ms

    def close(self) -> None:
        self.http.close()

    def _get(self, method: str, params: Mapping[str, Any]) -> Any:
        body = self.http.get(f"https://{self.HOST}/0/public/{method}", params, accept_error_body=True)
        errors = body.get("error") if isinstance(body, dict) else ["unexpected format"]
        if errors:
            text = "; ".join(str(e) for e in errors)[:120]
            raise ProviderError(f"Kraken refused the request: {text}", provider_fault="Rate limit" in text)
        return body["result"]

    @staticmethod
    def _first_series(result: Mapping[str, Any]) -> Any:
        # Kraken answers under its own pair name ("XXBTZUSD" for "XBTUSD") next to a "last" cursor.
        for key, value in result.items():
            if key != "last":
                return value
        raise ProviderError("Kraken: the response held no data.")

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        if end is not None:
            raise ProviderError("Kraken supplies the latest 720 bars only.", provider_fault=False)
        result = self._get("OHLC", {"pair": instrument.provider_symbols[self.id], "interval": self._MINUTES[timeframe]})
        bars = RawBars()
        for row in self._first_series(result):
            bars.add(from_epoch(row[0]), row[1], row[2], row[3], row[4], row[6])
        return bars

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        body = self._first_series(self._get("Ticker", {"pair": instrument.provider_symbols[self.id]}))
        # The ticker carries no timestamp. It is served live, so the fetch time is the best available stamp.
        return _quote(
            instrument,
            to_float(body["b"][0]),
            to_float(body["a"][0]),
            to_float(body["c"][0]),
            datetime.now(UTC),
            self.id,
        )

    def fetch_order_book(self, instrument: Instrument, depth: int) -> OrderBookSnapshot:
        body = self._first_series(
            self._get("Depth", {"pair": instrument.provider_symbols[self.id], "count": min(depth, 500)})
        )
        return build_order_book(instrument.symbol, body.get("bids"), body.get("asks"), self.id, depth)

    def fetch_trades(self, instrument: Instrument, limit: int) -> list[TradePrint]:
        rows = self._first_series(
            self._get("Trades", {"pair": instrument.provider_symbols[self.id], "count": min(limit, 1000)})
        )
        return [
            TradePrint(
                trade_id=str(row[6]) if len(row) > 6 else f"{row[2]}-{i}",
                price=float(row[0]),
                quantity=float(row[1]),
                timestamp=from_epoch(float(row[2])),
                buyer_initiated=row[3] == "b",
            )
            for i, row in enumerate(rows)
        ]


class CoinbaseProvider(MarketDataProvider):
    id = "coinbase"
    title = "Coinbase Exchange public market data"
    HOST = "api.exchange.coinbase.com"
    capabilities = Capabilities(
        features=frozenset({Feature.CANDLES, Feature.QUOTE, Feature.ORDER_BOOK, Feature.TRADES}),
        timeframes=(Timeframe.M1, Timeframe.M5, Timeframe.M15, Timeframe.H1, Timeframe.D1),
        max_bars_per_call=300,
        data_class=DataClass.LIVE,
        pages_back=True,
        has_bid_ask=True,
        licence="Public endpoints, no key. Coinbase's market data terms apply.",
        documentation="https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles",
    )

    def __init__(self, timeout_seconds: float = 8.0, client: httpx.Client | None = None) -> None:
        self.http = JsonHttpClient(
            "Coinbase", self.HOST, timeout_seconds=timeout_seconds, gate=RateGate(((8, 1.0),)), client=client
        )

    def latency_ms(self) -> float | None:
        return self.http.last_latency_ms

    def close(self) -> None:
        self.http.close()

    def _get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        body = self.http.get(f"https://{self.HOST}/products/{path}", params, accept_error_body=True)
        if isinstance(body, dict) and set(body) == {"message"}:
            raise ProviderError(f"Coinbase refused the request: {str(body['message'])[:120]}", provider_fault=False)
        return body

    def fetch_candles(
        self, instrument: Instrument, timeframe: Timeframe, count: int, end: datetime | None = None
    ) -> RawBars:
        stop = end or datetime.now(UTC)
        want = min(count + 1, self.capabilities.max_bars_per_call)
        rows = self._get(
            f"{instrument.provider_symbols[self.id]}/candles",
            {
                "granularity": timeframe.seconds,
                "start": (stop - timedelta(seconds=timeframe.seconds * want)).isoformat(),
                "end": stop.isoformat(),
            },
        )
        if not isinstance(rows, list):
            raise ProviderError("Coinbase: unexpected bar format.")
        bars = RawBars()
        for stamp, low, high, open_, close, volume in rows:
            bars.add(from_epoch(stamp), open_, high, low, close, volume)
        return bars

    def fetch_quote(self, instrument: Instrument) -> MarketQuote:
        body = self._get(f"{instrument.provider_symbols[self.id]}/ticker")
        return _quote(
            instrument,
            to_float(body.get("bid")),
            to_float(body.get("ask")),
            to_float(body.get("price")),
            datetime.fromisoformat(str(body["time"]).replace("Z", "+00:00")),
            self.id,
        )

    def fetch_order_book(self, instrument: Instrument, depth: int) -> OrderBookSnapshot:
        body = self._get(f"{instrument.provider_symbols[self.id]}/book", {"level": 2})
        return build_order_book(
            instrument.symbol, body.get("bids"), body.get("asks"), self.id, depth, body.get("sequence")
        )

    def fetch_trades(self, instrument: Instrument, limit: int) -> list[TradePrint]:
        rows = self._get(f"{instrument.provider_symbols[self.id]}/trades", {"limit": min(limit, 1000)})
        prints = [
            TradePrint(
                trade_id=str(row["trade_id"]),
                price=float(row["price"]),
                quantity=float(row["size"]),
                timestamp=datetime.fromisoformat(str(row["time"]).replace("Z", "+00:00")),
                # Coinbase reports the resting side, so a resting "sell" means the buyer started the trade.
                buyer_initiated=row["side"] == "sell",
            )
            for row in rows
        ]
        return sorted(prints, key=lambda t: t.timestamp)
