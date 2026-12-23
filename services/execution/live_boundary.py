"""Fail-closed Live Execution Readiness & Broker Authorization Boundary (Section 8)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.configuration.settings import Settings
from core.exceptions import LiveTradingDisabledError


@dataclass(frozen=True)
class LiveReadinessCheck:
    ready: bool
    live_trading_enabled: bool
    checks: dict[str, bool]
    blocking_reasons: list[str]


class LiveExecutionBoundary:
    """Fail-closed boundary governing any future live brokerage integration.

    No real-money order can ever be placed merely because an env var or API key exists.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def evaluate_readiness(
        self,
        *,
        audit_chain_valid: bool,
        emergency_stop_active: bool,
        explicit_human_authorization: bool = False,
    ) -> LiveReadinessCheck:
        checks = {
            "broker_adapter_connected": self.settings.broker_provider != "paper_simulator",
            "broker_credentials_present": bool(self.settings.broker_api_key and self.settings.broker_account_id),
            "audit_chain_valid": audit_chain_valid,
            "emergency_stop_clear": not emergency_stop_active,
            "explicit_human_authorization": explicit_human_authorization,
            "live_trading_flag_enabled": bool(self.settings.live_trading_enabled),
        }
        reasons = [f"Failed gate: {k}" for k, passed in checks.items() if not passed]
        return LiveReadinessCheck(
            ready=len(reasons) == 0,
            live_trading_enabled=False,
            checks=checks,
            blocking_reasons=reasons,
        )

    def assert_live_allowed(self) -> None:
        """Always fails closed in v3.3.0 until a real broker adapter + full authorization pass."""
        raise LiveTradingDisabledError()

    def broker_connection_procedure(self) -> dict[str, Any]:
        return {
            "current_mode": "PAPER_SIMULATOR_ONLY",
            "live_trading_enabled": False,
            "required_steps_to_activate": [
                "1. Connect a regulated broker adapter (e.g., OANDA v20 / IBKR) implementing BrokerAdapter.",
                "2. Configure broker provider, API key, and account ID via managed secret store.",
                "3. Verify live connectivity & demo-account reconciliation with zero audit-chain errors.",
                "4. Complete explicit per-session human authorization and risk-policy sign-off.",
            ],
        }
