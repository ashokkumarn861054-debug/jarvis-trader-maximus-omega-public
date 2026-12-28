"""The example script runs against a real server, so the documented steps stay true."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent.parent


@pytest.fixture(scope="module")
def address(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    folder = tmp_path_factory.mktemp("example")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    env = {
        **os.environ,
        "JARVIS_ENV": "test",
        "JARVIS_DATA_DIR": str(folder),
        "JARVIS_DATABASE_URL": f"sqlite:///{folder.as_posix()}/example.db",
        "JARVIS_MARKET_DATA_PROVIDERS": "stored",
        "JARVIS_SIMULATION_ENABLED": "true",
    }
    server = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "uvicorn", "apps.api.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 60.0
        while True:
            try:
                if httpx.get(f"{url}/api/v1/ready", timeout=5.0).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            assert server.poll() is None and time.monotonic() < deadline, "the server did not start"
            time.sleep(0.2)
        yield url
    finally:
        server.terminate()
        server.wait(timeout=15)


def test_the_first_analysis_example_runs_as_documented(address: str) -> None:
    command = [
        sys.executable, "examples/first_analysis.py", "--url", address, "--email", "example@example.test",
        "--instrument", "EURUSD", "--simulated",
    ]  # fmt: skip
    env = {**os.environ, "JARVIS_NEW_PASSWORD": "several unrelated words here"}
    done = subprocess.run(  # noqa: S603
        command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=180, check=False
    )
    assert done.returncode == 0, done.stderr + done.stdout
    assert "Agents run:" in done.stdout and "(simulated," in done.stdout and "A paper buy of 1" in done.stdout
