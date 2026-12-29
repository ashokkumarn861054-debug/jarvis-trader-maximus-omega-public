"""The workstation in a real browser, against a real server with scripted prices."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

from core.contracts.market import OrderBookSnapshot
from core.contracts.vocabulary import Timeframe
from tests.support.server import SHARE, make_server

#: More instruments with prices, so that several can be shown beside each other: the newest close and the volume.
OTHERS = {"TCS.NS": (3500.0, 900_000.0), "NIFTY50": (24_000.0, 0.0), "BANKNIFTY": (52_000.0, 0.0)}

SCRIPT = Path(__file__).with_name("workstation.cjs")


def _browser_problem() -> str | None:
    node = shutil.which("node")
    if node is None:
        return "Node.js is not installed"
    probe = subprocess.run([node, "-e", "require('playwright')"], capture_output=True, timeout=60, check=False)
    return None if probe.returncode == 0 else "the 'playwright' package for Node.js is not installed"


@pytest.fixture
def address(tmp_path: Path) -> Iterator[str]:
    server = make_server(tmp_path)
    for symbol, (price, volume) in OTHERS.items():
        server.provider.set_price(symbol, price * 0.9999, price * 1.0001)
        closes = [price * (0.95 + 0.05 * i / 399) for i in range(400)]
        server.provider.set_closes(symbol, Timeframe.D1, closes, volume=volume)
    for symbol, middle in ((SHARE, 1000.0), ("TCS.NS", 3500.0)):
        server.provider.books[symbol] = OrderBookSnapshot(
            symbol=symbol,
            bids=tuple((middle - 0.1 - i * 0.05, 100.0 + 40 * i) for i in range(10)),
            asks=tuple((middle + 0.1 + i * 0.05, 80.0 + 30 * i) for i in range(10)),
            source="scripted",
            retrieved_at=server.clock(),
        )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    runner = uvicorn.Server(uvicorn.Config(server.client.app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not runner.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert runner.started, "the server did not start"
    yield f"http://127.0.0.1:{port}"
    runner.should_exit = True
    thread.join(timeout=15)
    assert not thread.is_alive(), "the server did not stop"


@pytest.mark.browser
def test_the_workstation_works_in_a_browser(address: str, tmp_path: Path) -> None:
    problem = _browser_problem()
    if problem is not None:
        # Continuous integration sets this, so a missing browser there is a failure and not a silent skip.
        assert not os.environ.get("APEX_REQUIRE_BROWSER"), problem
        pytest.skip(problem)
    shots = Path(os.environ.get("APEX_BROWSER_SHOTS", str(tmp_path / "shots")))
    shots.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(
        ["node", str(SCRIPT), address, str(shots)], capture_output=True, text=True, timeout=420, check=False
    )
    assert done.stdout.strip(), done.stderr
    steps = json.loads(done.stdout.strip().splitlines()[-1])
    failed = [f"{s['name']}: {s.get('detail')}" for s in steps if not s["ok"]]
    assert not failed, "\n".join(failed)
    assert len(steps) >= 20
