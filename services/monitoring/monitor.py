"""Durable monitoring and alert service with worker-restart recovery."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from infrastructure.database.models import MonitorRuleRecord, NotificationRecord
from infrastructure.database.session import DatabaseManager
from services.market_data.service import MarketDataService


class MonitoringService:
    """Evaluates user-authorized price/invalidation/SL/TP monitors durably from the database."""

    def __init__(self, db_manager: DatabaseManager, market_data: MarketDataService) -> None:
        self.db_manager = db_manager
        self.market_data = market_data

    def create_rule(
        self,
        db: Session,
        user_id: str,
        instrument: str,
        condition_type: str,
        target_price: float,
    ) -> MonitorRuleRecord:
        if condition_type not in ("price_above", "price_below", "stop_loss_hit", "take_profit_hit", "invalidation"):
            raise ValueError(f"Unsupported condition_type: {condition_type}")
        rule = MonitorRuleRecord(
            id=f"mon_{uuid.uuid4().hex[:14]}",
            user_id=user_id,
            instrument=instrument.upper(),
            condition_type=condition_type,
            target_price=target_price,
            is_active=True,
            triggered=False,
        )
        db.add(rule)
        db.flush()
        self.db_manager.append_audit_event(
            db,
            "MONITOR_CREATED",
            user_id,
            {"rule_id": rule.id, "instrument": rule.instrument, "condition": condition_type, "target": target_price},
        )
        return rule

    def evaluate_all_active(self, db: Session) -> list[NotificationRecord]:
        """Recover and evaluate all active un-triggered monitor rules from persistent DB."""
        rules = (
            db.execute(
                select(MonitorRuleRecord).where(
                    MonitorRuleRecord.is_active.is_(True),
                    MonitorRuleRecord.triggered.is_(False),
                )
            )
            .scalars()
            .all()
        )
        notifications: list[NotificationRecord] = []
        now = datetime.now(UTC)

        for rule in rules:
            rule.last_checked_at = now
            try:
                quote = self.market_data.get_quote(rule.instrument, require_fresh=True)
            except Exception as exc:
                notif = NotificationRecord(
                    id=f"ntf_{uuid.uuid4().hex[:14]}",
                    user_id=rule.user_id,
                    severity="warning",
                    title=f"Data provider issue on {rule.instrument}",
                    message=f"Monitor {rule.id} could not evaluate: {exc}",
                )
                db.add(notif)
                notifications.append(notif)
                continue

            mid = (quote.bid + quote.ask) / 2.0
            hit = False
            if rule.condition_type in ("price_above", "take_profit_hit") and mid >= rule.target_price:
                hit = True
            elif rule.condition_type in ("price_below", "stop_loss_hit", "invalidation") and mid <= rule.target_price:
                hit = True

            if hit:
                rule.triggered = True
                rule.is_active = False
                rule.triggered_at = now
                notif = NotificationRecord(
                    id=f"ntf_{uuid.uuid4().hex[:14]}",
                    user_id=rule.user_id,
                    severity="alert",
                    title=f"Monitor triggered: {rule.instrument} ({rule.condition_type})",
                    message=(
                        f"{rule.instrument} mid price {mid:.5f} satisfied {rule.condition_type} "
                        f"target {rule.target_price:.5f}."
                    ),
                )
                db.add(notif)
                notifications.append(notif)
                self.db_manager.append_audit_event(
                    db,
                    "MONITOR_TRIGGERED",
                    rule.user_id,
                    {"rule_id": rule.id, "instrument": rule.instrument, "mid": mid, "target": rule.target_price},
                )
        db.flush()
        return notifications
