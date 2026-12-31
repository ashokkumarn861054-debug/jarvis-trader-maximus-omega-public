"""Instruments, prices, depth, history, technical analysis, price files, and live streaming."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from pydantic import Field

from apps.api.body import Body
from apps.api.deps import Requires, get_container, identify_socket
from core.contracts.vocabulary import Timeframe
from core.exceptions import ApexError, SecurityError
from core.observability import carry
from services.accounts.permissions import ADMIN, ANALYZE, READ, Principal
from services.intelligence.technical import chart_lines, technical_snapshot
from services.market_data.pulse import market_pulse, no_price
from services.markets.categories import category_overview
from services.markets.compliance import assess, effective_support
from services.markets.instruments import MarketCategory, search_instruments
from services.markets.sessions import world_sessions

router = APIRouter(prefix="/api/v1", tags=["Markets"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Analyst = Annotated[Principal, Depends(Requires(ANALYZE))]
Admin = Annotated[Principal, Depends(Requires(ADMIN))]
Bars = Annotated[int, Query(ge=1, le=5_000)]


class BackfillRequest(Body):
    instrument: str = Field(max_length=40)
    timeframe: str = "D1"
    bars: int = Field(default=1_000, ge=1, le=50_000)


@router.get("/markets/categories")
def categories(caller: Reader) -> list[dict[str, Any]]:
    """The 13 market categories: what each needs, and what this application supports today."""
    return category_overview()


@router.get("/markets/instruments")
def instruments(
    request: Request,
    caller: Reader,
    search: Annotated[str, Query(max_length=60)] = "",
    category: MarketCategory | None = None,
    limit: Annotated[int, Query(ge=1, le=1_000)] = 500,
) -> list[dict[str, Any]]:
    """Search the instrument list, with what the platform can do for each in your region."""
    container = get_container(request)
    container.listings.fresh()
    region = container.settings.jurisdiction
    return [
        {**item.as_dict(), "platform_support": effective_support(item, region).value}
        for item in search_instruments(search, category=category, limit=limit)
    ]


@router.get("/markets/instruments/{symbol}")
def instrument_details(symbol: str, request: Request, caller: Reader) -> dict[str, Any]:
    """How an instrument trades, whether its market is open, the rules for your country, and stored history."""
    container = get_container(request)
    item = container.market_data.resolve(symbol)
    return {
        **item.as_dict(),
        "calendar": item.calendar.describe(container.clock()),
        "eligibility": assess(item, container.settings.jurisdiction),
        "stored_history": container.market_data.stored_coverage(item.symbol),
        "features": container.market_data.features_for(item.symbol),
    }


@router.get("/markets/instruments/{symbol}/contracts")
def contracts(symbol: str, request: Request, caller: Reader) -> list[dict[str, Any]]:
    """The futures of an instrument that have not ended, the next to end first."""
    container = get_container(request)
    return [i.as_dict() for i in container.listings.contracts(container.market_data.resolve(symbol))]


@router.get("/markets/listings")
def listings(request: Request, caller: Reader) -> dict[str, Any]:
    """How many shares, funds, indexes, and futures are known, and from which day the exchanges' lists are."""
    return get_container(request).listings.status()


@router.post("/markets/listings/refresh")
def refresh_listings(request: Request, caller: Analyst) -> dict[str, Any]:
    """Read today's lists of NSE, BSE, and MCX now. They are also read by themselves every morning."""
    return get_container(request).listings.refresh(caller.user_id)


@router.get("/markets/quote/{symbol}")
def quote(symbol: str, request: Request, caller: Reader) -> dict[str, Any]:
    """The best available price with its source and age, or an error that says why there is none."""
    return get_container(request).market_data.get_quote(symbol).model_dump(mode="json")


@router.get("/markets/quotes")
def quotes(request: Request, caller: Reader, symbols: Annotated[str, Query(max_length=2_000)]) -> list[dict[str, Any]]:
    """Several prices at once. An instrument without a price has an ``error`` instead."""
    wanted = list(dict.fromkeys(s.strip() for s in symbols.split(",") if s.strip()))[:50]
    market = get_container(request).market_data

    def one(symbol: str) -> dict[str, Any]:
        try:
            return market.get_quote(symbol).model_dump(mode="json")
        except ApexError as exc:
            return no_price(symbol, exc)

    if not wanted:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(wanted))) as pool:
        return list(pool.map(carry(one), wanted))


