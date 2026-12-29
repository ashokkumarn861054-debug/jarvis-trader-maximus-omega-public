"""Start the real server on a free port, use it over HTTP, and stop it.

It runs with simulated prices, so it needs no network and no keys. A pass shows that the installed application
starts, serves its pages, and keeps its audit chain; it says nothing about any price source.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import subprocess  # nosec B404
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _expect(condition: bool, problem: str) -> None:
    if not condition:
        raise AssertionError(problem)


def _use_connection(client: httpx.Client, folder: Path) -> int:
    """Install the connection file as the Claude app does, and call its tools. Returns how many there are."""
    from mcp import Client, StdioServerParameters

    made = _check(client.post("/api/v1/keys", json={"name": "smoke", "scopes": ["read", "analyze"]})).json()
    with zipfile.ZipFile(io.BytesIO(_check(client.get("/api/v1/mcp/bundle")).content)) as bundle:
        bundle.extractall(folder)  # noqa: S202  # The file was made by the application under test.
    settings = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["server"]["mcp_config"]

    def fill(text: str) -> str:
        return text.replace("${__dirname}", str(folder)).replace("${user_config.api_key}", made["api_key"])

    async def talk() -> int:
        started = StdioServerParameters(
            command=settings["command"],
            args=[fill(a) for a in settings["args"]],
            env={name: fill(value) for name, value in settings["env"].items()},
            cwd=str(folder),
        )
        async with Client(started) as claude:
            tools = (await claude.list_tools()).tools
            price = await claude.call_tool("get_price", {"symbol": "EURUSD"})
            _expect(not price.is_error, f"the connection has no price: {price.content}")
            _expect((price.structured_content or {}).get("data_class") == "simulated", "a simulated price must say so")
            account = await claude.call_tool("paper_account", {})
            _expect(not account.is_error, f"the connection has no paper account: {account.content}")
            return len(tools)

    return asyncio.run(talk())


def _check(answer: httpx.Response) -> httpx.Response:
    if answer.status_code != 200:
        raise AssertionError(f"{answer.request.url.path}: {answer.status_code} {answer.text[:300]}")
    return answer


def main() -> int:
    port = _free_port()
    with tempfile.TemporaryDirectory() as folder:
        env = {
            **os.environ,
            "JARVIS_ENV": "test",
            "JARVIS_DATA_DIR": folder,
            "JARVIS_DATABASE_URL": f"sqlite:///{Path(folder).as_posix()}/smoke.db",
            "JARVIS_STORAGE_DIR": str(Path(folder) / "uploads"),
            "JARVIS_MARKET_DATA_PROVIDERS": "stored",
            "JARVIS_SIMULATION_ENABLED": "true",
        }
        # Fixed arguments, no shell.
        server = subprocess.Popen(  # noqa: S603  # nosec B603
            [sys.executable, "-m", "uvicorn", "apps.api.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60.0) as client:
                deadline = time.monotonic() + 30.0
                while True:
                    try:
                        if client.get("/api/v1/ready").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() > deadline or server.poll() is not None:
                        raise AssertionError("The server did not become ready.")
                    time.sleep(0.2)

                health = _check(client.get("/api/v1/health")).json()
                _expect(health["live_trading_enabled"] is False, "real-money trading must be off")
                _expect("<html" in _check(client.get("/")).text.lower(), "the page was not served")
                _check(client.get("/web/js/app.js"))
                # For an account in a database that is thrown away when the check ends.
                login = {"email": "smoke@example.test", "password": "correct horse battery"}  # nosec B105
                made = _check(client.post("/api/v1/auth/register", json=login)).json()
                client.headers["Authorization"] = f"Bearer {made['access_token']}"
                quote = _check(client.get("/api/v1/markets/quote/EURUSD")).json()
                _expect(quote["data_class"] == "simulated", "a simulated price must say so")
                order = {"instrument": "EURUSD", "side": "BUY", "order_type": "MARKET", "quantity_lots": 0.01,
                         "stop_loss": quote["bid"] * 0.99, "idempotency_key": "smoke-order-000001"}  # fmt: skip
                _check(client.post("/api/v1/demo/orders", json=order))
                answer = _check(
                    client.post("/api/v1/assistant/ask", json={"question": "Trend of EURUSD?", "simulated": True})
                ).json()
                _expect(bool(answer["agents"]), "the assistant ran no agents")
                tools = _use_connection(client, Path(folder) / "connection")
                audit = _check(client.get("/api/v1/audit/verify")).json()
                _expect(audit["audit_chain_valid"] is True, "the audit chain is broken")
                events = _check(client.get("/api/v1/audit/logs")).json()
                print(
                    f"SMOKE_PASS version={health['version']} agents_run={len(answer['agents'])} "
                    f"connection_tools={tools} audit_events={len(events)}"
                )
        finally:
            server.terminate()
            server.wait(timeout=15)
    return 0


if __name__ == "__main__":
    sys.exit(main())
