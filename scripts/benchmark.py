"""Measure how long the main operations take on this machine.

The prices are simulated, so nothing depends on a network. Requests go through the whole application in this
process, so the times leave out the network and include everything else. Caches are cleared before each run.

    python scripts/benchmark.py            # print a table
    python scripts/benchmark.py out.json   # also write the figures to a file
"""

from __future__ import annotations

import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from apps.api.main import create_app  # noqa: E402
from core.configuration.settings import Settings  # noqa: E402

# For a throwaway local account.
PASSWORD = "correct horse battery"  # noqa: S105  # nosec B105


def settings_for(folder: Path) -> Settings:
    return Settings(
        env="test",
        database_url=f"sqlite:///{folder.as_posix()}/bench.db",
        data_dir=folder,
        storage_dir=folder / "uploads",
        market_data_providers=("stored",),
        simulation_enabled=True,
        rate_limit_per_minute=1_000_000,
        worker_enabled=False,
        log_level="CRITICAL",
    )


def operations(client: TestClient, headers: dict[str, str]) -> list[tuple[str, int, Callable[[], Any]]]:
    def checked(path: str, answer: Any) -> Any:
        if answer.status_code != 200:
            raise RuntimeError(f"{path}: {answer.status_code} {answer.text[:200]}")
        return answer

    def get(path: str) -> Any:
        return checked(path, client.get(f"/api/v1{path}", headers=headers))

    def post(path: str, body: dict[str, Any]) -> Any:
        return checked(path, client.post(f"/api/v1{path}", json=body, headers=headers))

    agents = ["trend", "momentum", "volatility", "support_resistance", "statistical_analysis"]
    order = {"instrument": "EURUSD", "side": "BUY", "order_type": "MARKET", "quantity_lots": 0.01, "stop_loss": 0.9,
             "idempotency_key": "benchmark-preview"}  # fmt: skip
    return [
        ("price quote", 30, lambda: get("/markets/quote/EURUSD")),
        ("technical analysis, 500 bars", 15, lambda: get("/analysis/technical/EURUSD?count=500")),
        ("order preview with risk checks", 15, lambda: post("/demo/orders/preview", order)),
        ("five agents", 8, lambda: post("/agents/run", {"agents": agents, "instrument": "EURUSD", "simulated": True})),
        ("assistant answer", 5, lambda: post("/assistant/ask", {"question": "What is the trend of EURUSD?",
                                                                "simulated": True})),
        ("back-test, 1,500 bars", 3, lambda: post("/research/backtest", {"instrument": "EURUSD", "simulated": True})),
        ("price range, 10,000 paths", 5, lambda: post("/research/price-range", {"instrument": "EURUSD",
                                                                               "paths": 10_000})),
        ("weights for four instruments", 5, lambda: post("/research/portfolio-optimize", {
            "instruments": ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD"]})),
    ]  # fmt: skip


def main(argv: list[str]) -> int:
    results: dict[str, dict[str, float]] = {}
    with tempfile.TemporaryDirectory() as folder:
        app = create_app(settings_for(Path(folder)))
        with TestClient(app) as client:
            made = client.post("/api/v1/auth/register", json={"email": "bench@example.test", "password": PASSWORD})
            headers = {"Authorization": f"Bearer {made.json()['access_token']}"}
            for name, runs, run in operations(client, headers):
                times = []
                for _ in range(runs):
                    app.state.container.market_data.clear_cache()
                    started = time.perf_counter()
                    run()
                    times.append((time.perf_counter() - started) * 1000.0)
                times.sort()
                results[name] = {
                    "runs": runs,
                    "median_ms": round(statistics.median(times), 1),
                    "slowest_ms": round(times[-1], 1),
                }
    machine = {"python": platform.python_version(), "cpus": os.cpu_count(), "system": platform.system()}
    print(f"machine: {machine}")
    for name, row in results.items():
        print(f"{name:34} median {row['median_ms']:>9.1f} ms   slowest {row['slowest_ms']:>9.1f} ms   ({row['runs']})")
    if argv:
        Path(argv[0]).write_text(json.dumps({"machine": machine, "results": results}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
