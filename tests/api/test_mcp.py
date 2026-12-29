"""The connection for AI applications: what it offers, what it leaves out, and what it can never do."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import Client, StdioServerParameters

from apps.mcp.__main__ import client_config, main
from apps.mcp.address import check_address, is_this_computer
from apps.mcp.server import Application, build_server
from core.exceptions import ConfigurationError
from tests.support.server import SHARE, Person, Server, running_server

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    with running_server(tmp_path_factory.mktemp("mcp")) as running:
        yield running


@pytest.fixture(scope="module")
def owner(server: Server) -> Person:
    return server.person("owner")


def connect(server: Server, person: Person) -> Application:
    transport = httpx.ASGITransport(app=server.client.app)
    return Application("http://127.0.0.1:8000", person.headers["X-API-Key"], transport=transport)


def call(app: Application, name: str, **arguments: Any) -> tuple[bool, Any]:
    async def go() -> tuple[bool, Any]:
        async with Client(build_server(app)) as client:
            result = await client.call_tool(name, arguments)
            text = result.content[0].text  # type: ignore[union-attr]
            return bool(result.is_error), text if result.is_error else json.loads(text)

    return asyncio.run(go())


def answer(app: Application, name: str, **arguments: Any) -> Any:
    failed, found = call(app, name, **arguments)
    assert not failed, found
    return found


@pytest.fixture(scope="module")
def app(server: Server, owner: Person) -> Application:
    return connect(server, owner.key("read,analyze"))


def test_every_tool_works_with_a_key_that_cannot_trade(app: Application) -> None:
    assert answer(app, "find_instruments", search="reliance")["instruments"][0]["symbol"] == SHARE
    price = answer(app, "get_price", symbol=SHARE)
    assert price["provider"] and price["data_class"] and price["timestamp"]
    history = answer(app, "get_price_history", symbol=SHARE, bars=5)
    assert len(history["rows"]) == 5 and all(len(row) == len(history["columns"]) for row in history["rows"])
    assert history["data"]["source"]
    technical = answer(app, "technical_analysis", symbol=SHARE)
    assert "trend" in technical and technical["readings"] and not {"lines", "times"} & set(technical)
    possible = answer(app, "price_range", symbol=SHARE, bars_ahead=5)
    prices = possible["price_percentiles"]
    assert prices["5"] < possible["last_price"] < prices["95"] and possible["track_record"]["periods"] > 0
    asked = answer(app, "ask_jarvis", question=f"What is the trend of {SHARE}?")
    assert asked["answer"] and asked["disclaimer"] and asked["agents"] and "against" in asked
    listed = answer(app, "list_agents", search="volatility")
    assert "volatility" in {a["id"] for a in listed["agents"]}
    ran = answer(app, "run_agents", symbol=SHARE, agents=["trend", "volatility"])
    assert [a["agent_id"] for a in ran["results"]] == ["trend", "volatility"]
    assert "ema_crossover" in {s["strategy_id"] for s in answer(app, "list_strategies")["strategies"]}
    tested = answer(app, "backtest_strategy", symbol=SHARE, strategy="ema_crossover", bars=400)
    assert tested["verdict"]["summary"] and tested["checks"] and "equity_curve" not in tested
    account = answer(app, "paper_account")
    assert account["portfolio"]["mode"] == "PAPER_ONLY" and "equity_curve" not in account["closed_trades"]
    assert "limit_usage" in answer(app, "risk_report")


def test_no_tool_can_trade_even_with_a_key_that_may(server: Server, owner: Person) -> None:
    """The routes are recorded, so a tool added later that orders, closes, or cancels fails here."""
    sent: list[tuple[str, str]] = []

    class Recorder(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            sent.append((request.method, request.url.path))
            return httpx.Response(200, json={"agents": [], "candles": [], "results": [], "chart_patterns": [],
                                             "data": {}, "instrument": SHARE})  # fmt: skip

    app = Application(
        "http://127.0.0.1:8000", owner.key("read,analyze,demo").headers["X-API-Key"], transport=Recorder()
    )

    async def names() -> list[Any]:
        async with Client(build_server(app)) as client:
            return list((await client.list_tools()).tools)

    values: dict[str, Any] = {"symbol": SHARE, "search": "x", "question": "What now?", "agents": ["trend"],
                              "strategy": "ema_crossover"}  # fmt: skip
    tools = asyncio.run(names())
    for tool in tools:
        wanted = tool.input_schema.get("required", [])
        call(app, tool.name, **{name: values[name] for name in wanted})
        assert tool.annotations is not None and tool.annotations.destructive_hint is not True
        assert tool.description
    assert len(sent) >= len(tools)
    changes = {path for method, path in sent if method != "GET"}
    assert changes == {"/api/v1/assistant/ask", "/api/v1/agents/run", "/api/v1/research/backtest",
                       "/api/v1/research/price-range"}  # fmt: skip


def test_the_key_decides_what_works(server: Server, owner: Person) -> None:
    reader = connect(server, owner.key("read"))
    assert not call(reader, "get_price", symbol=SHARE)[0]
    failed, why = call(reader, "run_agents", symbol=SHARE, agents=["trend"])
    assert failed and "permission" in why.lower()
    wrong = Application("http://127.0.0.1:8000", "not-a-key", transport=httpx.ASGITransport(app=server.client.app))
    failed, why = call(wrong, "paper_account")
    assert failed and "Settings page" in why


@pytest.mark.parametrize("symbol", ["..", ".", " ", "../../keys", "x/../../../keys?a=1#b"])
def test_a_symbol_cannot_lead_to_another_route(app: Application, symbol: str) -> None:
    assert call(app, "get_price", symbol=symbol)[0]


def test_an_application_that_is_not_running_is_explained() -> None:
    failed, why = call(Application("http://127.0.0.1:9", "key"), "get_price", symbol=SHARE)
    assert failed and "not running" in why


@pytest.mark.parametrize("url", ["http://example.com", "ftp://127.0.0.1", "127.0.0.1:8000", "http://a:b@127.0.0.1",
                                 "http://127.0.0.1.example.com", "http://127.0.0.1/?x=1"])  # fmt: skip
def test_the_key_is_never_sent_unencrypted_to_another_computer(url: str) -> None:
    with pytest.raises(ConfigurationError):
        check_address(url)


def test_which_addresses_are_this_computer() -> None:
    assert all(is_this_computer(host) for host in ("localhost", "127.0.0.1", "127.8.8.8", "::1", "::ffff:127.0.0.1"))
    assert not any(is_this_computer(host) for host in ("", "testserver", "192.168.1.5", "::ffff:10.0.0.1", "0.0.0.0"))  # noqa: S104


def test_addresses_that_are_allowed() -> None:
    assert check_address("http://localhost:8000/") == "http://localhost:8000"
    assert check_address("http://[::1]:8000") == "http://[::1]:8000"
    assert check_address("https://jarvis.example.com") == "https://jarvis.example.com"


def test_it_does_not_start_without_a_key(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("JARVIS_MCP_API_KEY", raising=False)
    assert main([]) == 2
    printed = capsys.readouterr()
    assert not printed.out and "Settings page" in printed.err


def test_the_printed_settings_start_a_working_connection(tmp_path: Path) -> None:
    """From another folder, as an AI application starts it."""
    env = {**os.environ, "JARVIS_PORT": "8123", "PYTHONPATH": str(ROOT)}
    command = [sys.executable, "-m", "apps.mcp", "--config"]
    printed = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, check=True).stdout  # noqa: S603
    entry = json.loads(printed)["mcpServers"]["jarvis-trader"]
    assert entry == client_config("http://127.0.0.1:8123", "PASTE-YOUR-KEY-HERE")["mcpServers"]["jarvis-trader"]  # type: ignore[index]
    entry["env"]["JARVIS_MCP_URL"] = "http://127.0.0.1:9"

    async def go() -> tuple[int, str]:
        started = StdioServerParameters(**entry, cwd=str(tmp_path))
        async with Client(started) as client:
            tools = (await client.list_tools()).tools
            result = await client.call_tool("get_price", {"symbol": SHARE})
            return len(tools), result.content[0].text  # type: ignore[union-attr]

    count, text = asyncio.run(go())
    assert count == 12 and "not running" in text


def at_the_computer(server: Server, host: str = "127.0.0.1:8123", address: str = "127.0.0.1") -> TestClient:
    return TestClient(server.client.app, base_url=f"http://{host}", client=(address, 50_000))


def test_the_connection_file_starts_the_connection_as_the_claude_app_does(
    server: Server, owner: Person, tmp_path: Path
) -> None:
    answer = at_the_computer(server).get("/api/v1/mcp/bundle", headers=owner.headers)
    assert answer.status_code == 200
    assert 'filename="jarvis-trader.mcpb"' in answer.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(answer.content)) as bundle:
        bundle.extractall(tmp_path)
        assert "jrv_" not in "".join(bundle.read(name).decode("latin-1") for name in bundle.namelist()), "holds a key"
    details = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert len(details["tools"]) == 12
    assert (tmp_path / details["icon"]).is_file() and (tmp_path / details["server"]["entry_point"]).is_file()
    asked = details["user_config"]["api_key"]
    assert asked["sensitive"] is True and asked["required"] is True
    launch = details["server"]["mcp_config"]
    assert launch["env"]["JARVIS_MCP_URL"] == "http://127.0.0.1:8123"

    def fill(text: str) -> str:
        return text.replace("${__dirname}", str(tmp_path)).replace("${user_config.api_key}", "typed by the person")

    launch["env"]["JARVIS_MCP_URL"] = "http://127.0.0.1:9"
    environment = {name: fill(value) for name, value in launch["env"].items()}
    command = [launch["command"], *(fill(part) for part in launch["args"])]

    async def go() -> tuple[int, str]:
        started = StdioServerParameters(command=command[0], args=command[1:], env=environment, cwd=str(tmp_path))
        async with Client(started) as client:
            result = await client.call_tool("get_price", {"symbol": SHARE})
            return len((await client.list_tools()).tools), result.content[0].text  # type: ignore[union-attr]

    assert asyncio.run(go())[0] == 12

    environment["JARVIS_MCP_HOME"] = str(tmp_path / "moved")
    moved = subprocess.run(command, env={**os.environ, **environment}, capture_output=True, text=True, timeout=60)  # noqa: S603
    assert moved.returncode != 0 and "no longer in" in moved.stderr


def test_the_connection_file_is_only_for_the_person_at_the_computer(server: Server, owner: Person) -> None:
    path = "/api/v1/mcp/bundle"
    for elsewhere in (
        at_the_computer(server, host="192.168.1.5:8000"),
        at_the_computer(server, address="192.168.1.7"),
        server.client,
    ):
        refused = elsewhere.get(path, headers=owner.headers)
        assert refused.status_code == 400 and "on the computer where" in refused.json()["detail"]
    here = at_the_computer(server)
    assert here.get(path).status_code == 401
    assert here.get(path, headers=owner.key("read,analyze,demo").headers).status_code == 403
