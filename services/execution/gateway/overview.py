"""Broker accounts as the interface and the agents see them, and what still stands between them and real money."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.configuration.settings import Settings
from core.contracts.broker import AccountMode, Environment
from infrastructure.database.models import AccountSnapshotRecord, BrokerAccountRecord, OrderIntentRecord
from infrastructure.database.session import DatabaseManager
from services.brokers.accounts import CONNECTED, SIGN_IN_NEEDED, BrokerAccounts
from services.brokers.catalog import adapter_entry, broker_info
from services.execution.gateway.authorizations import LiveAuthorizations
from services.execution.gateway.states import OPEN, UNRESOLVED
from services.execution.gateway.switches import KillSwitches, Stop
from services.execution.gateway.views import order_view, when
from services.markets.compliance import live_route
from services.markets.instruments import all_instruments

#: The words that the interface puts on an account. Each mode has its own, so that none is mistaken for another.
MODE_WORDS = {
    AccountMode.PRACTICE: ("PRACTICE", "The broker's own practice system. No real money."),
    AccountMode.LIVE_READ_ONLY: ("REAL ACCOUNT, READ ONLY", "Real money is in this account. Orders are blocked."),
    AccountMode.LIVE_TRADING: ("REAL MONEY, ORDERS ON", "Orders you confirm here spend real money."),
}


@dataclass(frozen=True)
class Gate:
    id: str
    requirement: str
    passed: bool
    detail: str


def stop_view(stop: Stop) -> dict[str, Any]:
    return {
        "id": stop.id, "scope": stop.scope, "target": stop.target, "reason": stop.reason, "text": stop.describes,
        "set_at": stop.set_at.isoformat(),
    }  # fmt: skip


class BrokerOverview:
    def __init__(
        self,
        db: DatabaseManager,
        settings: Settings,
        clock: Callable[[], datetime],
        authorizations: LiveAuthorizations,
        switches: KillSwitches,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._authorizations = authorizations
        self._switches = switches

    # Accounts -------------------------------------------------------------------------------------------

    def accounts(self, user_id: str) -> list[dict[str, Any]]:
        with self._db.read_session() as db:
            return [self._view(db, row) for row in BrokerAccounts.rows(db, user_id)]

    def account(self, user_id: str, account_id: str) -> dict[str, Any]:
        """One account with its value over time and its latest orders."""
        with self._db.read_session() as db:
            row = BrokerAccounts.row(db, user_id, account_id)
            orders = db.execute(
                select(OrderIntentRecord)
                .where(OrderIntentRecord.account_id == account_id)
                .order_by(OrderIntentRecord.created_at.desc(), OrderIntentRecord.id.desc())
                .limit(50)
            ).scalars()
            return {
                **self._view(db, row),
                "orders": [order_view(order, row) for order in orders],
                "worth_by_day": [
                    {"day": s.day, "opening": s.opening, "worth": s.equity} for s in reversed(self._days(db, row, 180))
                ],
            }

    @staticmethod
    def _days(db: Session, row: BrokerAccountRecord, count: int) -> Sequence[AccountSnapshotRecord]:
        return (
            db.execute(
                select(AccountSnapshotRecord)
                .where(AccountSnapshotRecord.account_ref == row.id)
                .order_by(AccountSnapshotRecord.epoch.desc(), AccountSnapshotRecord.day.desc())
                .limit(count)
            )
            .scalars()
            .all()
        )

    def _view(self, db: Session, row: BrokerAccountRecord) -> dict[str, Any]:
        info, environment = broker_info(row.broker), Environment(row.environment)
        entry = adapter_entry(row.broker, environment)
        mode = self._authorizations.mode(db, row)
        badge, meaning = MODE_WORDS[mode]
        days = self._days(db, row, 1)
        names = [state.value for state in OPEN | UNRESOLVED]
        waiting = db.execute(
            select(func.count(OrderIntentRecord.id)).where(
                OrderIntentRecord.account_id == row.id, OrderIntentRecord.state.in_(names)
            )
        ).scalar_one()
        live = environment is Environment.LIVE
        return {
            "id": row.id,
            "broker": row.broker,
            "broker_title": info.title,
            "environment": environment.value,
            "label": row.label,
            "hint": row.account_hint,
            "currency": row.currency,
            "mode": mode.value,
            "badge": badge,
            "meaning": meaning,
            "status": row.status,
            "status_detail": row.status_detail,
            "sign_in_needed": row.status == SIGN_IN_NEEDED,
            "signs_in_on_broker_page": entry.sign_in is not None,
            "signed_in_until": when(row.token_expires_at),
            "verified_at": when(row.verified_at),
            "verified_by": row.verified_by,
            "profile": row.profile_json,
            "capabilities": sorted(c.value for c in entry.capabilities),
            "balances": row.balances_json,
            "holdings": row.holdings_json,
            "reconciled": row.reconciled,
            "differences": list(row.differences_json),
            "last_synced_at": when(row.last_synced_at),
            "day": (
                {"day": days[0].day, "opening": days[0].opening, "worth": days[0].equity, "peak": days[0].peak}
                if days
                else None
            ),
            "open_orders": int(waiting),
            "stops": [stop_view(s) for s in self._switches.active(db, row.user_id, account_id=row.id)],
            "permission": self._authorizations.describe(db, row) if live else None,
            "obstacles": self._authorizations.obstacles(db, row.user_id, row) if live else [],
        }

    # Real money -----------------------------------------------------------------------------------------

    def _route(self, broker: str) -> bool:
        """Whether the loaded rules allow real-money orders for anything at all through this broker."""
        return any(live_route(i, broker, self._settings.jurisdiction).permitted for i in all_instruments())

    def readiness(self, user_id: str, *, audit_valid: bool | None) -> dict[str, Any]:
        """Every condition for a real-money order that can be checked before there is an order.

        The gateway checks all of them again, and more, for each order. This report opens nothing.
        """
        with self._db.read_session() as db:
            rows = [r for r in BrokerAccounts.rows(db, user_id) if r.environment == Environment.LIVE.value]
            connected = [r for r in rows if r.status == CONNECTED and r.verified_at is not None]
            agree = [r for r in connected if r.reconciled]
            routed = [r for r in connected if self._route(r.broker)]
            permitted = [r for r in rows if self._authorizations.current(db, r) is not None]
            stops = [
                s for s in self._switches.active(db, user_id) if s.scope in ("server", "all")
            ]  # fmt: skip
            proof = self._authorizations.has_second_factor(db, user_id)
            ready = [r for r in permitted if r in agree and r in routed]
        gates = (
            _gate(
                "operator_switch",
                "The operator of this server allows real-money trading",
                self._settings.live_trading_enabled,
                "It is off. APEX_LIVE_TRADING_ENABLED in the settings file turns it on.",
            ),
            _gate(
                "real_account",
                "A real broker account is connected, and the broker confirmed that it is real",
                bool(connected),
                "No real account is connected.",
            ),
            _gate(
                "rules_of_the_country",
                "The rules on file allow real-money orders through that broker",
                bool(routed),
                f"No connected broker has an open route for residents of '{self._settings.jurisdiction}'.",
            ),
            _gate(
                "records_agree",
                "Holdings and orders agree with the broker's record",
                bool(agree),
                "No real account has been compared with its broker without differences.",
            ),
            _gate(
                "second_step",
                "An authenticator app is set up for the second step",
                proof,
                "Set up an authenticator app in Settings.",
            ),
            _gate(
                "owner_permission",
                "You gave a permission that has not ended",
                bool(permitted),
                "No permission is active. You give one on the Brokers page, for a few hours and up to amounts you set.",
            ),
            _gate(
                "no_emergency_stop",
                "No emergency stop covers all of your accounts",
                not stops,
                " ".join(s.describes for s in stops),
            ),
            _gate(
                "audit_log",
                "The audit log is intact",
                audit_valid is True,
                "The audit log has not been checked yet." if audit_valid is None else "The audit log has been changed.",
            ),
        )
        passed = all(gate.passed for gate in gates) and bool(ready)
        return {
            "ready": passed,
            "live_trading_enabled": self._settings.live_trading_enabled,
            "accounts_open_for_orders": [{"id": r.id, "label": r.label, "broker": r.broker} for r in ready],
            "checks": {gate.id: gate.passed for gate in gates},
            "gates": [asdict(gate) for gate in gates],
            "blocking_reasons": [gate.detail for gate in gates if not gate.passed],
            "steps": list(STEPS),
            "evidence": (
                "The connections were tested against message shapes copied from the brokers' documents. No real order "
                "has ever been sent with this application, so begin with the smallest order your broker accepts."
            ),
        }

    def for_agents(self, user_id: str) -> dict[str, Any]:
        """What the agents may know: how many accounts there are and in which mode. No balances and no numbers."""
        with self._db.read_session() as db:
            rows = BrokerAccounts.rows(db, user_id)
            modes = [self._authorizations.mode(db, row).value for row in rows]
        return {
            "accounts": [
                {
                    "broker": row.broker, "mode": mode, "status": row.status, "reconciled": row.reconciled,
                    "last_synced_at": when(row.last_synced_at),
                }
                for row, mode in zip(rows, modes, strict=True)
            ],
            "status": "paper_only" if not rows else "connected" if any(r.status == CONNECTED for r in rows) else "off",
            "detail": (
                "Only the built-in paper account is used."
                if not rows
                else "Broker accounts are connected. Agents cannot send orders to them."
            ),
        }  # fmt: skip


def _gate(id: str, requirement: str, passed: bool, detail: str) -> Gate:
    return Gate(id, requirement, bool(passed), "Met." if passed else detail)


STEPS = (
    "Run on paper first, and then on a broker's practice account, until you trust what you see.",
    "Set up an authenticator app in Settings.",
    "Have the operator of this server set APEX_LIVE_TRADING_ENABLED=true in the settings file and restart it.",
    "Connect your own broker account on the Brokers page and let it compare its records.",
    "Meet your broker's conditions for orders through its interface, such as a registered internet address.",
    "Give a permission on the Brokers page: which instruments, how much, how many orders, for how many hours.",
    "Confirm every single order. Nothing is ever sent without that.",
)
