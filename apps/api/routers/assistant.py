"""Agents and the supervisor: what exists, running them, and past answers. Nothing here can place an order."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from apps.api.deps import Requires, get_container
from core.contracts.vocabulary import Timeframe
from core.exceptions import NotFoundError
from infrastructure.database.models import AgentRunRecord, AnalysisRecord
from services.accounts.permissions import ANALYZE, READ, Principal
from services.agents.framework import AGENTS, DIVISIONS, AgentRequest
from services.agents.history import recent
from services.agents.planner import agents_for
from services.agents.platform import Caller, PlatformData
from services.agents.runner import get_spec
from services.markets.instruments import get_instrument

router = APIRouter(prefix="/api/v1", tags=["Agents"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Analyst = Annotated[Principal, Depends(Requires(ANALYZE))]


class _Body(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")


class RunBody(_Body):
    instrument: str | None = Field(default=None, max_length=40)
    timeframe: str = "D1"
    bars: int = Field(default=600, ge=2, le=3_000)
    simulated: bool = False
    params: dict[str, dict[str, Any]] = Field(default_factory=dict, max_length=25)


class RunManyBody(RunBody):
    agents: list[str] = Field(min_length=1, max_length=25)


class AskBody(_Body):
    question: str = Field(min_length=3, max_length=2_000)
    instrument: str | None = Field(default=None, max_length=40)
    timeframe: str = "D1"
    simulated: bool = False


class WorkflowBody(_Body):
    instrument: str = Field(max_length=40)
    timeframe: str = "D1"
    requested_action: str | None = Field(default=None, max_length=200)


def _data(request: Request, caller: Principal, simulated: bool) -> PlatformData:
    who = Caller(caller.user_id, caller.role, frozenset(caller.scopes))
    return get_container(request).agent_platform.session(who, simulated=simulated)


def _request(caller: Principal, body: RunBody) -> AgentRequest:
    instrument = get_instrument(body.instrument).symbol if body.instrument else None
    return AgentRequest(
        caller.user_id, instrument, Timeframe.parse(body.timeframe), body.bars, body.simulated, body.params
    )


def _audit(request: Request, event: str, user_id: str, facts: dict[str, Any]) -> None:
    container = get_container(request)
    with container.db.session() as db:
        container.db.append_audit_event(db, event, user_id, facts)


@router.get("/agents")
def list_agents(request: Request, caller: Reader) -> dict[str, Any]:
    """Every specialist agent with what it does, what it may read, and what it cannot do."""
    return {
        "count": len(AGENTS),
        "divisions": [{"id": k, "title": v} for k, v in DIVISIONS.items()],
        "agents": [spec.as_dict() for spec in AGENTS.values()],
    }


@router.get("/agents/status")
def agents_status(request: Request, caller: Reader, days: Annotated[int, Query(ge=1, le=90)] = 7) -> dict[str, Any]:
    """How the agents did for you lately, which ones rest after repeated failures, and how busy the workers are."""
    container = get_container(request)
    return {
        "days": days,
        "agents": recent(container.db, caller.user_id, container.clock() - timedelta(days=days)),
        "resting": sorted(container.agent_runner.resting(caller.user_id)),
        "load": container.agent_runner.load(),
    }


@router.get("/agents/runs")
def list_runs(
    request: Request, caller: Reader, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[dict[str, Any]]:
    """Your recent agent runs."""
    query = (
        select(AgentRunRecord)
        .where(AgentRunRecord.user_id == caller.user_id)
        .order_by(AgentRunRecord.created_at.desc())
        .limit(limit)
    )
    with get_container(request).db.read_session() as db:
        return [
            {
                "run_id": r.id, "agent_id": r.agent_id, "instrument": r.instrument, "status": r.status,
                "duration_ms": r.duration_ms, "summary": r.result_json.get("summary"),
                "created_at": r.created_at.isoformat(),
            }
            for r in db.execute(query).scalars()
        ]  # fmt: skip


@router.get("/agents/runs/{run_id}")
def get_run(run_id: str, request: Request, caller: Reader) -> dict[str, Any]:
    """One agent run with its inputs and result."""
    with get_container(request).db.read_session() as db:
        row = db.get(AgentRunRecord, run_id)
        if row is None or row.user_id != caller.user_id:
            raise NotFoundError("There is no agent run with that id.")
        return {**row.result_json, "instrument": row.instrument, "created_at": row.created_at.isoformat()}


@router.get("/agents/{agent_id}")
def get_agent(agent_id: str, request: Request, caller: Reader) -> dict[str, Any]:
    """One agent: what it does, what it needs, and its limits."""
    return get_spec(agent_id).as_dict()


@router.post("/agents/run")
def run_agents(body: RunManyBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Run several agents on one instrument."""
    container = get_container(request)
    work = _request(caller, body)
    with container.heavy_work():
        results = container.agent_runner.run_many(body.agents, work, _data(request, caller, body.simulated))
    _audit(request, "AGENTS_RUN", caller.user_id, {"agents": [r.agent_id for r in results]})
    return {"instrument": work.instrument, "results": [r.as_dict() for r in results]}


