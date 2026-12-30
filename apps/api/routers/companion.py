"""The desktop companion: connecting it, and the short report that it shows. Nothing here can place an order."""

from __future__ import annotations

import ipaddress
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from apps.api.deps import Requires, caller_address, get_container
from core.exceptions import PermissionDeniedError
from services.accounts.permissions import MANAGE, READ, Principal

router = APIRouter(prefix="/api/v1/companion", tags=["Desktop companion"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Owner = Annotated[Principal, Depends(Requires(MANAGE))]


class Device(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: str = Field(min_length=1, max_length=120)


class Secret(BaseModel):
    model_config = ConfigDict(extra="forbid")

    secret: str = Field(min_length=20, max_length=100)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow: bool


def _from_this_computer(request: Request) -> None:
    """A page of another site cannot start a connection, and neither can another computer."""
    try:
        near = ipaddress.ip_address(caller_address(request)).is_loopback
    except ValueError:
        near = False
    if not near or request.headers.get("origin") or request.headers.get("sec-fetch-site"):
        raise PermissionDeniedError("A companion connects only from the computer on which the application runs.")


@router.post("/pairings", status_code=201)
def begin(body: Device, request: Request) -> dict[str, Any]:
    """Ask to be connected. Only a program on this computer can. The person decides on the settings page."""
    _from_this_computer(request)
    return get_container(request).pairings.begin(body.device)


@router.post("/pairings/{pairing_id}/collect")
def collect(pairing_id: str, body: Secret, request: Request) -> dict[str, Any]:
    """The companion's own key, once, after the person allowed it."""
    _from_this_computer(request)
    return get_container(request).pairings.collect(pairing_id, body.secret)


@router.get("/pairings/{pairing_id}")
def look(pairing_id: str, request: Request, caller: Owner) -> dict[str, Any]:
    """The code to compare with the one that the companion shows."""
    return get_container(request).pairings.look(pairing_id)


@router.post("/pairings/{pairing_id}/decision")
def decide(pairing_id: str, body: Decision, request: Request, caller: Owner) -> dict[str, Any]:
    """Allow or refuse a companion. It gets a key that can read and ask, and nothing else."""
    return get_container(request).pairings.decide(caller, pairing_id, body.allow)


@router.get("/state")
def state(request: Request, caller: Reader) -> dict[str, Any]:
    """What the companion shows: the kind of money in use, stops, work under way, and unread notifications."""
    container = get_container(request)
    user = caller.user_id
    stops = [s for s in container.switches.listed(user) if s.scope in ("all", "server")]
    modes = {a["mode"] for a in container.brokers.overview.accounts(user)}
    mode = next((m for m in ("live_trading", "live_read_only", "practice") if m in modes), "paper")
    health = container.health()
    unread = container.notifications.recent(user, unread_only=True, limit=8)
    return {
        "application": "APEX-QUANTUM", "version": container.settings.version,
        "time": container.clock().isoformat(),
        "money": mode, "stopped": bool(stops),
        "healthy": health["status"] == "ok", "health": health["status"],
        "work": container.council.running(user),
        "waiting_agents": sum(p["waiting"] for p in container.agent_runner.load().values()),
        "unread": container.notifications.unread_count(user),
        "notifications": [
            {"id": n.id, "severity": n.severity, "category": n.category, "title": n.title, "message": n.message,
             "created_at": n.created_at.isoformat()} for n in unread
        ],
    }  # fmt: skip
