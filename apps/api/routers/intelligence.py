"""News, chart screenshots, and the analysis routes of earlier releases. None of these can place an order."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from apps.api.deps import Requires, get_container
from apps.api.routers.assistant import RunBody, _audit, _data, _request
from core.contracts.vocabulary import Timeframe
from core.exceptions import ImageValidationError
from infrastructure.database.models import AnalysisRecord
from services.accounts.permissions import ADMIN, ANALYZE, READ, Principal
from services.agents.framework import AgentRequest
from services.agents.planner import agents_for
from services.markets.instruments import get_instrument
from services.news.calendar import UNDATED, coverage, official_events
from services.news.service import NewsInput
from services.news.sources import NOT_READ

router = APIRouter(prefix="/api/v1", tags=["Intelligence"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Analyst = Annotated[Principal, Depends(Requires(ANALYZE))]
Administrator = Annotated[Principal, Depends(Requires(ADMIN))]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewsBody(_Body):
    items: list[NewsInput] = Field(min_length=1, max_length=50)


class SourceBody(_Body):
    is_on: bool


class MarketBody(_Body):
    instrument: str = Field(max_length=40)
    timeframe: str = "D1"
    # Earlier releases chose a made-up "regime" for made-up prices. It is accepted and ignored.
    regime: str | None = Field(default=None, max_length=40)


# News --------------------------------------------------------------------------------------------------------


@router.post("/news/ingest")
def add_news(body: NewsBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Add news items you collected yourself."""
    result = get_container(request).news.add(caller.user_id, body.items)
    _audit(request, "NEWS_ADDED", caller.user_id, {"added": result["added"]})
    return result


@router.get("/news")
def list_news(request: Request, caller: Reader) -> list[dict[str, Any]]:
    """News of the last week from every source in use and from you, with the events of the next two weeks."""
    return [{**row, "time": row["time"].isoformat()} for row in get_container(request).news.current(caller.user_id)]


@router.get("/news/sources")
def news_sources(request: Request, caller: Reader) -> dict[str, Any]:
    """The sources with their terms, when each was last read, and what is not covered."""
    c = get_container(request)
    return {
        "official": c.news_desk.states(),
        "own": c.company_news.connections(caller.user_id),
        "not_read": [{"title": title, "reason": reason} for title, reason in NOT_READ],
        "calendar": coverage(c.clock()),
        "undated": [{"title": title, "reason": reason} for title, reason in UNDATED],
    }


@router.post("/news/sources/{key}")
def switch_news_source(key: str, body: SourceBody, request: Request, caller: Administrator) -> dict[str, Any]:
    """Switch an official source on or off for everyone."""
    return get_container(request).news_desk.switch(key, body.is_on, caller.user_id)


@router.post("/news/sources/{key}/read")
def read_news_source(key: str, request: Request, caller: Administrator) -> dict[str, Any]:
    """Read an official source now instead of at its next turn."""
    return get_container(request).news_desk.refresh(key)


@router.get("/news/calendar")
def news_calendar(
    request: Request, caller: Reader, days: Annotated[int, Query(ge=1, le=400)] = 60
) -> list[dict[str, Any]]:
    """Official dates that move prices, the earliest first."""
    now = get_container(request).clock()
    rows = official_events(now - timedelta(days=1), now + timedelta(days=days))
    return [{**row, "time": row["time"].isoformat()} for row in rows]


@router.get("/news/{instrument}")
def news_for(instrument: str, request: Request, caller: Reader) -> dict[str, Any]:
    """News that mentions one instrument."""
    return get_container(request).news.for_instrument(caller.user_id, get_instrument(instrument))


@router.delete("/news/{event_id}")
def remove_news(event_id: str, request: Request, caller: Analyst) -> dict[str, str]:
    """Delete one of your news items."""
    get_container(request).news.remove(caller.user_id, event_id)
    return {"status": "deleted"}


# Screenshots -------------------------------------------------------------------------------------------------


def _read(file: UploadFile, limit: int) -> bytes:
    raw = file.file.read(limit + 1)
    if len(raw) > limit:
        raise ImageValidationError(f"The file is larger than {limit // 1_000_000} MB.")
    return raw


# These are ordinary functions, so reading a picture runs in a worker thread and not in the event loop.


@router.post("/screenshots/analyze")
def analyze_screenshot(
    request: Request,
    caller: Analyst,
    file: Annotated[UploadFile, File()],
    instrument_override: Annotated[str | None, Query(max_length=40)] = None,
    timeframe_override: Annotated[str | None, Query(max_length=8)] = None,
) -> dict[str, Any]:
    """Read a picture of a chart and look for its candles in real prices. The picture is stored encrypted."""
    container = get_container(request)
    raw = _read(file, container.settings.max_upload_bytes)
    frame = Timeframe.parse(timeframe_override).value if timeframe_override else None
    with container.heavy_work():
        report = container.screenshots.analyze(
            caller.user_id, raw, instrument=instrument_override or None, timeframe=frame
        )
    _audit(
        request, "SCREENSHOT_ANALYZED", caller.user_id,
        {"screenshot_id": report["screenshot_id"],
         "prompt_injection_detected": report["text"]["prompt_injection_detected"]},
    )  # fmt: skip
    return report


