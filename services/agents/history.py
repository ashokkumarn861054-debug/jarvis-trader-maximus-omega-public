"""How each agent did lately, from the record of its runs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from infrastructure.database.models import AgentRunRecord
from infrastructure.database.session import DatabaseManager
from services.agents.framework import AgentStatus

_BROKE = (AgentStatus.FAILED.value, AgentStatus.TIMEOUT.value)


def recent(db: DatabaseManager, user_id: str, since: datetime) -> dict[str, dict[str, Any]]:
    """Runs, answers, faults, usual duration, and the last run of every agent that this person ran."""
    run = AgentRunRecord
    query = (
        select(run.agent_id, run.status, func.count(), func.avg(run.duration_ms), func.max(run.created_at))
        .where(run.user_id == user_id, run.created_at >= since)
        .group_by(run.agent_id, run.status)
    )
    found: dict[str, dict[str, Any]] = {}
    with db.read_session() as session:
        for agent, status, count, duration, last in session.execute(query):
            row = found.setdefault(agent, {"runs": 0, "answered": 0, "broke": 0, "usual_ms": None, "last_run_at": last})
            row["runs"] += count
            if status == AgentStatus.OK.value:
                row["answered"], row["usual_ms"] = count, round(duration, 1)
            elif status in _BROKE:
                row["broke"] += count
            row["last_run_at"] = max(row["last_run_at"], last)
    for row in found.values():
        row["last_run_at"] = row["last_run_at"].isoformat()
    return found
