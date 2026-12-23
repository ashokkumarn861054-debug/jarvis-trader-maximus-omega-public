"""Measured performance benchmarks for JARVIS TRADER — MAXIMUS OMEGA 2.1."""

from __future__ import annotations

import statistics
import tempfile
import time
from pathlib import Path

from core.configuration.settings import Settings
from core.events.bus import EventBus
from services.ai_gateway.gateway import AIGateway
from services.intelligence.engine import TradingIntelligenceEngine
from services.intelligence.layered_engine import EightLayerIntelligenceEngine
from services.market_data.service import MarketDataService
from services.ocr.extractor import ChartOCRExtractor
from services.quantitative.indicators import compute_indicators
from services.research.advanced_research import (
    optimize_forex_portfolio,
    run_monte_carlo_and_bootstrap,
)
from services.risk.authority import IndependentRiskAuthority
from services.vision.pipeline import VisionPipeline


def _bench(fn: object, runs: int = 20) -> tuple[float, float]:
    times: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()  # type: ignore[operator]
        times.append((time.perf_counter() - t0) * 1000.0)
    times.sort()
    p50 = statistics.median(times)
    p95 = times[int(0.95 * len(times)) - 1]
    return round(p50, 2), round(p95, 2)


def main() -> None:
    mkt = MarketDataService()
    candles = mkt.get_ohlcv("EURUSD", "H1", count=200)
    ind_p50, ind_p95 = _bench(lambda: compute_indicators(candles), runs=30)

    with tempfile.TemporaryDirectory() as td:
        cfg = Settings(env="test", storage_dir=Path(td))
        base = TradingIntelligenceEngine(
            VisionPipeline(cfg.storage_dir, cfg.encryption_key), ChartOCRExtractor(), mkt, AIGateway(cfg)
        )
        layered = EightLayerIntelligenceEngine(mkt, base, IndependentRiskAuthority(), EventBus())
        miss_p50, miss_p95 = _bench(lambda: layered.analyze("EURUSD", "H1", use_cache=False), runs=10)
        layered.analyze("EURUSD", "H1", use_cache=True)  # warm cache
        hit_p50, hit_p95 = _bench(lambda: layered.analyze("EURUSD", "H1", use_cache=True), runs=30)

    mc_p50, mc_p95 = _bench(
        lambda: run_monte_carlo_and_bootstrap([0.012, -0.008, 0.015, -0.006, 0.01, -0.004, 0.009], simulations=1000),
        runs=15,
    )
    series = {s: mkt.get_ohlcv(s, "H1", count=160) for s in ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD")}
    po_p50, po_p95 = _bench(lambda: optimize_forex_portfolio(series), runs=15)

    print(f"indicators_200_bars_ms: p50={ind_p50}, p95={ind_p95}")
    print(f"layered_8_stage_miss_ms: p50={miss_p50}, p95={miss_p95}")
    print(f"layered_8_stage_cache_hit_ms: p50={hit_p50}, p95={hit_p95}")
    print(f"monte_carlo_1000_paths_ms: p50={mc_p50}, p95={mc_p95}")
    print(f"portfolio_opt_4_pairs_ms: p50={po_p50}, p95={po_p95}")


if __name__ == "__main__":
    main()
