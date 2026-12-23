"""Fault injection, chaos, agent RBAC, hallucination gate, and v2.1 API tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.contracts.schemas import MarketClass, MarketQuote
from core.events.bus import DomainEvent, EventBus
from core.exceptions import LiveTradingDisabledError, SecurityError
from services.agents.orchestrator import AgentState, AutonomousTradingAgent
from services.ai_gateway.advanced import CalibrationTracker, verify_narrative_evidence
from services.ai_gateway.gateway import AIGateway
from services.intelligence.engine import TradingIntelligenceEngine
from services.intelligence.layered_engine import EightLayerIntelligenceEngine
from services.market_data.service import MarketDataService
from services.ocr.extractor import ChartOCRExtractor
from services.risk.authority import IndependentRiskAuthority
from services.vision.pipeline import VisionPipeline


def test_event_bus_fault_isolation() -> None:
    bus = EventBus()
    received: list[str] = []

    def bad_handler(_evt: DomainEvent) -> None:
        raise RuntimeError("Simulated downstream subscriber crash")

    def good_handler(evt: DomainEvent) -> None:
        received.append(evt.event_type)

    bus.subscribe("TEST_EVENT", bad_handler)
    bus.subscribe("TEST_EVENT", good_handler)
    delivered = bus.publish(DomainEvent(event_type="TEST_EVENT", payload={"k": 1}))
    assert delivered == 1
    assert bus.handler_errors == 1
    assert received == ["TEST_EVENT"]


def test_hallucination_detector_catches_fabricated_price_and_calibration() -> None:
    res = verify_narrative_evidence(
        "Price broke above 1.99999 with target 2.50000.",
        grounded_numbers=[1.0850, 1.0870, 1.0820],
    )
    assert res["verified"] is False
    assert 1.99999 in res["ungrounded_numbers"]

    cal = CalibrationTracker()
    cal.record_outcome(0.8, 1)
    cal.record_outcome(0.2, 0)
    assert cal.brier_score() == 0.04


def test_agent_least_privilege_and_stale_data_chaos(tmp_path: Path) -> None:
    cfg = Settings(env="test", storage_dir=tmp_path / "up")
    mkt = MarketDataService(stale_threshold_seconds=60)
    bus = EventBus()
    base = TradingIntelligenceEngine(
        VisionPipeline(cfg.storage_dir, cfg.encryption_key), ChartOCRExtractor(), mkt, AIGateway(cfg)
    )
    layered = EightLayerIntelligenceEngine(mkt, base, IndependentRiskAuthority(), bus)

    # 1. Live execution permission is permanently forbidden
    agent = AutonomousTradingAgent(layered, bus)
    with pytest.raises(LiveTradingDisabledError):
        agent.run_workflow("EURUSD", requested_action="EXECUTE_LIVE")

    # 2. Restricted agent denied ungranted permission
    readonly_agent = AutonomousTradingAgent(layered, bus, granted_permissions=frozenset({"READ_MARKET"}))
    with pytest.raises(SecurityError):
        readonly_agent.run_workflow("EURUSD", requested_action="PROPOSE_DEMO_ORDER")

    # 3. Stale quote fault injection -> agent halts cleanly instead of trading
    mkt.inject_quote_for_testing(
        MarketQuote(
            instrument="EURUSD",
            market=MarketClass.FOREX,
            bid=1.085,
            ask=1.0851,
            spread=0.0001,
            timestamp=datetime.now(UTC) - timedelta(seconds=900),
            provider="fault_injected_stale",
        )
    )
    halted = agent.run_workflow("EURUSD")
    assert halted.final_state == AgentState.HALTED
    assert halted.decision == "NO TRADE"


def test_v21_endpoints_layered_montecarlo_portfolio_agent_sbom_ws(tmp_path: Path) -> None:
    cfg = Settings(
        env="test",
        database_url=f"sqlite:///{tmp_path / 'v21.db'}",
        storage_dir=tmp_path / "uploads",
        rate_limit_per_minute=500,
    )
    client = TestClient(create_app(cfg))
    reg = client.post("/api/v1/auth/register", json={"email": "elite@example.com", "password": "ElitePassword#2026"})
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    # 8-layer intelligence (miss then semantic cache hit)
    l1 = client.post("/api/v1/intelligence/layered", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"})
    assert l1.status_code == 200
    assert l1.json()["cache_hit"] is False
    assert "x-trace-id" in l1.headers

    l2 = client.post("/api/v1/intelligence/layered", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"})
    assert l2.status_code == 200
    assert l2.json()["cache_hit"] is True

    # Monte Carlo + Bootstrap CI
    mc = client.post(
        "/api/v1/research/monte-carlo",
        headers=headers,
        json={"trade_returns_pct": [0.012, -0.008, 0.015, -0.005, 0.011, 0.009, -0.01], "simulations": 500},
    )
    assert mc.status_code == 200
    assert mc.json()["simulations"] == 500

    # Portfolio Optimization
    po = client.post(
        "/api/v1/research/portfolio-optimize",
        headers=headers,
        json={"instruments": ["EURUSD", "GBPUSD", "USDJPY"]},
    )
    assert po.status_code == 200
    assert abs(sum(po.json()["min_variance_weights"].values()) - 1.0) < 0.01

    # Agent state machine
    ag = client.post("/api/v1/agent/run", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"})
    assert ag.status_code == 200
    assert ag.json()["final_state"] in ("AWAIT_HUMAN_APPROVAL", "COMPLETE")

    # Metrics & SBOM
    met = client.get("/api/v1/metrics")
    assert met.status_code == 200 and "jarvis_live_trading_enabled 0" in met.text
    sbom = client.get("/api/v1/security/sbom", headers=headers)
    assert sbom.status_code == 200 and sbom.json()["componentCount"] > 5

    # WebSocket quote stream
    with client.websocket_connect("/api/v1/ws/stream/EURUSD") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "quote"
        assert msg["data"]["instrument"] == "EURUSD"
