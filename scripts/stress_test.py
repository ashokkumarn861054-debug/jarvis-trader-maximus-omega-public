"""Concurrency load & memory stress test for JARVIS TRADER — MAXIMUS OMEGA 3.4.0."""

from __future__ import annotations

import statistics
import tempfile
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from apps.api.main import create_app
from core.configuration.settings import Settings


def main() -> None:
    tracemalloc.start()
    with tempfile.TemporaryDirectory() as td:
        cfg = Settings(
            env="test",
            database_url=f"sqlite:///{Path(td) / 'stress.db'}",
            storage_dir=Path(td) / "uploads",
            rate_limit_per_minute=2000,
        )
        client = TestClient(create_app(cfg))
        tok = client.post(
            "/api/v1/auth/register",
            json={"email": "stress@example.com", "password": "StressPassword#34"},
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # Warm-up
        client.get("/api/v1/markets/quote/EURUSD")
        client.post("/api/v1/intelligence/layered", headers=headers, json={"instrument": "EURUSD", "timeframe": "H1"})

        def _hit(_i: int) -> tuple[int, float]:
            t0 = time.perf_counter()
            r = client.post(
                "/api/v1/intelligence/layered",
                headers=headers,
                json={"instrument": "EURUSD", "timeframe": "H1"},
            )
            return r.status_code, (time.perf_counter() - t0) * 1000.0

        t_start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(_hit, range(50)))
        total_s = time.perf_counter() - t_start

        codes = [c for c, _ in results]
        lats = sorted(ms for _, ms in results)
        assert all(c == 200 for c in codes), f"Non-200 status codes: {set(codes)}"
        _, peak_mem = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        p50 = round(statistics.median(lats), 2)
        p95 = round(lats[int(0.95 * len(lats)) - 1], 2)
        p99 = round(lats[int(0.99 * len(lats)) - 1], 2)
        rps = round(len(results) / max(total_s, 1e-6), 1)
        print(
            f"STRESS_TEST_PASS requests=50 workers=8 throughput_rps={rps} "
            f"p50_ms={p50} p95_ms={p95} p99_ms={p99} peak_mem_mb={peak_mem / (1024 * 1024):.2f}"
        )


if __name__ == "__main__":
    main()
