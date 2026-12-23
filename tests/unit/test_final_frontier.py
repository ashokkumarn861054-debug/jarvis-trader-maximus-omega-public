"""Final frontier tests: stress scenarios, full BUY/SELL decision paths, agent approval gate & open unrealized PnL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings
from core.contracts.schemas import (
    DemoOrderRequest,
    MarketClass,
    MarketQuote,
    OHLCVCandle,
    OrderSide,
    TradeAction,
)
from core.events.bus import EventBus
from core.exceptions import InsufficientDataError
from services.agents.orchestrator import AgentState, AutonomousTradingAgent
from services.ai_gateway.gateway import AIGateway
from services.intelligence.engine import TradingIntelligenceEngine
from services.intelligence.layered_engine import EightLayerIntelligenceEngine
from services.market_data.service import MarketDataService
from services.ocr.extractor import ChartOCRExtractor
from services.research.stress_scenarios import run_portfolio_stress_scenarios
from services.risk.authority import IndependentRiskAuthority
from services.vision.pipeline import VisionPipeline


def _strong_trend_candles(bullish: bool = True, count: int = 120) -> list[OHLCVCandle]:
    """Construct clean zigzag trend with aligned EMA20/EMA50, MACD, and mid-band RSI (50-68 or 32-50)."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    price = 1.0500 if bullish else 1.2500
    out: list[OHLCVCandle] = []
    # 12-bar cycles with 7 trend bars + 5 pullback bars -> clean HH/HL or LH/LL with mid-band RSI
    for i in range(count):
        pos = i % 12
        if pos < 7:
            delta = 0.0007 if bullish else -0.0007
        else:
            delta = -0.0006 if bullish else 0.0006
        o = price
        c = o + delta
        h = max(o, c) + 0.0004
        low_v = min(o, c) - 0.0004
        out.append(
            OHLCVCandle(
                timestamp=start + timedelta(hours=i),
                open=round(o, 5),
                high=round(h, 5),
                low=round(low_v, 5),
                close=round(c, 5),
                volume=1200.0,
            )
        )
        price = c
    return out


def test_stress_scenarios_unit_and_api(tmp_path: Path) -> None:
    mkt = MarketDataService()
    candles = mkt.get_ohlcv("EURUSD", "H1", count=100)
    rep = run_portfolio_stress_scenarios("EURUSD", candles, position_lots=0.25, account_equity=10000.0)
    assert len(rep.scenarios) == 4
    assert rep.worst_case_drawdown_pct > 0.0

    with pytest.raises(InsufficientDataError):
        run_portfolio_stress_scenarios("EURUSD", candles[:10])
    with pytest.raises(InsufficientDataError):
        run_portfolio_stress_scenarios("EURUSD", candles, position_lots=0.0)

    cfg = Settings(env="test", database_url=f"sqlite:///{tmp_path / 'st.db'}", storage_dir=tmp_path / "up")
    client = TestClient(create_app(cfg))
    tok = client.post(
        "/api/v1/auth/register", json={"email": "st@example.com", "password": "StressPassword#42"}
    ).json()["access_token"]
    res = client.post(
        "/api/v1/research/stress-test",
        headers={"Authorization": f"Bearer {tok}"},
        json={"instrument": "EURUSD", "timeframe": "H1", "position_lots": 0.25, "account_equity": 10000.0},
    )
    assert res.status_code == 200 and len(res.json()["scenarios"]) == 4


def test_full_buy_sell_decision_and_agent_human_approval_gate(tmp_path: Path) -> None:
    cfg = Settings(env="test", storage_dir=tmp_path / "up")
    mkt = MarketDataService()
    eng = TradingIntelligenceEngine(
        VisionPipeline(cfg.storage_dir, cfg.encryption_key),
        ChartOCRExtractor(),
        mkt,
        AIGateway(cfg),
    )

    buy_candles = _strong_trend_candles(bullish=True, count=114)
    buy_rep = eng.generate_trade_report(instrument="EURUSD", timeframe="H1", candles=buy_candles)
    assert buy_rep.direction == TradeAction.BUY
    assert buy_rep.stop_loss is not None and buy_rep.take_profit_1 is not None
    assert buy_rep.risk_reward_ratio is not None and buy_rep.risk_reward_ratio > 1.0

    sell_candles = _strong_trend_candles(bullish=False, count=114)
    sell_rep = eng.generate_trade_report(instrument="EURUSD", timeframe="H1", candles=sell_candles)
    assert sell_rep.direction == TradeAction.SELL
    assert sell_rep.stop_loss is not None and sell_rep.take_profit_1 is not None

    # Drive agent all the way into AWAIT_HUMAN_APPROVAL state via aligned BUY candles
    class _BullMarketData(MarketDataService):
        def get_ohlcv(
            self, instrument: str, timeframe: str = "H1", count: int = 120, regime: str = "trend_up"
        ) -> list[OHLCVCandle]:
            return buy_candles

        def get_quote(self, instrument: str, require_fresh: bool = True) -> MarketQuote:
            last = buy_candles[-1].close
            return MarketQuote(
                instrument="EURUSD",
                market=MarketClass.FOREX,
                bid=round(last - 0.00005, 5),
                ask=round(last + 0.00005, 5),
                spread=0.00010,
                timestamp=datetime.now(UTC),
                provider="test_bull_feed",
            )

    bmkt = _BullMarketData()
    bus = EventBus()
    layered = EightLayerIntelligenceEngine(bmkt, eng, IndependentRiskAuthority(), bus)
    agent = AutonomousTradingAgent(layered, bus)
    run = agent.run_workflow("EURUSD", "H1")
    assert run.final_state == AgentState.AWAIT_HUMAN_APPROVAL
    assert run.requires_human_approval is True
    assert run.proposed_demo_order is not None and run.proposed_demo_order["mode"] == "DEMO_ONLY"


def test_open_positions_unrealized_pnl_both_sides(tmp_path: Path) -> None:
    cfg = Settings(env="test", database_url=f"sqlite:///{tmp_path / 'upnl.db'}", storage_dir=tmp_path / "up")
    app = create_app(cfg)
    eng = app.state.container.demo_execution
    with app.state.container.db.session() as db:
        q = app.state.container.market_data.get_quote("EURUSD")
        eng.submit_order(
            db,
            "u_pnl",
            DemoOrderRequest(
                instrument="EURUSD",
                side=OrderSide.BUY,
                quantity_lots=0.1,
                stop_loss=round(q.ask - 0.0020, 5),
                idempotency_key="upnl_buy_1",
            ),
        )
        eng.submit_order(
            db,
            "u_pnl",
            DemoOrderRequest(
                instrument="EURUSD",
                side=OrderSide.SELL,
                quantity_lots=0.1,
                stop_loss=round(q.bid + 0.0020, 5),
                idempotency_key="upnl_sell_1",
            ),
        )
        summary = eng.portfolio_summary(db, "u_pnl")
        assert summary["open_positions_count"] == 2
        assert isinstance(summary["unrealized_pnl"], float)
