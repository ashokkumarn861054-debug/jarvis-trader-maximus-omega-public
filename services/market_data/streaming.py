"""Live price fan-out.

One upstream task per symbol serves any number of listeners. Crypto pairs use Binance's public WebSocket when
that source is enabled; everything else is polled through :class:`MarketDataService`, so the same validation,
quotas, and labels apply. A slow listener loses its oldest updates instead of slowing the others down.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import WebSocketException

from core.contracts.schemas import MarketQuote
from core.contracts.vocabulary import DataClass
from core.exceptions import ApexError, RateLimitExceededError
from core.observability import METRICS, get_logger
from services.market_data.providers.base import from_epoch, to_float
from services.market_data.providers.crypto import BinanceProvider
from services.market_data.service import MarketDataService
from services.markets.instruments import Instrument

log = get_logger(__name__)


def quote_event(quote: MarketQuote) -> dict[str, Any]:
    return {
        "type": "quote",
        "instrument": quote.instrument,
        "bid": quote.bid,
        "ask": quote.ask,
        "last": quote.last,
        "currency": quote.currency,
        "timestamp": quote.timestamp.isoformat(),
        "source": quote.provider,
        "data_class": quote.data_class.value,
        "state": quote.state.value,
        "spread_is_estimated": quote.spread_is_estimated,
        "session_open": quote.session_open,
        "price_kind": quote.price_kind.value,
        "doubtful": quote.doubt is not None,
        "is_stale": quote.is_stale,
        "stale_reason": quote.stale_reason,
    }


def parse_binance_ticker(message: str | bytes, instrument: Instrument) -> MarketQuote | None:
    """One ``24hrTicker`` event as a quote, or ``None`` for anything else."""
    try:
        body = json.loads(message)
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("e") != "24hrTicker":
        return None
    bid, ask, last = to_float(body.get("b")), to_float(body.get("a")), to_float(body.get("c"))
    if not (0 < bid <= ask) or not last > 0:
        return None
    return MarketQuote(
        instrument=instrument.symbol,
        market=instrument.market,
        bid=bid,
        ask=ask,
        spread=ask - bid,
        timestamp=from_epoch(to_float(body.get("E")) / 1000.0),
        provider="binance",
        data_class=DataClass.LIVE,
        last=last,
        currency=instrument.quote_currency,
        retrieved_at=datetime.now(UTC),
        is_verified_external=True,
        session_open=True,
    )


@dataclass
class _Channel:
    instrument: Instrument
    listeners: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)
    task: asyncio.Task[None] | None = None
    latest: dict[str, Any] | None = None
    last_key: tuple[Any, ...] | None = None
    #: The time and the source of the newest price that was passed on.
    newest: tuple[datetime, str] | None = None


class PriceStream:
    QUEUE_SIZE = 32
    #: The ticker sends about once a second. A longer silence means that prices were missed.
    GAP = timedelta(seconds=15)

    def __init__(
        self,
        market_data: MarketDataService,
        *,
        poll_seconds: float = 5.0,
        heartbeat_seconds: float = 15.0,
        max_symbols: int = 100,
        max_per_person: int = 24,
        use_websocket: bool = True,
        connect: Callable[..., Any] = websocket_connect,
        stream_url: str = f"wss://{BinanceProvider.STREAM_HOST}/ws",
    ) -> None:
        self._market_data = market_data
        self._poll_seconds = poll_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._max_symbols = max_symbols
        self._max_per_person = max_per_person
        self._open: Counter[str] = Counter()
        self._use_websocket = use_websocket
        self._connect = connect
        self._stream_url = stream_url
        self._channels: dict[str, _Channel] = {}

    @property
    def active_symbols(self) -> list[str]:
        return sorted(self._channels)

    async def subscribe(self, symbol: str, person: str = "") -> AsyncIterator[dict[str, Any]]:
        """Yield events for a symbol until the caller stops listening. One person cannot take every place."""
        if self._open[person] >= self._max_per_person:
            raise RateLimitExceededError(
                f"You have {self._max_per_person} live prices open. Close a page or a chart first."
            )
        self._open[person] += 1
        try:
            async with aclosing(self._listen(symbol)) as events:
                async for event in events:
                    yield event
        finally:
            self._open[person] -= 1
            if self._open[person] <= 0:
                del self._open[person]

    async def _listen(self, symbol: str) -> AsyncGenerator[dict[str, Any]]:
        instrument = await asyncio.to_thread(self._market_data.resolve, symbol)
        channel = self._channels.get(instrument.symbol)
        if channel is None:
            if len(self._channels) >= self._max_symbols:
                raise RateLimitExceededError("Too many symbols are being streamed. Try again shortly.")
            channel = _Channel(instrument)
            self._channels[instrument.symbol] = channel
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(self.QUEUE_SIZE)
        channel.listeners.add(queue)
        METRICS.gauge("stream_listeners", float(sum(len(c.listeners) for c in self._channels.values())))
        if channel.latest is not None:
            queue.put_nowait(channel.latest)
        if channel.task is None or channel.task.done():
            channel.task = asyncio.create_task(self._run(channel), name=f"prices:{instrument.symbol}")
        try:
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=self._heartbeat_seconds)
                except TimeoutError:
                    yield {
                        "type": "heartbeat",
                        "instrument": instrument.symbol,
                        "timestamp": datetime.now(UTC).isoformat(),
                    }
        finally:
            channel.listeners.discard(queue)
            if not channel.listeners:
                self._channels.pop(instrument.symbol, None)
                if channel.task is not None:
                    channel.task.cancel()
            METRICS.gauge("stream_listeners", float(sum(len(c.listeners) for c in self._channels.values())))

    async def close(self) -> None:
        tasks = [c.task for c in self._channels.values() if c.task is not None]
        self._channels.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task

    # Upstream --------------------------------------------------------------------------------------------

    def _pass_on(self, channel: _Channel, quote: MarketQuote) -> None:
        """Publish a price unless a newer one is out already, and say so when prices were missed in between."""
        if channel.newest is not None and channel.newest[1] == quote.provider:
            waited = quote.timestamp - channel.newest[0]
            if waited < timedelta(0):
                METRICS.increment("stream_updates_out_of_order_total", provider=quote.provider)
                return
            if quote.provider == "binance" and waited > self.GAP:
                METRICS.increment("stream_gaps_total", provider=quote.provider)
                gap = {"seconds": round(waited.total_seconds()), "since": channel.newest[0].isoformat()}
                self._publish(channel, {"type": "gap", "instrument": quote.instrument, **gap})
        channel.newest = (quote.timestamp, quote.provider)
        self._publish(channel, quote_event(quote))

    def _publish(self, channel: _Channel, event: dict[str, Any]) -> None:
        key = tuple(event.get(k) for k in ("type", "bid", "ask", "timestamp", "state", "since", "is_stale"))
        if key == channel.last_key:
            return
        channel.last_key = key
        if event["type"] == "quote":
            channel.latest = event
        for queue in channel.listeners:
            if queue.full():
                queue.get_nowait()
                METRICS.increment("stream_updates_dropped_total")
            queue.put_nowait(event)

    def _binance_enabled(self, instrument: Instrument) -> bool:
        if not self._use_websocket or "binance" not in instrument.provider_symbols:
            return False
        return any(s["id"] == "binance" and s["status"] != "paused" for s in self._market_data.provider_status())

    async def _run(self, channel: _Channel) -> None:
        failures = 0
        while True:
            if failures < 3 and self._binance_enabled(channel.instrument):
                try:
                    await self._run_binance(channel)
                    failures = 0
                except (OSError, WebSocketException, TimeoutError) as exc:
                    failures += 1
                    METRICS.increment("stream_reconnects_total")
                    log.info(
                        "price_stream_reconnect", extra={"symbol": channel.instrument.symbol, "failures": failures}
                    )
                    self._publish(channel, self._status(channel, "reconnecting", type(exc).__name__))
                    await asyncio.sleep(min(30.0, 0.5 * 2**failures))
                continue
            await self._poll_once(channel)
            await asyncio.sleep(self._poll_seconds)

    async def _run_binance(self, channel: _Channel) -> None:
        pair = channel.instrument.provider_symbols["binance"].lower()
        async with self._connect(
            f"{self._stream_url}/{pair}@ticker", open_timeout=8, close_timeout=2, max_size=256 * 1024
        ) as socket:
            self._publish(channel, self._status(channel, "live", "Binance WebSocket"))
            while True:
                # The ticker stream sends about once a second, so a silent minute means a dead connection.
                message = await asyncio.wait_for(socket.recv(), timeout=60)
                quote = parse_binance_ticker(message, channel.instrument)
                if quote is not None:
                    self._pass_on(channel, await asyncio.to_thread(self._screened, quote, channel.instrument))

    def _screened(self, quote: MarketQuote, instrument: Instrument) -> MarketQuote:
        return self._market_data.annotate_quote(self._market_data.screen_quote(quote, instrument), instrument)

    async def _poll_once(self, channel: _Channel) -> None:
        try:
            quote = await asyncio.to_thread(self._market_data.get_quote, channel.instrument.symbol)
        except ApexError as exc:
            self._publish(channel, self._status(channel, "no_data", exc.message))
            return
        self._pass_on(channel, quote)

    @staticmethod
    def _status(channel: _Channel, state: str, detail: str) -> dict[str, Any]:
        return {"type": "status", "instrument": channel.instrument.symbol, "state": state, "detail": detail[:400]}
