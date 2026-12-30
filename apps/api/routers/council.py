"""The AI council and the language models behind it. Nothing here can place an order."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from apps.api.deps import Requires, get_container
from core.configuration.envfile import settings_file, user_folder
from core.contracts.vocabulary import Timeframe
from services.accounts.permissions import ADMIN, ANALYZE, READ, Principal
from services.agents.platform import Caller

router = APIRouter(prefix="/api/v1", tags=["AI council"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Analyst = Annotated[Principal, Depends(Requires(ANALYZE))]


class SessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=3, max_length=1_000)
    instrument: str | None = Field(default=None, max_length=40)
    timeframe: str = "D1"
    simulated: bool = False
    #: The AI members to ask, by id. All that have a key when it is left out.
    members: list[str] | None = Field(default=None, max_length=8)


@router.get("/council")
def seats(request: Request, caller: Reader) -> dict[str, Any]:
    """The four AI identities with their real models, the desks of local agents, and what one session may cost."""
    # Where the keys go is told to administrators only, because the path holds the name of the computer's user.
    where = (
        {"settings_file": str(settings_file() or user_folder(Path.home()) / ".env")} if ADMIN in caller.scopes else {}
    )
    return {**get_container(request).council.seats(), **where}


@router.post("/council/sessions", status_code=202)
def open_session(body: SessionBody, request: Request, caller: Analyst) -> dict[str, Any]:
    """Start a session. It runs in the background; read it by its id to follow the eight steps."""
    container = get_container(request)
    who = Caller(caller.user_id, caller.role, frozenset(caller.scopes))
    session = container.council.open(
        who, body.question, instrument=body.instrument, timeframe=Timeframe.parse(body.timeframe),
        simulated=body.simulated, members=body.members,
    )  # fmt: skip
    with container.db.session() as db:
        facts = {"session_id": session["id"], "instrument": session["instrument"]}
        container.db.append_audit_event(db, "COUNCIL_OPENED", caller.user_id, facts)
    return session


@router.get("/council/sessions")
def sessions(request: Request, caller: Reader, limit: Annotated[int, Query(ge=1, le=100)] = 25) -> list[dict[str, Any]]:
    """Your past council sessions."""
    return get_container(request).council.sessions(caller.user_id, limit)


@router.get("/council/sessions/{session_id}")
def session(session_id: str, request: Request, caller: Reader) -> dict[str, Any]:
    """One session: its steps, the members' claims, disagreements, checks, summary, and any proposed paper order."""
    return get_container(request).council.session(caller.user_id, session_id)


@router.post("/council/sessions/{session_id}/cancel")
def stop(session_id: str, request: Request, caller: Analyst) -> dict[str, Any]:
    """Stop your running session. Calls to a model that have begun are still paid for."""
    return get_container(request).council.cancel(caller.user_id, session_id)


@router.get("/ai/status")
def ai_status(request: Request, caller: Reader) -> dict[str, Any]:
    """Which language models are set up, what they cost, and what was spent today."""
    return get_container(request).ai.status()


@router.get("/ai/usage")
def ai_usage(
    request: Request, caller: Reader, days: Annotated[int, Query(ge=1, le=365)] = 30, everyone: bool = False
) -> dict[str, Any]:
    """Calls, failures, tokens, cost, and speed of the language models. ``everyone`` is for administrators."""
    if everyone:
        caller.require(ADMIN)
    return get_container(request).ai.usage(None if everyone else caller.user_id, days)
