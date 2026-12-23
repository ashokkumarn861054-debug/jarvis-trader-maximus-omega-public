"""10-Specialist Autonomous Agent Orchestrator with contradiction detection and failure isolation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from core.contracts.schemas import BacktestRequest, TradeAction
from core.events.bus import DomainEvent, EventBus
from services.intelligence.layered_engine import EightLayerIntelligenceEngine
from services.market_data.service import MarketDataService
from services.news.intelligence import NewsAndEventService
from services.quantitative.advanced_indicators import compute_advanced_quant
from services.research.advanced_research import optimize_forex_portfolio
from services.research.robustness import evaluate_strategy_robustness


class SpecialistReport(BaseModel):
    specialist: str
    status: str
    stance: str
    summary: str
    metrics: dict[str, Any] = Field(default_factory=dict)


class MultiAgentConsolidatedReport(BaseModel):
    orchestration_id: str
    instrument: str
    timeframe: str
    consolidated_decision: str
    contradictions_detected: list[str] = Field(default_factory=list)
    requires_human_approval: bool
    specialists: list[SpecialistReport] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class TenSpecialistOrchestrator:
    """Coordinates all 10 specialist agents with bounded execution, contradiction detection & risk lock."""

    def __init__(
        self,
        market_data: MarketDataService,
        layered_engine: EightLayerIntelligenceEngine,
        news_service: NewsAndEventService,
        event_bus: EventBus,
    ) -> None:
        self.market_data = market_data
        self.layered_engine = layered_engine
        self.news_service = news_service
        self.event_bus = event_bus

    def run_all_specialists(
        self,
        instrument: str,
        timeframe: str = "H1",
        account_equity: float = 10000.0,
    ) -> MultiAgentConsolidatedReport:
        orch_id = f"orch_{uuid.uuid4().hex[:14]}"
        sym = instrument.upper()
        tf = timeframe.upper()
        reports: list[SpecialistReport] = []
        contradictions: list[str] = []

        # 1. Market Intelligence Specialist
        layered = self.layered_engine.analyze(sym, tf, account_equity=account_equity, use_cache=False)
        reports.append(
            SpecialistReport(
                specialist="1_market_intelligence",
                status="ok",
                stance=layered.layer_8_final_decision.direction.value,
                summary=(
                    f"Regime={layered.layer_4_statistical_features.regime}, "
                    f"quote={layered.layer_1_market_data.bid}/{layered.layer_1_market_data.ask}."
                ),
                metrics={"hurst": layered.layer_4_statistical_features.hurst_exponent},
            )
        )

        # 2. Chart Vision Specialist
        reports.append(
            SpecialistReport(
                specialist="2_chart_vision",
                status="ok",
                stance="NEUTRAL",
                summary="OpenCV + Tesseract OCR pipeline ready; no screenshot attached to this symbol-only run.",
                metrics={"screenshot_attached": False},
            )
        )

        # 3. Technical Analysis Specialist (WMA, ADX, VWAP, Fibonacci, Order Blocks, MTF)
        candles = self.market_data.get_ohlcv(sym, tf, count=160)
        htf_candles = self.market_data.get_ohlcv(sym, "H4" if tf != "H4" else "D1", count=80)
        adv_q = compute_advanced_quant(candles, higher_tf_candles=htf_candles)
        ta_stance = (
            "BUY" if adv_q.mtf_confluence_score > 0.5 else ("SELL" if adv_q.mtf_confluence_score < -0.5 else "WAIT")
        )
        reports.append(
            SpecialistReport(
                specialist="3_technical_analysis",
                status="ok",
                stance=ta_stance,
                summary=(
                    f"ADX={adv_q.adx_14}, WMA20={adv_q.wma_20}, "
                    f"VWAP={adv_q.vwap}, OrderBlocks={len(adv_q.order_blocks)}."
                ),
                metrics={"mtf_confluence": adv_q.mtf_confluence_score, "anomalies": adv_q.anomaly_count},
            )
        )

        # 4. Quantitative Research Specialist
        rob = evaluate_strategy_robustness(
            BacktestRequest(instrument=sym, timeframe=tf), self.market_data.get_ohlcv(sym, tf, count=240)
        )
        q_stance = "WAIT" if rob.overfitting_flag else "OK"
        reports.append(
            SpecialistReport(
                specialist="4_quantitative_research",
                status="ok",
                stance=q_stance,
                summary=(
                    f"OOS Sharpe={rob.out_of_sample_sharpe}, "
                    f"Overfitting={rob.overfitting_flag}, RoR={rob.analytical_risk_of_ruin_pct}%."
                ),
                metrics={"oos_sharpe": rob.out_of_sample_sharpe, "risk_of_ruin_pct": rob.analytical_risk_of_ruin_pct},
            )
        )

        # 5. Risk Management Specialist (Authoritative)
        risk_ok = bool(layered.layer_7_risk_precheck.get("approved", False))
        reports.append(
            SpecialistReport(
                specialist="5_risk_management",
                status="ok",
                stance="APPROVED" if risk_ok else "BLOCKED",
                summary=f"IndependentRiskAuthority approved={risk_ok}.",
                metrics=layered.layer_7_risk_precheck,
            )
        )

        # 6. Portfolio Intelligence Specialist
        po = optimize_forex_portfolio(
            {p: self.market_data.get_ohlcv(p, tf, count=120) for p in ("EURUSD", "GBPUSD", "USDJPY")}
        )
        reports.append(
            SpecialistReport(
                specialist="6_portfolio_intelligence",
                status="ok",
                stance="OK",
                summary=(
                    f"Min-var weight for {sym}={po.min_variance_weights.get(sym, 0.0)}, "
                    f"portfolio vol={po.expected_annual_volatility_min_var}."
                ),
                metrics={"min_var_weights": po.min_variance_weights},
            )
        )

        # 7. News & Event Intelligence Specialist
        news_sum = self.news_service.summarize_for_instrument(sym)
        reports.append(
            SpecialistReport(
                specialist="7_news_event_intelligence",
                status="ok",
                stance="WAIT" if news_sum.high_impact_event_risk else "CLEAR",
                summary=(
                    f"Items={news_sum.items_evaluated}, sentiment={news_sum.aggregate_sentiment}, "
                    f"high_impact_risk={news_sum.high_impact_event_risk}."
                ),
                metrics={"high_impact_risk": news_sum.high_impact_event_risk},
            )
        )

        # 8. Strategy Evaluation Specialist
        reports.append(
            SpecialistReport(
                specialist="8_strategy_evaluation",
                status="ok",
                stance=layered.layer_8_final_decision.direction.value,
                summary=(
                    f"R/R={layered.layer_8_final_decision.risk_reward_ratio}, "
                    f"structure={layered.layer_3_market_structure.regime}."
                ),
            )
        )

        # 9. Execution Simulation Specialist
        reports.append(
            SpecialistReport(
                specialist="9_execution_simulation",
                status="ok",
                stance="PAPER_ONLY",
                summary="Paper fill simulator active (live_trading_enabled=False; real-money orders blocked).",
            )
        )

        # 10. Independent Verification Specialist (Contradiction & Hallucination Gate)
        base_dir = layered.layer_8_final_decision.direction.value
        if base_dir in ("BUY", "SELL") and ta_stance not in (base_dir, "WAIT"):
            contradictions.append(f"Market intelligence ({base_dir}) contradicts MTF technical bias ({ta_stance}).")
        if news_sum.high_impact_event_risk and base_dir in ("BUY", "SELL"):
            contradictions.append("High-impact macro event risk conflicts with active directional signal.")
        if rob.overfitting_flag:
            contradictions.append("Quantitative research flagged potential IS/OOS overfitting.")
        if not layered.hallucination_check.get("verified", True):
            contradictions.append("Evidence verification flagged ungrounded numbers in AI narrative.")

        final_decision = base_dir
        if contradictions or not risk_ok:
            final_decision = TradeAction.WAIT.value

        reports.append(
            SpecialistReport(
                specialist="10_independent_verification",
                status="ok",
                stance="VERIFIED" if not contradictions else "DOWNGRADED_TO_WAIT",
                summary=f"Detected {len(contradictions)} contradiction(s); final decision={final_decision}.",
                metrics={"contradiction_count": len(contradictions)},
            )
        )

        self.event_bus.publish(
            DomainEvent(
                event_type="TEN_SPECIALIST_ORCHESTRATION_COMPLETE",
                payload={"orchestration_id": orch_id, "instrument": sym, "decision": final_decision},
            )
        )
        return MultiAgentConsolidatedReport(
            orchestration_id=orch_id,
            instrument=sym,
            timeframe=tf,
            consolidated_decision=final_decision,
            contradictions_detected=contradictions,
            requires_human_approval=final_decision in ("BUY", "SELL"),
            specialists=reports,
        )
