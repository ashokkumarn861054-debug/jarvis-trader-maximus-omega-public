"""The wall between this application and real money.

This build has no code path that can send a real order. The gates below describe what would have to be true before
one could be added. Passing every gate that can be checked today still does not switch anything on.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.configuration.settings import Settings
from core.exceptions import LiveTradingDisabledError


@dataclass(frozen=True)
class LiveGate:
    id: str
    requirement: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class LiveReadinessCheck:
    ready: bool
    live_trading_enabled: bool
    gates: tuple[LiveGate, ...]

    @property
    def checks(self) -> dict[str, bool]:
        return {gate.id: gate.passed for gate in self.gates}

    @property
    def blocking_reasons(self) -> list[str]:
        return [gate.detail for gate in self.gates if not gate.passed]


class LiveExecutionBoundary:
    """Reports how far the installation is from being able to trade real money. The answer is always "not ready"."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def evaluate_readiness(
        self,
        *,
        audit_chain_valid: bool,
        emergency_stop_active: bool,
        reconciled: bool = True,
        practice_account_connected: bool = False,
    ) -> LiveReadinessCheck:
        settings = self._settings

        def gate(id: str, requirement: str, passed: bool, detail: str) -> LiveGate:
            return LiveGate(id, requirement, passed, "Met." if passed else detail)

        gates = (
            gate(
                "live_broker_adapter",
                "A reviewed adapter for a regulated broker",
                False,
                "This build contains no adapter that can send a real order.",
            ),
            gate(
                "live_trading_switch",
                "A live-trading switch turned on by the owner",
                bool(settings.live_trading_enabled),
                "Live trading is fixed to off in the configuration and cannot be turned on.",
            ),
            gate(
                "owner_authorization",
                "Written approval by the owner for each live account",
                False,
                "No approval is recorded, and this build has no way to record one.",
            ),
            gate(
                "regulatory_approval",
                "Exchange and broker approval for automated orders",
                False,
                "In India, automated orders need an approved algorithm, a registered static address, and the "
                "broker's consent. None of this has been arranged.",
            ),
            gate(
                "practice_account",
                "A working connection to a broker's practice account",
                practice_account_connected,
                "No broker practice account is connected.",
            ),
            gate("audit_chain", "An intact audit log", audit_chain_valid, "The audit log failed its integrity check."),
            gate(
                "reconciliation",
                "Account records that add up",
                reconciled,
                "The account's balance does not match its records.",
            ),
            gate(
                "emergency_stop",
                "Emergency stop released",
                not emergency_stop_active,
                "The emergency stop is active.",
            ),
        )
        return LiveReadinessCheck(ready=False, live_trading_enabled=False, gates=gates)

    def assert_live_allowed(self) -> None:
        raise LiveTradingDisabledError()

    def broker_connection_procedure(self) -> dict[str, Any]:
        return {
            "current_mode": "PAPER_SIMULATOR_ONLY",
            "live_trading_enabled": False,
            "required_steps_to_activate": [
                "Choose a regulated broker with an official order API and open an account in your own name.",
                "Get the exchange and broker approvals that automated orders need where you live.",
                "Have an adapter for that broker written, reviewed, and tested on its practice account.",
                "Run on paper until results, reconciliation, and the emergency stop have been checked over months.",
                "Give explicit approval for the change that would allow live orders. Nothing here does so by itself.",
            ],
        }


def readiness_summary(check: LiveReadinessCheck, procedure: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    return {
        "ready": check.ready,
        "live_trading_enabled": check.live_trading_enabled,
        "checks": check.checks,
        "gates": [dict(gate.__dict__) for gate in check.gates],
        "blocking_reasons": check.blocking_reasons,
        "connection_procedure": procedure(),
    }