@router.get("/markets/pulse")
def pulse(request: Request, caller: Reader, symbols: Annotated[str, Query(max_length=2_000)]) -> list[dict[str, Any]]:
    """The day's change, a small price path, and the place in the year for up to 60 instruments."""
    return market_pulse(get_container(request).market_data, symbols.split(",")[:60])


@router.get("/markets/sessions")
def sessions(request: Request, caller: Reader) -> dict[str, Any]:
    """Which exchanges are open now, when they close or open next, and today's holidays."""
    return world_sessions(get_container(request).clock())


@router.get("/markets/ohlcv/{symbol}")
def candles(
    symbol: str, request: Request, caller: Reader, timeframe: str = "D1", count: Bars = 300, end: datetime | None = None
) -> dict[str, Any]:
    """Completed bars, oldest first, with where they came from. The unfinished bar is separate."""
    market_data = get_container(request).market_data
    series = market_data.get_candles(symbol, timeframe, count, end=end)
    if end is None:
        series = market_data.with_unfinished_bar(series)
    return {
        "candles": [
            {
                "timestamp": c.timestamp.isoformat(),
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
            }
            for c in series.candles
        ],
        "forming": series.forming.model_dump(mode="json") if series.forming is not None else None,
        "data": series.provenance(),
    }


@router.get("/markets/orderbook/{symbol}")
def order_book(
    symbol: str, request: Request, caller: Reader, depth: Annotated[int, Query(ge=1, le=100)] = 20
) -> dict[str, Any]:
    """Real exchange depth. Only some sources have it, and it is never estimated from prices."""
    book = get_container(request).market_data.get_order_book(symbol, depth)
    return {
        "symbol": book.symbol,
        "bids": [list(level) for level in book.bids[:depth]],
        "asks": [list(level) for level in book.asks[:depth]],
        "timestamp": book.retrieved_at.isoformat(),
        "source": book.source,
    }


@router.get("/markets/trades/{symbol}")
def trades(
    symbol: str, request: Request, caller: Reader, limit: Annotated[int, Query(ge=1, le=1_000)] = 100
) -> list[dict[str, Any]]:
    """Recent public trades reported by the exchange."""
    return [
        {
            "timestamp": t.timestamp.isoformat(),
            "price": t.price,
            "quantity": t.quantity,
            "buyer_initiated": t.buyer_initiated,
        }
        for t in get_container(request).market_data.get_trades(symbol, limit)
    ]


@router.get("/analysis/technical/{symbol}")
def technical(
    symbol: str,
    request: Request,
    caller: Reader,
    timeframe: str = "D1",
    count: Annotated[int, Query(ge=60, le=2_000)] = 300,
    lines: bool = True,
) -> dict[str, Any]:
    """Indicator lines for a chart and their latest readings, from completed bars."""
    container = get_container(request)
    series = container.market_data.get_candles(symbol, timeframe, count)
    item = container.market_data.resolve(symbol)
    result = technical_snapshot(series, item)
    if lines:
        result["lines"] = chart_lines(series, item)
        result["times"] = [c.timestamp.isoformat() for c in series.candles]
    return result


@router.get("/markets/timeframes")
def timeframes(caller: Reader) -> list[dict[str, Any]]:
    """Bar lengths."""
    return [{"id": t.value, "seconds": t.seconds, "intraday": t.is_intraday} for t in Timeframe]


# Stored history -----------------------------------------------------------------------------------------------


@router.get("/data/coverage")
def coverage(request: Request, caller: Reader, symbol: str | None = None) -> list[dict[str, Any]]:
    """Price history stored on this server."""
    return get_container(request).market_data.stored_coverage(symbol)


@router.post("/data/backfill")
def backfill(body: BackfillRequest, request: Request, caller: Analyst) -> dict[str, Any]:
    """Fetch history from a source whose terms allow storing it."""
    container = get_container(request)
    with container.heavy_work():
        return container.market_data.backfill(body.instrument, body.timeframe, body.bars)