@router.post("/agents/{agent_id}/run")
def run_agent(agent_id: str, request: Request, caller: Analyst, body: RunBody | None = None) -> dict[str, Any]:
    """Run one agent."""
    body = body or RunBody()
    container = get_container(request)
    spec = get_spec(agent_id)
    work = _request(caller, body)
    data = _data(request, caller, body.simulated)
    if spec.heavy:
        with container.heavy_work():
            result = container.agent_runner.run(spec.id, work, data)
    else:
        result = container.agent_runner.run(spec.id, work, data)
    return result.as_dict()


@router.post("/assistant/ask")
def ask(body: AskBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """The supervisor plans, runs agents, checks the result, and answers. It never places an order."""
    container = get_container(request)
    data = _data(request, caller, body.simulated)
    with container.heavy_work():
        answer = container.supervisor.ask(
            data, body.question, instrument=body.instrument, timeframe=Timeframe.parse(body.timeframe)
        )
    _audit(
        request, "ASSISTANT_ASKED", caller.user_id,
        {"session_id": answer["session_id"], "task": answer["task"], "instrument": answer["instrument"]},
    )  # fmt: skip
    return answer


@router.get("/assistant/answers")
def answers(request: Request, caller: Reader, limit: Annotated[int, Query(ge=1, le=100)] = 25) -> list[dict[str, Any]]:
    """Your past assistant answers."""
    query = (
        select(AnalysisRecord)
        .where(AnalysisRecord.user_id == caller.user_id, AnalysisRecord.id.startswith("ask_", autoescape=True))
        .order_by(AnalysisRecord.created_at.desc())
        .limit(limit)
    )
    with get_container(request).db.read_session() as db:
        return [
            {
                "session_id": r.id, "question": r.report_json.get("question"), "task": r.report_json.get("task"),
                "instrument": None if r.instrument == "-" else r.instrument, "view": r.direction,
                "created_at": r.created_at.isoformat(),
            }
            for r in db.execute(query).scalars()
        ]  # fmt: skip


@router.get("/assistant/answers/{session_id}")
def answer(session_id: str, request: Request, caller: Reader) -> dict[str, Any]:
    """One past assistant answer."""
    with get_container(request).db.read_session() as db:
        row = db.get(AnalysisRecord, session_id)
        if row is None or row.user_id != caller.user_id:
            raise NotFoundError("There is no answer with that id.")
        return {**row.report_json, "created_at": row.created_at.isoformat()}


# Kept so that programs written for the previous release still work.


@router.post("/agent/run")
def agent_workflow(body: WorkflowBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Ask the assistant a question about one instrument."""
    container = get_container(request)
    question = f"Should I buy or sell {body.instrument}?"
    with container.heavy_work():
        answer = container.supervisor.ask(
            _data(request, caller, False), question, instrument=body.instrument,
            timeframe=Timeframe.parse(body.timeframe),
        )  # fmt: skip
    _audit(request, "ASSISTANT_ASKED", caller.user_id, {"session_id": answer["session_id"], "task": answer["task"]})
    return answer


@router.post("/agent/specialists")
def specialists(body: WorkflowBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Run the agents used for a market analysis and return each result."""
    container = get_container(request)
    symbol = get_instrument(body.instrument).symbol
    work = AgentRequest(caller.user_id, symbol, Timeframe.parse(body.timeframe), 600)
    with container.heavy_work():
        results = container.agent_runner.run_many(
            agents_for("market_analysis", symbol), work, _data(request, caller, False)
        )
    _audit(request, "AGENTS_RUN", caller.user_id, {"agents": [r.agent_id for r in results]})
    return {"instrument": symbol, "results": [r.as_dict() for r in results]}
