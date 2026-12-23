"""Real live TCP Uvicorn smoke test: boots server, hits live HTTP endpoints, verifies audit chain, shuts down."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> None:
    port = _free_port()
    with tempfile.TemporaryDirectory() as td:
        env = {
            **os.environ,
            "JARVIS_ENV": "test",
            "JARVIS_DATABASE_URL": f"sqlite:///{Path(td) / 'live_smoke.db'}",
            "JARVIS_STORAGE_DIR": str(Path(td) / "uploads"),
            "PYTHONPATH": ".",
        }
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "uvicorn", "apps.api.main:app", "--host", "127.0.0.1", "--port", str(port)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            ready = False
            for _ in range(40):
                try:
                    r = httpx.get(f"{base}/api/v1/ready", timeout=1.0)
                    if r.status_code == 200 and r.json().get("ready"):
                        ready = True
                        break
                except Exception:
                    time.sleep(0.2)
            assert ready, "Live Uvicorn server failed to become ready."

            h = httpx.get(f"{base}/api/v1/health", timeout=2.0).json()
            assert h["status"] == "ok" and h["live_trading_enabled"] is False

            reg = httpx.post(
                f"{base}/api/v1/auth/register",
                json={"email": "smoke@example.com", "password": "LiveSmokePassword#1"},
                timeout=3.0,
            )
            assert reg.status_code == 200
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            sp = httpx.post(
                f"{base}/api/v1/agent/specialists",
                headers=headers,
                json={"instrument": "EURUSD", "timeframe": "H1"},
                timeout=5.0,
            )
            assert sp.status_code == 200 and len(sp.json()["specialists"]) == 10

            ml = httpx.post(
                f"{base}/api/v1/quant/ml-regime",
                headers=headers,
                json={"instrument": "EURUSD", "timeframe": "H1"},
                timeout=5.0,
            )
            assert ml.status_code == 200

            aud = httpx.get(f"{base}/api/v1/audit/verify", headers=headers, timeout=2.0).json()
            assert aud["audit_chain_valid"] is True
            print(f"LIVE_UVICORN_SMOKE_PASS port={port} version={h['version']} audit_events={aud['total_events']}")
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    main()