@router.get("/data/datasets")
def datasets(request: Request, caller: Reader) -> list[dict[str, Any]]:
    """Price files you have imported."""
    return get_container(request).price_files.list_datasets(caller.user_id)


@router.post("/data/import")
async def import_prices(
    request: Request,
    caller: Analyst,
    file: Annotated[UploadFile, File()],
    symbol: Annotated[str | None, Form(max_length=40)] = None,
    timeframe: Annotated[str, Form(max_length=10)] = "D1",
    timezone: Annotated[str, Form(max_length=60)] = "UTC",
    date_format: Annotated[str | None, Form(max_length=40)] = None,
) -> dict[str, Any]:
    """Import a CSV of bars for one symbol, or an NSE or BSE daily file. Use only files you have the right to use."""
    container = get_container(request)
    content = await file.read()

    def work() -> dict[str, Any]:
        with container.heavy_work():
            return container.price_files.import_file(
                caller.user_id,
                file.filename or "file.csv",
                content,
                symbol=symbol,
                timeframe=timeframe,
                timezone=timezone,
                date_format=date_format,
            )

    return await run_in_threadpool(work)


@router.delete("/data/datasets/{dataset_id}")
def forget_dataset(dataset_id: str, request: Request, caller: Analyst) -> dict[str, Any]:
    """Remove one of your imported price files."""
    get_container(request).price_files.forget(caller.user_id, dataset_id)
    return {"status": "removed", "dataset_id": dataset_id}


@router.get("/data/set-aside")
def prices_set_aside(
    request: Request,
    caller: Reader,
    symbol: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    """Bars and prices that were not used because they are probably wrong, with their numbers and the reason."""
    return get_container(request).market_data.quarantine.all(instrument=symbol, limit=limit)


@router.post("/data/set-aside/{record_id}/release")
def release_price(record_id: str, request: Request, caller: Admin) -> dict[str, Any]:
    """Say that a price was real, so that it is used from now on."""
    return _decide(request, record_id, caller, release=True)


@router.post("/data/set-aside/{record_id}/hold")
def hold_price(record_id: str, request: Request, caller: Admin) -> dict[str, Any]:
    """Set a released price aside again."""
    return _decide(request, record_id, caller, release=False)


def _decide(request: Request, record_id: str, caller: Principal, *, release: bool) -> dict[str, Any]:
    market_data = get_container(request).market_data
    view = market_data.quarantine.decide(record_id, release=release, actor=caller.user_id)
    market_data.clear_cache()
    return view


# Live prices --------------------------------------------------------------------------------------------------


@router.websocket("/ws/stream/{symbol}")
async def stream_prices(websocket: WebSocket, symbol: str) -> None:
    """Live price updates for one instrument. Needs the same sign-in as every other route."""
    try:
        principal = await run_in_threadpool(identify_socket, websocket, READ)
    except SecurityError as exc:
        # The refusal must come after accepting, because browsers hide the reason of a failed handshake.
        await websocket.accept()
        await websocket.send_json({"type": "error", "error": exc.code, "detail": exc.message})
        await websocket.close(code=4401 if exc.code != "PERMISSION_DENIED" else 4403)
        return
    await websocket.accept()
    container = get_container(websocket)
    events = container.price_stream.subscribe(symbol, principal.user_id)
    try:
        async for event in events:
            await websocket.send_json(event)
            # A signed-out or demoted person stops receiving prices within one heartbeat.
            if event["type"] == "heartbeat":
                principal = await run_in_threadpool(identify_socket, websocket, READ)
    except SecurityError as exc:
        await websocket.send_json({"type": "error", "error": exc.code, "detail": exc.message})
        await websocket.close(code=4429 if exc.code == "RATE_LIMIT_EXCEEDED" else 4401)
    except ApexError as exc:
        await websocket.send_json({"type": "error", "error": exc.code, "detail": exc.message})
        await websocket.close(code=4400)
    except WebSocketDisconnect:
        pass
    finally:
        await events.aclose()  # type: ignore[attr-defined]
    del principal
