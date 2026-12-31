"""The jobs this application runs in the background."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select

from core.exceptions import ApexError
from core.observability import get_logger
from infrastructure.database.models import (
    AgentRunRecord,
    AIUsageRecord,
    AnalysisRecord,
    NewsEventRecord,
    NotificationRecord,
    ScreenshotRecord,
)
from infrastructure.database.session import AuditVerification, DatabaseManager
from services.accounts.service import remove_files
from services.execution.paper import PaperTradingEngine
from services.jobs.worker import Job
from services.monitoring.monitor import MonitoringService
from services.news.desk import remove_old

log = get_logger(__name__)


def process_paper_orders(paper: PaperTradingEngine) -> str:
    """Fill waiting orders and apply stops and targets for everyone with something open."""
    users = paper.users_with_active_orders()
    failed = 0
    for user_id in users:
        try:
            paper.process_account(user_id)
        except ApexError as exc:
            failed += 1
            log.warning("paper_account_not_processed", extra={"user": user_id, "code": exc.code})
    return f"{len(users)} accounts checked" + (f", {failed} could not be checked" if failed else "")


def purge_expired(db: DatabaseManager, storage_dir: Path, days: int, now: datetime) -> str:
    """Delete chart images, agent runs, usage rows, and read notifications older than the retention period."""
    cutoff = now - timedelta(days=days)
    with db.session() as session:
        old = session.execute(
            select(ScreenshotRecord.id, ScreenshotRecord.storage_filename).where(ScreenshotRecord.created_at < cutoff)
        ).all()
        ids = [row[0] for row in old]
        for start in range(0, len(ids), 500):
            session.execute(delete(ScreenshotRecord).where(ScreenshotRecord.id.in_(ids[start : start + 500])))
        session.execute(delete(AnalysisRecord).where(AnalysisRecord.created_at < cutoff))
        session.execute(delete(AgentRunRecord).where(AgentRunRecord.created_at < cutoff))
        session.execute(delete(AIUsageRecord).where(AIUsageRecord.created_at < cutoff))
        session.execute(delete(NewsEventRecord).where(NewsEventRecord.event_time < cutoff))
        remove_old(session, now)
        session.execute(
            delete(NotificationRecord).where(
                NotificationRecord.created_at < cutoff, NotificationRecord.is_read.is_(True)
            )
        )
    removed = remove_files(storage_dir, [row[1] for row in old])
    return f"{removed} chart images older than {days} days removed"


def build_jobs(
    *,
    db: DatabaseManager,
    paper: PaperTradingEngine,
    monitoring: MonitoringService,
    check_audit: Callable[[], AuditVerification],
    storage_dir: Path,
    retention_days: int,
    interval_seconds: float,
    extra: tuple[Job, ...] = (),
) -> tuple[Job, ...]:
    def audit() -> str:
        outcome = check_audit()
        return f"{outcome.entries} entries: {outcome.detail}"

    return (
        Job("paper_orders", interval_seconds, 300.0, lambda: process_paper_orders(paper)),
        Job("alerts", interval_seconds, 300.0, lambda: f"{len(monitoring.evaluate())} alerts sent"),
        Job("audit_check", 3_600.0, 1_800.0, audit),
        Job(
            "retention",
            86_400.0,
            1_800.0,
            lambda: purge_expired(db, storage_dir, retention_days, datetime.now(UTC)),
        ),
        *extra,
    )
