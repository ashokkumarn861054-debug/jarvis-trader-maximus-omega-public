"""Health, readiness, metrics, data sources, live-trading status, and the audit log."""

from __future__ import annotations

import hmac
import importlib.metadata
import sqlite3
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import select

from apps.api.deps import Requires, get_container
from core.exceptions import ConfigurationError, ConflictError, PermissionDeniedError
from core.observability import METRICS, TRACE
from infrastructure.database.models import AuditLogRecord
from services.accounts.permissions import ADMIN, ANALYZE, READ, Principal
from services.brokers.catalog import broker_info
from services.monitoring.attention import ACT
from services.monitoring.machine import resources

router = APIRouter(prefix="/api/v1", tags=["System"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Analyst = Annotated[Principal, Depends(Requires(ANALYZE))]
Admin = Annotated[Principal, Depends(Requires(ADMIN))]


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    """Whether the application works. Public, quick, and without details an attacker could use."""
    return get_container(request).health()


@router.get("/ready")
def ready(request: Request) -> JSONResponse:
    """For load balancers: 200 when requests can be served, 503 when they cannot."""
    state = get_container(request).health()
    ok = state["database"] == "ok" and state["audit_chain_valid"] is not False
    return JSONResponse(
        status_code=200 if ok else 503,
        content={"ready": ok, "version": state["version"], "database": state["database"]},
    )


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(request: Request) -> str:
    """Prometheus metrics. Needs ``APEX_METRICS_TOKEN`` as a bearer token outside development."""
    settings = get_container(request).settings
    if settings.metrics_token:
        supplied = request.headers.get("authorization", "")
        if not hmac.compare_digest(supplied.encode(), f"Bearer {settings.metrics_token}".encode()):
            raise PermissionDeniedError("The metrics token is missing or wrong.")
    elif settings.is_strict:
        raise PermissionDeniedError("Set APEX_METRICS_TOKEN to read metrics on this server.")
    METRICS.gauge("live_trading_enabled", float(settings.live_trading_enabled))
    return METRICS.render_prometheus()


@router.get("/system/status")
def system_status(request: Request, caller: Reader) -> dict[str, Any]:
    """The state of each part of the application, for the system page."""
    container = get_container(request)
    return {
        **container.health(),
        "started_at": container.started_at.isoformat(),
        "market_data": container.market_data.summary(),
        "jobs": container.leases.status(),
        "streams": container.price_stream.active_symbols,
        "requests": METRICS.summary("http_request_duration_ms")[:40],
        "needs_action": sum(1 for f in container.attention.look() if f["level"] == ACT),
    }


@router.get("/system/attention")
def attention(request: Request, caller: Admin) -> dict[str, Any]:
    """What needs attention now and what to do about it, the newest failures, and the state of this computer."""
    container = get_container(request)
    return {
        "findings": container.attention.look(max_age_seconds=2.0),
        "problems": TRACE.problems(limit=30),
        "computer": resources(container.settings),
        "agent_queues": container.agent_runner.load(),
        "backups": container.backup.describe(),
    }


@router.post("/system/backup")
def back_up(request: Request, caller: Admin) -> dict[str, Any]:
    """Write today's backup now, into the server's own backup folder. It cannot be downloaded from here."""
    container = get_container(request)
    try:
        file = container.backup.make()
    except (ConfigurationError, OSError, sqlite3.Error) as exc:
        reason = exc.message if isinstance(exc, ConfigurationError) else f"The reason given was: {exc}."
        raise ConflictError(f"No backup was written. {reason}") from exc
    with container.db.session() as db:
        container.db.append_audit_event(db, "BACKUP_MADE", caller.user_id, {"file": file.name})
    return {"file": file.name, "bytes": file.stat().st_size}


@router.get("/system/trace/{reference}")
def trace(
    reference: Annotated[str, Path(pattern=r"^[A-Za-z0-9_.-]{8,64}$")], request: Request, caller: Admin
) -> dict[str, Any]:
    """Every step that one request or background job caused, and its entries in the audit log.

    The steps are kept in memory until the server stops. The audit entries stay.
    """
    container = get_container(request)
    with container.db.read_session() as db:
        rows = db.execute(
            select(AuditLogRecord)
            .where(AuditLogRecord.payload_json["reference"].as_string() == reference)
            .order_by(AuditLogRecord.id)
            .limit(200)
        ).scalars()
        entries = [{"id": r.id, "event_type": r.event_type, "created_at": r.created_at.isoformat()} for r in rows]
    return {"reference": reference, "steps": TRACE.of(reference), "audit": entries}


@router.get("/providers")
def providers(request: Request, caller: Reader) -> dict[str, Any]:
    """Every outside service, with its real state. "Connected" means a call worked within the last hour."""
    container = get_container(request)
    return {
        "market_data": container.market_data.summary(),
        "brokers": container.brokers.overview.for_agents(caller.user_id),
        "live_trading_enabled": container.settings.live_trading_enabled,
    }


@router.get("/providers/diagnostics")
def provider_diagnostics(request: Request, caller: Reader) -> dict[str, Any]:
    """Price sources and the paper broker in one list, each with its state."""
    container = get_container(request)
    entries = [
        {
            "name": source["id"],
            "title": source["title"],
            "category": "market_data",
            "state": str(source["status"]).upper(),
            "detail": source["detail"],
        }
        for source in container.market_data.provider_status()
    ]
    entries.append(
        {
            "name": "paper_broker_simulator",
            "title": "Paper trading",
            "category": "execution",
            "state": "PAPER_ONLY",
            "detail": "Fills are simulated by this application. No order leaves it.",
        }
    )
    for account in container.brokers.overview.for_agents(caller.user_id)["accounts"]:
        entries.append(
            {
                "name": account["broker"],
                "title": broker_info(account["broker"]).title,
                "category": "execution",
                "state": str(account["mode"]).upper(),
                "detail": f"Connection: {account['status'].replace('_', ' ')}.",
            }
        )
    return {"live_trading_enabled": container.settings.live_trading_enabled, "providers": entries}


@router.post("/providers/test")
def test_providers(request: Request, caller: Analyst) -> dict[str, Any]:
    """Make one real call to every configured price source and report what happened."""
    container = get_container(request)
    with container.heavy_work():
        return {"results": container.market_data.test_connections()}


@router.get("/live/readiness")
def live_readiness(request: Request, caller: Reader) -> dict[str, Any]:
    """Which conditions for a real-money order are met. The answer opens nothing: every order is checked again."""
    container = get_container(request)
    audit = container.check_audit(max_age_seconds=60.0)
    return container.brokers.overview.readiness(caller.user_id, audit_valid=audit.valid)


@router.get("/audit/verify")
def verify_audit(request: Request, caller: Reader) -> dict[str, Any]:
    """Recompute the audit chain. The answer is reused for 30 seconds."""
    outcome = asdict(get_container(request).check_audit(max_age_seconds=30.0))
    outcome["verified_at"] = outcome["verified_at"].isoformat()
    return {"audit_chain_valid": outcome["valid"], "total_events": outcome["entries"], **outcome}


#: Entry numbers are database integers, so anything larger is not an entry.
_Cursor = Annotated[int | None, Query(ge=1, le=2**63 - 1)]


def _events(request: Request, limit: int, before: int | None, actor: str | None) -> list[dict[str, Any]]:
    query = select(AuditLogRecord).order_by(AuditLogRecord.id.desc()).limit(limit)
    if actor is not None:
        query = query.where(AuditLogRecord.actor_id == actor)
    if before is not None:
        query = query.where(AuditLogRecord.id < before)
    with get_container(request).db.read_session() as db:
        return [
            {
                "id": r.id,
                "event_type": r.event_type,
                "actor_id": r.actor_id,
                "details": r.payload_json,
                "entry_hash": r.entry_hash[:16],
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in db.execute(query).scalars()
        ]


@router.get("/audit/logs")
def my_audit_log(
    request: Request, caller: Reader, limit: Annotated[int, Query(ge=1, le=500)] = 50, before: _Cursor = None
) -> list[dict[str, Any]]:
    """Your own events only."""
    return _events(request, limit, before, caller.user_id)


@router.get("/admin/audit")
def full_audit_log(
    request: Request, caller: Admin, limit: Annotated[int, Query(ge=1, le=500)] = 100, before: _Cursor = None
) -> list[dict[str, Any]]:
    """Everyone's events, for administrators."""
    return _events(request, limit, before, None)


@router.get("/security/sbom")
def software_inventory(request: Request, caller: Reader) -> dict[str, Any]:
    """Every installed Python package, in CycloneDX form."""
    packages = {str(d.metadata["Name"]): d.version for d in importlib.metadata.distributions() if d.metadata["Name"]}
    components = [
        {"type": "library", "name": name, "version": version, "purl": f"pkg:pypi/{name.lower()}@{version}"}
        for name, version in sorted(packages.items(), key=lambda item: item[0].lower())
    ]
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "componentCount": len(components),
        "components": components,
    }
