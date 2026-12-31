"""Send many requests at once and report throughput, delays, errors, and memory.

The prices are simulated and the requests stay inside this process, so the figures describe the application on
this machine, not a network or a price source.

    python scripts/stress_test.py                  # 600 requests from 16 callers
    python scripts/stress_test.py 2000 32
"""

from __future__ import annotations

import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from apps.api.main import create_app  # noqa: E402
from scripts.benchmark import PASSWORD, settings_for  # noqa: E402

PATHS = (
    "/markets/quote/EURUSD",
    "/markets/ohlcv/EURUSD?count=300",
    "/analysis/technical/EURUSD?count=300",
    "/demo/account",
    "/demo/orders",
    "/risk/dashboard",
)


def peak_memory() -> str:
    """The most memory this process has used. Python cannot say on Windows."""
    if sys.platform == "win32":
        return "unknown"
    import resource

    # Kilobytes on Linux, bytes on macOS.
    unit = 1024.0**2 if sys.platform == "darwin" else 1024.0
    return f"{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / unit:.0f}"


def main(argv: list[str]) -> int:
    total = int(argv[0]) if argv else 600
    callers = int(argv[1]) if len(argv) > 1 else 16
    with tempfile.TemporaryDirectory() as folder, TestClient(create_app(settings_for(Path(folder)))) as client:
        made = client.post("/api/v1/auth/register", json={"email": "stress@example.test", "password": PASSWORD})
        headers = {"Authorization": f"Bearer {made.json()['access_token']}"}
        order = {"instrument": "EURUSD", "side": "BUY", "order_type": "MARKET", "quantity_lots": 0.01,
                 "stop_loss": 0.9}  # fmt: skip

        def one(number: int) -> tuple[int, float]:
            started = time.perf_counter()
            if number % 20 == 0:
                body = {**order, "idempotency_key": f"stress-order-{number:06d}"}
                status = client.post("/api/v1/demo/orders", json=body, headers=headers).status_code
            else:
                status = client.get(f"/api/v1{PATHS[number % len(PATHS)]}", headers=headers).status_code
            return status, (time.perf_counter() - started) * 1000.0

        began = time.perf_counter()
        with ThreadPoolExecutor(max_workers=callers) as pool:
            results = list(pool.map(one, range(total)))
        seconds = time.perf_counter() - began
        audit = client.get("/api/v1/audit/verify", headers=headers).json()

    delays = sorted(ms for _, ms in results)
    # A refused order (the risk limits are reached on purpose) is a correct answer; a server error is not.
    failures = sorted({status for status, _ in results if status >= 500})
    refused = sum(1 for status, _ in results if 400 <= status < 500)
    print(
        f"requests={total} callers={callers} per_second={total / seconds:.0f} "
        f"median_ms={statistics.median(delays):.1f} p95_ms={delays[int(0.95 * len(delays)) - 1]:.1f} "
        f"p99_ms={delays[int(0.99 * len(delays)) - 1]:.1f} refused={refused} server_errors={failures or 'none'} "
        f"peak_memory_mb={peak_memory()} audit_chain_valid={audit['audit_chain_valid']}"
    )
    return 1 if failures or not audit["audit_chain_valid"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
