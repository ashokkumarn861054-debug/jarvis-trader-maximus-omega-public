"""Measure what the application needs on this computer: time to start, memory, and speed while it works hard.

It starts the real server as its own process on a free port, with an empty data folder and simulated prices, so nothing
depends on a network and your own data is not touched. It takes about two minutes.

    python scripts/measure_pc.py                 # this computer as it is
    python scripts/measure_pc.py --cores 2       # as if it had two processor cores
    python scripts/measure_pc.py --json out.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import statistics
import subprocess  # nosec B404
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.benchmark import PASSWORD, operations  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def use_cores(count: int) -> None:
    """Keep this program, and what it starts, on the first few processor cores."""
    if sys.platform == "win32":
        import ctypes

        kernel: Any = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetProcessAffinityMask(ctypes.c_void_p(kernel.GetCurrentProcess()), ctypes.c_size_t((1 << count) - 1))
    else:
        os.sched_setaffinity(0, set(sorted(os.sched_getaffinity(0))[:count]))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Server:
    """The application as ``python -m apps.api`` runs it."""

    def __init__(self, folder: Path) -> None:
        port = free_port()
        environment = {k: v for k, v in os.environ.items() if not k.startswith(("APEX_", "JARVIS_"))}
        environment |= {
            "APEX_ENV_FILE": str(folder / "none.env"), "APEX_DATA_DIR": str(folder / "data"), "APEX_PORT": str(port),
            "APEX_MARKET_DATA_PROVIDERS": "stored", "APEX_SIMULATION_ENABLED": "true", "APEX_NEWS_SOURCES": "false",
            "APEX_RATE_LIMIT_PER_MINUTE": "1000000", "APEX_LOG_LEVEL": "ERROR", "PYTHONUTF8": "1",
        }  # fmt: skip
        (folder / "none.env").write_text("", encoding="utf-8")
        started = time.perf_counter()
        # Fixed arguments, no shell.
        self.process = subprocess.Popen(  # noqa: S603  # nosec B603
            [sys.executable, "-m", "apps.api"], cwd=ROOT, env=environment,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=300.0, trust_env=False)
        while True:
            try:
                if self.client.get("/api/v1/ready").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if self.process.poll() is not None or time.perf_counter() - started > 240:
                raise SystemExit("The server did not start.")
            time.sleep(0.05)
        self.seconds_to_start = time.perf_counter() - started
        made = self.client.post("/api/v1/auth/register", json={"email": "pc@example.test", "password": PASSWORD})
        self.headers = {"Authorization": f"Bearer {made.json()['access_token']}"}

    def computer(self) -> dict[str, Any]:
        answer = self.client.get("/api/v1/system/attention", headers=self.headers)
        found: dict[str, Any] = answer.json()["computer"]
        return found

    def memory_mb(self) -> int:
        return round((self.computer()["own_memory_bytes"] or 0) / 1e6)

    def busy_while(self, seconds: float) -> float:
        """The share of one processor core that the server uses while nobody asks for anything."""
        before = self.computer()["own_cpu_seconds"]
        time.sleep(seconds)
        return float(self.computer()["own_cpu_seconds"] - before) / seconds

    def stop(self) -> None:
        self.client.close()
        self.process.terminate()
        self.process.wait(30)


def under_load(server: Server, seconds: float) -> tuple[int, float, float, int]:
    """How long a price takes while strategy tests and agents run without a break, and how many of those finished."""
    ends, finished = time.monotonic() + seconds, [0]
    pairs = ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD")

    def hard_work(number: int) -> None:
        with httpx.Client(base_url=server.client.base_url, timeout=300.0, trust_env=False) as client:
            turn = number
            while time.monotonic() < ends:
                pair = pairs[turn % len(pairs)]
                path, body = (
                    ("/api/v1/research/robustness", {"instrument": pair, "simulated": True}),
                    ("/api/v1/assistant/ask", {"question": f"Should I buy {pair}?", "simulated": True}),
                )[turn % 2]
                if client.post(path, json=body, headers=server.headers).status_code == 200:
                    finished[0] += 1
                turn += 1

    workers = [threading.Thread(target=hard_work, args=(n,)) for n in range(3)]
    for worker in workers:
        worker.start()
    times = []
    while time.monotonic() < ends:
        began = time.perf_counter()
        answer = server.client.get("/api/v1/markets/quote/EURUSD", headers=server.headers)
        if answer.status_code != 200:
            raise RuntimeError(f"A price failed under load: {answer.status_code}")
        times.append((time.perf_counter() - began) * 1000.0)
        time.sleep(0.2)
    for worker in workers:
        worker.join()
    times.sort()
    return len(times), statistics.median(times), times[int(0.95 * (len(times) - 1))], finished[0]


def measure(folder: Path, idle_seconds: float, load_seconds: float) -> dict[str, Any]:
    server = Server(folder)
    try:
        found: dict[str, Any] = {
            "python": platform.python_version(), "system": f"{platform.system()} {platform.release()}",
            "cores": server.computer()["cpu_count"], "seconds_to_start": round(server.seconds_to_start, 1),
        }  # fmt: skip
        time.sleep(5)  # The background jobs have their first turn.
        found["memory_after_start_mb"] = server.memory_mb()
        found["idle_share_of_one_core"] = round(server.busy_while(idle_seconds), 4)
        for name, _, run in operations(server.client, server.headers):
            began = time.perf_counter()
            run()
            found[f"first {name} (ms)"] = round((time.perf_counter() - began) * 1000.0)
        found["memory_after_work_mb"] = server.memory_mb()
        asked, middle, slow, finished = under_load(server, load_seconds)
        found |= {
            "prices_asked_under_load": asked, "price_under_load_median_ms": round(middle),
            "price_under_load_95_percent_ms": round(slow), "hard_tasks_finished": finished,
            "memory_after_load_mb": server.memory_mb(),
        }  # fmt: skip
        return found
    finally:
        server.stop()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure what APEX-QUANTUM needs on this computer.")
    parser.add_argument("--cores", type=int, help="use only this many processor cores")
    parser.add_argument("--idle", type=float, default=30.0, help="seconds of rest to measure")
    parser.add_argument("--load", type=float, default=30.0, help="seconds of hard work to measure")
    parser.add_argument("--json", type=Path, help="also write the figures to a file")
    args = parser.parse_args(argv)
    if args.cores:
        use_cores(args.cores)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        found = measure(Path(folder), args.idle, args.load)
    for name, value in found.items():
        print(f"{name.replace('_', ' '):46} {value}")
    if args.json:
        args.json.write_text(json.dumps(found, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
