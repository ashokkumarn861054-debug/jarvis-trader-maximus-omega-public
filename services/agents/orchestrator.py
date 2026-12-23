"""Permission-controlled Autonomous Agent State Machine with Human Approval Gate."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from core.contracts.schemas import TradeAction
from core.events.bus import DomainEvent, EventBus
from core.exceptions import LiveTradingDisabledError, SecurityError
from services.intelligence.layered_engine import EightLayerIntelligenceEngine


class AgentState(StrEnum):
    PLAN = "PLAN"
    INSPECT_MARKET = "INSPECT_MARKET"
    EVALUATE_LAYERS = "EVALUATE_LAYERS"
    VERIFY_EVIDENCE = "VERIFY_EVIDENCE"
    RISK_GATE = "RISK_GATE"
    AWAIT_HUMAN_APPROVAL = "AWAIT_HUMAN_APPROVAL"
    COMPLETE = "COMPLETE"
    HALTED = "HALTED"


ALLOWED_AGENT_PERMISSIONS: frozenset[str] = frozenset(
    {"READ_MARKET", "RUN_QUANT", "EVALUATE_RISK", "PROPOSE_DEMO_ORDER"}
)


class AgentStepTrace(BaseModel):
    state: AgentState
    status: str
    detail: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AgentExecutionResult(BaseModel):
    run_id: str
    instrument: str
    timeframe: str
    final_state: AgentState
    decision: str
    requires_human_approval: bool
    proposed_demo_order: dict[str, Any] | None = None
    trace: list[AgentStepTrace] = Field(default_factory=list)


class AutonomousTradingAgent:
    """State-machine agent with least-privilege RBAC and mandatory human approval gate.

    Cannot bypass IndependentRiskAuthority and cannot execute live-money trades.
    """

    def __init__(
        self,
        layered_engine: EightLayerIntelligenceEngine,
        event_bus: EventBus,
        granted_permissions: frozenset[str] = ALLOWED_AGENT_PERMISSIONS,
    ) -> None:
        self.layered_engine = layered_engine
        self.event_bus = event_bus
        self.granted_permissions = granted_permissions

    def _require_permission(self, perm: str) -> None:
        if perm == "EXECUTE_LIVE":
            raise LiveTradingDisabledError()
        if perm not in self.granted_permissions:
            raise SecurityError(
                f"Agent lacks required least-privilege permission '{perm}'.",
                code="AGENT_PERMISSION_DENIED",
            )

    def run_workflow(
        self,
        instrument: str,
        timeframe: str = "H1",
        requested_action: str = "PROPOSE_DEMO_ORDER",
        account_equity: float = 10000.0,
    ) -> AgentExecutionResult:
        run_id = f"agt_{uuid.uuid4().hex[:14]}"
        trace: list[AgentStepTrace] = []

        # Step 1: PLAN & Permission Verification
        self._require_permission("READ_MARKET")
        self._require_permission("RUN_QUANT")
        self._require_permission(requested_action)
        trace.append(
            AgentStepTrace(
                state=AgentState.PLAN,
                status="ok",
                detail=f"Planned 8-layer inspection for {instrument.upper()} ({timeframe.upper()}).",
            )
        )

        # Step 2 & 3: INSPECT_MARKET + EVALUATE_LAYERS
        try:
            layered = self.layered_engine.analyze(
                instrument=instrument,
                timeframe=timeframe,
                account_equity=account_equity,
                use_cache=False,
            )
            trace.append(
                AgentStepTrace(
                    state=AgentState.INSPECT_MARKET,
                    status="ok",
                    detail=(
                        f"Fetched quote bid={layered.layer_1_market_data.bid}, ask={layered.layer_1_market_data.ask}."
                    ),
                )
            )
            trace.append(
                AgentStepTrace(
                    state=AgentState.EVALUATE_LAYERS,
                    status="ok",
                    detail=(
                        f"Regime={layered.layer_4_statistical_features.regime}, "
                        f"Hurst={layered.layer_4_statistical_features.hurst_exponent}, "
                        f"Decision={layered.layer_8_final_decision.direction.value}."
                    ),
                )
            )
        except Exception as exc:
            trace.append(AgentStepTrace(state=AgentState.HALTED, status="error", detail=f"Halted cleanly: {exc}"))
            return AgentExecutionResult(
                run_id=run_id,
                instrument=instrument.upper(),
                timeframe=timeframe.upper(),
                final_state=AgentState.HALTED,
                decision=TradeAction.NO_TRADE.value,
                requires_human_approval=False,
                trace=trace,
            )

        # Step 4: VERIFY_EVIDENCE (hallucination gate)
        ev_ok = bool(layered.hallucination_check.get("verified", False))
        trace.append(
            AgentStepTrace(
                state=AgentState.VERIFY_EVIDENCE,
                status="ok" if ev_ok else "degraded",
                detail=f"Hallucination evidence check verified={ev_ok}.",
            )
        )

        # Step 5: RISK_GATE
        self._require_permission("EVALUATE_RISK")
        risk_approved = bool(layered.layer_7_risk_precheck.get("approved", False))
        trace.append(
            AgentStepTrace(
                state=AgentState.RISK_GATE,
                status="approved" if risk_approved else "blocked",
                detail=f"IndependentRiskAuthority approved={risk_approved}.",
            )
        )

        # Step 6: Mandatory Human Approval Gate (never auto-executes)
        final_dir = layered.layer_8_final_decision.direction
        if risk_approved and final_dir in (TradeAction.BUY, TradeAction.SELL):
            proposal = {
                "instrument": instrument.upper(),
                "side": final_dir.value,
                "estimated_lots": layered.layer_8_final_decision.position_sizing_estimate.get("estimated_lots", 0.05),
                "stop_loss": layered.layer_8_final_decision.stop_loss,
                "take_profit": layered.layer_8_final_decision.take_profit_1,
                "mode": "DEMO_ONLY",
            }
            trace.append(
                AgentStepTrace(
                    state=AgentState.AWAIT_HUMAN_APPROVAL,
                    status="paused_for_human",
                    detail="Proposal ready; awaiting explicit human approval before demo order submission.",
                )
            )
            self.event_bus.publish(
                DomainEvent(
                    event_type="AGENT_AWAITING_HUMAN_APPROVAL",
                    payload={"run_id": run_id, "instrument": instrument.upper(), "side": final_dir.value},
                )
            )
            return AgentExecutionResult(
                run_id=run_id,
                instrument=instrument.upper(),
                timeframe=timeframe.upper(),
                final_state=AgentState.AWAIT_HUMAN_APPROVAL,
                decision=final_dir.value,
                requires_human_approval=True,
                proposed_demo_order=proposal,
                trace=trace,
            )

        trace.append(
            AgentStepTrace(
                state=AgentState.COMPLETE,
                status="ok",
                detail=f"Completed conservatively with {final_dir.value}; no order proposed.",
            )
        )
        return AgentExecutionResult(
            run_id=run_id,
            instrument=instrument.upper(),
            timeframe=timeframe.upper(),
            final_state=AgentState.COMPLETE,
            decision=final_dir.value,
            requires_human_approval=False,
            trace=trace,
        )
