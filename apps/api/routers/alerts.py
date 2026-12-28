"""Price and indicator alerts, and in-app notifications."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from apps.api.deps import Requires, get_container
from infrastructure.database.models import MonitorRuleRecord, NotificationRecord
from services.accounts.permissions import ANALYZE, READ, Principal
from services.monitoring.monitor import CONDITIONS

router = APIRouter(prefix="/api/v1", tags=["Alerts"])

Reader = Annotated[Principal, Depends(Requires(READ))]
Analyst = Annotated[Principal, Depends(Requires(ANALYZE))]


class AlertRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, populate_by_name=True)

    instrument: str = Field(max_length=40)
    condition_type: str = Field(max_length=40)
    target: float = Field(validation_alias=AliasChoices("target", "target_price"))
    timeframe: str = "H1"


class ReadRequest(BaseModel):
    ids: list[str] | None = Field(default=None, max_length=500)


def _rule(rule: MonitorRuleRecord) -> dict[str, Any]:
    return {
        "rule_id": rule.id,
        "instrument": rule.instrument,
        "condition_type": rule.condition_type,
        "title": CONDITIONS[rule.condition_type].title if rule.condition_type in CONDITIONS else rule.condition_type,
        "target": rule.target_price,
        "target_price": rule.target_price,
        "timeframe": rule.timeframe,
        "is_active": rule.is_active,
        "triggered": rule.triggered,
        "last_error": rule.last_error,
        "last_checked_at": rule.last_checked_at.isoformat() if rule.last_checked_at else None,
        "triggered_at": rule.triggered_at.isoformat() if rule.triggered_at else None,
        "created_at": rule.created_at.isoformat() if rule.created_at else None,
    }


def _notification(record: NotificationRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "severity": record.severity,
        "category": record.category,
        "title": record.title,
        "message": record.message,
        "is_read": record.is_read,
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


@router.get("/monitors/conditions")
def conditions(caller: Reader) -> list[dict[str, Any]]:
    """The conditions an alert can watch."""
    return [c.as_dict() for c in CONDITIONS.values()]


@router.get("/monitors")
def list_alerts(request: Request, caller: Reader) -> list[dict[str, Any]]:
    """Your alerts."""
    return [_rule(r) for r in get_container(request).monitoring.list_rules(caller.user_id)]


@router.post("/monitors")
def create_alert(body: AlertRequest, request: Request, caller: Analyst) -> dict[str, Any]:
    """Create an alert."""
    rule = get_container(request).monitoring.create_rule(
        caller.user_id, body.instrument, body.condition_type, body.target, body.timeframe
    )
    return _rule(rule)


@router.delete("/monitors/{rule_id}")
def delete_alert(rule_id: str, request: Request, caller: Analyst) -> dict[str, Any]:
    """Delete an alert."""
    get_container(request).monitoring.delete_rule(caller.user_id, rule_id)
    return {"status": "deleted", "rule_id": rule_id}


@router.post("/monitors/evaluate")
def evaluate_alerts(request: Request, caller: Analyst) -> dict[str, Any]:
    """Check your alerts now, instead of waiting for the background worker. Other people's are not touched."""
    sent = get_container(request).monitoring.evaluate(caller.user_id)
    return {"evaluated": True, "notifications_generated": len(sent), "notifications": [_notification(n) for n in sent]}


@router.get("/notifications")
def notifications(
    request: Request,
    caller: Reader,
    unread_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[dict[str, Any]]:
    """Your notifications, newest first."""
    rows = get_container(request).notifications.recent(caller.user_id, unread_only=unread_only, limit=limit)
    return [_notification(n) for n in rows]


@router.get("/notifications/unread-count")
def unread_count(request: Request, caller: Reader) -> dict[str, int]:
    """How many notifications you have not read."""
    return {"unread": get_container(request).notifications.unread_count(caller.user_id)}


@router.post("/notifications/read")
def mark_read(request: Request, caller: Reader, body: ReadRequest | None = None) -> dict[str, int]:
    """Mark the given notifications, or all of yours, as read."""
    ids = body.ids if body is not None else None
    return {"marked": get_container(request).notifications.mark_read(caller.user_id, ids)}