@router.post("/screenshots/annotate")
def annotate_screenshot(request: Request, caller: Analyst, file: Annotated[UploadFile, File()]) -> Response:
    """Return the picture with what was read drawn over it. Nothing is stored."""
    container = get_container(request)
    raw = _read(file, container.settings.max_upload_bytes)
    with container.heavy_work():
        png = container.screenshots.annotate(raw)
    return Response(content=png, media_type="image/png")


@router.get("/screenshots")
def list_screenshots(request: Request, caller: Reader) -> list[dict[str, Any]]:
    """Your stored screenshots."""
    return get_container(request).screenshots.list(caller.user_id)


@router.get("/screenshots/{screenshot_id}/image")
def screenshot_image(screenshot_id: str, request: Request, caller: Reader) -> Response:
    """One of your stored screenshots."""
    raw, mime = get_container(request).screenshots.image(caller.user_id, screenshot_id)
    return Response(content=raw, media_type=mime, headers={"Cache-Control": "no-store"})


@router.delete("/screenshots/{screenshot_id}")
def remove_screenshot(screenshot_id: str, request: Request, caller: Analyst) -> dict[str, str]:
    """Delete one of your screenshots and its stored image."""
    get_container(request).screenshots.remove(caller.user_id, screenshot_id)
    _audit(request, "SCREENSHOT_DELETED", caller.user_id, {"screenshot_id": screenshot_id})
    return {"status": "deleted"}


# Routes of earlier releases ----------------------------------------------------------------------------------


def _ask(request: Request, caller: Principal, body: MarketBody) -> dict[str, Any]:
    container = get_container(request)
    symbol = get_instrument(body.instrument).symbol
    with container.heavy_work():
        answer = container.supervisor.ask(
            _data(request, caller, False), f"Analyze {symbol}", instrument=symbol,
            timeframe=Timeframe.parse(body.timeframe),
        )  # fmt: skip
    _audit(request, "ASSISTANT_ASKED", caller.user_id, {"session_id": answer["session_id"], "task": answer["task"]})
    return answer


def _run(request: Request, caller: Principal, body: MarketBody, agents: list[str]) -> list[dict[str, Any]]:
    container = get_container(request)
    work: AgentRequest = _request(caller, RunBody(instrument=body.instrument, timeframe=body.timeframe))
    with container.heavy_work():
        results = container.agent_runner.run_many(agents, work, _data(request, caller, False))
    _audit(request, "AGENTS_RUN", caller.user_id, {"agents": [r.agent_id for r in results]})
    return [r.as_dict() for r in results]


@router.post("/analysis/market")
def market_analysis(body: MarketBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Ask for an analysis of one instrument."""
    return _ask(request, caller, body)


# The layers of the market analysis, each a group of agents.
_LAYERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Trend and structure", ("trend", "market_structure", "support_resistance", "multi_timeframe")),
    ("Momentum and volume", ("momentum", "volume", "indicator_confluence", "technical_signal_validation")),
    ("Volatility and regime", ("volatility", "regime_detection", "anomaly_detection")),
    ("Statistics", ("statistical_analysis", "intermarket_relationships")),
    ("News and events", ("news_and_events",)),
)


@router.post("/intelligence/layered")
def layered(body: MarketBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """The market-analysis agents grouped by layer, with the conclusion."""
    symbol = get_instrument(body.instrument).symbol
    wanted = agents_for("market_analysis", symbol)
    results = {r["agent_id"]: r for r in _run(request, caller, body, wanted)}
    layers = [{"name": name, "results": [results[a] for a in ids if a in results]} for name, ids in _LAYERS]
    return {"instrument": symbol, "timeframe": Timeframe.parse(body.timeframe).value, "layers": layers}


@router.post("/quant/ml-regime")
def ml_regime(body: MarketBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Run the two market-regime agents."""
    return {"results": _run(request, caller, body, ["regime_detection", "random_forest_model"])}


@router.post("/quant/advanced")
def advanced(body: MarketBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Run the statistics and simulation agents."""
    agents = ["multi_timeframe", "statistical_analysis", "regression", "time_series", "mean_reversion_research",
              "monte_carlo", "regime_detection"]  # fmt: skip
    return {"results": _run(request, caller, body, agents)}


@router.get("/analyses")
def analyses(request: Request, caller: Reader, limit: Annotated[int, Query(ge=1, le=100)] = 25) -> list[dict[str, Any]]:
    """Your recent analyses."""
    query = (
        select(AnalysisRecord)
        .where(AnalysisRecord.user_id == caller.user_id)
        .order_by(AnalysisRecord.created_at.desc())
        .limit(limit)
    )
    with get_container(request).db.read_session() as db:
        return [r.report_json for r in db.execute(query).scalars()]
