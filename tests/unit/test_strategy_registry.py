"""Unit and API tests for StrategyRegistry and multi-strategy comparison."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings
from services.market_data.service import MarketDataService
from services.research.strategy_registry import StrategyRegistry


def test_strategy_registry_and_api(tmp_path: Path) -> None:
    reg = StrategyRegistry()
    listed = reg.list_strategies()
    assert len(listed) == 3

    candles = MarketDataService().get_ohlcv("EURUSD", "H1", count=240)
    comp = reg.compare_all("EURUSD", "H1", candles)
    assert len(comp.entries) == 3
    assert comp.best_risk_adjusted_strategy in ("ema_crossover", "rsi_mean_reversion", "breakout_atr")

    cfg = Settings(env="test", database_url=f"sqlite:///{tmp_path / 'strat.db'}", storage_dir=tmp_path / "up")
    client = TestClient(create_app(cfg))
    tok = client.post(
        "/api/v1/auth/register", json={"email": "strat@example.com", "password": "StratPassword#40"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    assert len(client.get("/api/v1/strategies", headers=headers).json()) == 3
    api_comp = client.post(
        "/api/v1/strategies/compare", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"}
    )
    assert api_comp.status_code == 200
    assert len(api_comp.json()["entries"]) == 3
