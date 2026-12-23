"""8-Layer Market Intelligence Engine (Layers 1 through 8 with evidence verification)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from core.contracts.schemas import (
    DemoOrderRequest,
    IndicatorSnapshot,
    MarketQuote,
    MarketStructureResult,
    OrderSide,
    TradeAction,
    TradeDecisionReport,
)
from core.events.bus import DomainEvent, EventBus
from services.ai_gateway.advanced import (
    CapabilityAwareMoERouter,
    ModelCapabilityProfile,
    SemanticCache,
    TradingPlaybookRAG,
    verify_narrative_evidence,
)
from services.intelligence.engine import TradingIntelligenceEngine
from services.market_data.service import MarketDataService
from services.market_structure.analyzer import analyze_market_structure
from services.quantitative.indicators import compute_indicators
from services.quantitative.statistical import (
    StatisticalFeatureSnapshot,
    compute_statistical_features,
)
from services.risk.authority import IndependentRiskAuthority


class LayeredIntelligenceReport(BaseModel):
    """Explicit 8-layer traceable market intelligence output."""

    instrument: str
    timeframe: str
    generated_at: datetime
    cache_hit: bool = False
    layer_1_market_data: MarketQuote
    layer_2_indicators: IndicatorSnapshot
    layer_3_market_structure: MarketStructureResult
    layer_4_statistical_features: StatisticalFeatureSnapshot
    layer_5_regime_classification: dict[str, str]
    layer_6_ai_context: dict[str, Any]
    layer_7_risk_precheck: dict[str, Any]
    layer_8_final_decision: TradeDecisionReport
    hallucination_check: dict[str, Any] = Field(default_factory=dict)


class EightLayerIntelligenceEngine:
    """Executes all 8 intelligence layers with RAG, semantic caching, and hallucination gating."""

    def __init__(
        self,
        market_data: MarketDataService,
        base_engine: TradingIntelligenceEngine,
        risk_authority: IndependentRiskAuthority,
        event_bus: EventBus,
    ) -> None:
        self.market_data = market_data
        self.base_engine = base_engine
        self.risk_authority = risk_authority
        self.event_bus = event_bus
        self.cache = SemanticCache(similarity_threshold=0.98, ttl_seconds=120)
        self.rag = TradingPlaybookRAG()
        self.moe_router = CapabilityAwareMoERouter(
            [
                ModelCapabilityProfile(
                    provider="deterministic_local",
                    model="jarvis-rule-synthesizer-v2",
                    modalities=frozenset({"text_reasoning", "structured_extraction"}),
                    max_context_tokens=16000,
                    cost_per_1k_tokens=0.0,
                    configured=True,
                ),
                ModelCapabilityProfile(
                    provider="openai",
                    model="gpt-4o-mini",
                    modalities=frozenset({"text_reasoning", "multimodal_vision", "structured_extraction"}),
                    max_context_tokens=128000,
                    cost_per_1k_tokens=0.00015,
                    configured=bool(base_engine.ai_gateway.settings.openai_api_key),
                ),
                ModelCapabilityProfile(
                    provider="gemini",
                    model="gemini-2.5-pro",
                    modalities=frozenset({"text_reasoning", "multimodal_vision", "structured_extraction"}),
                    max_context_tokens=1000000,
                    cost_per_1k_tokens=0.00125,
                    configured=bool(base_engine.ai_gateway.settings.gemini_api_key),
                ),
            ]
        )

    def analyze(
        self,
        instrument: str,
        timeframe: str = "H1",
        regime_hint: str = "trend_up",
        account_equity: float = 10000.0,
        use_cache: bool = True,
    ) -> LayeredIntelligenceReport:
        sym = instrument.upper()
        tf = timeframe.upper()
        cache_key = f"layered:{sym}:{tf}:{regime_hint}:{round(account_equity, 0)}"

        if use_cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                rep = LayeredIntelligenceReport.model_validate(cached)
                rep.cache_hit = True
                return rep

        # Layer 1: Raw market data & freshness check
        quote = self.market_data.get_quote(sym, require_fresh=True)
        candles = self.market_data.get_ohlcv(sym, timeframe=tf, count=160, regime=regime_hint)

        # Layer 2: Technical indicators & price action
        indicators = compute_indicators(candles)

        # Layer 3: Market structure & liquidity
        structure = analyze_market_structure(candles)

        # Layer 4 & 5: Statistical features, volatility modeling, Hurst & regime classification
        stat_features = compute_statistical_features(candles)
        regime_layer: dict[str, str] = {
            "regime": stat_features.regime,
            "volatility_state": stat_features.volatility_state,
            "structure_regime": structure.regime,
        }

        # Layer 6: MoE routing + Playbook RAG + base 23-field report synthesis
        expert = self.moe_router.select_expert("text_reasoning", prefer_low_cost=True)
        rag_hits = self.rag.retrieve(
            f"{stat_features.regime} {stat_features.volatility_state} stop loss risk {structure.regime}",
            top_k=2,
        )
        final_report = self.base_engine.generate_trade_report(
            instrument=sym,
            timeframe=tf,
            candles=candles,
            account_balance=account_equity,
        )

        # Hallucination / Evidence Verification Gate on AI narrative
        grounded_vals = [
            v
            for v in (
                quote.bid,
                quote.ask,
                indicators.last_close,
                indicators.ema_20,
                indicators.ema_50,
                indicators.rsi_14,
                indicators.atr_14,
                final_report.stop_loss,
                final_report.take_profit_1,
                final_report.take_profit_2,
            )
            if v is not None
        ]
        ai_text = " ".join(
            ev.statement for ev in final_report.supporting_observations if ev.category.value == "ai_interpretation"
        )
        hallucination_check = verify_narrative_evidence(ai_text, grounded_vals)
        if not hallucination_check["verified"]:
            final_report.direction = TradeAction.WAIT
            final_report.invalidation_conditions.append(
                "AI narrative contained ungrounded numerical figures; downgraded to WAIT."
            )

        # Layer 7: Independent Risk Authority Pre-Check
        risk_precheck: dict[str, Any]
        if final_report.direction in (TradeAction.BUY, TradeAction.SELL) and final_report.stop_loss:
            lots = float(final_report.position_sizing_estimate.get("estimated_lots", 0.05))
            side = OrderSide.BUY if final_report.direction == TradeAction.BUY else OrderSide.SELL
            probe = DemoOrderRequest(
                instrument=sym,
                side=side,
                quantity_lots=lots,
                stop_loss=final_report.stop_loss,
                take_profit=final_report.take_profit_1,
                idempotency_key=f"precheck_{final_report.analysis_id}",
            )
            rd = self.risk_authority.evaluate_order(
                probe,
                quote,
                account_equity=account_equity,
                daily_realized_pnl=0.0,
                open_positions_count=0,
                current_exposure_lots=0.0,
                emergency_stop_active=False,
                is_duplicate_key=False,
            )
            risk_precheck = rd.model_dump(mode="json")
            if not rd.approved:
                final_report.direction = TradeAction.WAIT
        else:
            risk_precheck = {
                "approved": False,
                "reasons": [f"No actionable direction ({final_report.direction.value})."],
            }

        # Layer 8: Assemble & publish event
        report = LayeredIntelligenceReport(
            instrument=sym,
            timeframe=tf,
            generated_at=datetime.now(UTC),
            cache_hit=False,
            layer_1_market_data=quote,
            layer_2_indicators=indicators,
            layer_3_market_structure=structure,
            layer_4_statistical_features=stat_features,
            layer_5_regime_classification=regime_layer,
            layer_6_ai_context={
                "selected_expert": f"{expert.provider}:{expert.model}",
                "rag_playbooks": rag_hits,
                "cache_stats": {"hits": self.cache.hits, "misses": self.cache.misses},
            },
            layer_7_risk_precheck=risk_precheck,
            layer_8_final_decision=final_report,
            hallucination_check=hallucination_check,
        )

        if use_cache:
            self.cache.put(cache_key, report.model_dump(mode="json"))

        self.event_bus.publish(
            DomainEvent(
                event_type="LAYERED_INTELLIGENCE_COMPLETED",
                payload={"instrument": sym, "timeframe": tf, "direction": final_report.direction.value},
            )
        )
        return report
