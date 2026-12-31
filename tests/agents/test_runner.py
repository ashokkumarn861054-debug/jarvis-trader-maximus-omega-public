"""The runner: permissions, time limits, one failure not spoiling the rest, and a record of every run."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import select

from core.exceptions import InvalidRequestError
from infrastructure.database.models import AgentRunRecord
from services.agents.framework import AGENTS, AgentOutput, AgentRequest, AgentStatus, Division, Need
from services.agents.platform import Caller
from tests.support.server import SHARE, Server, running_server

ALL_SCOPES = frozenset({"read", "analyze", "demo", "manage"})


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path) as running:
        yield running


@pytest.fixture
def temporary() -> Iterator[Division]:
    """Agents made by a test, removed again afterwards."""
    before = dict(AGENTS)
    yield Division("I")
    for name in set(AGENTS) - set(before):
        del AGENTS[name]


def session(server: Server, scopes: frozenset[str] = ALL_SCOPES) -> object:
    user = server.person().user_id
    return server.container.agent_platform.session(Caller(user, "trader", scopes))


def request(user_id: str) -> AgentRequest:
    return AgentRequest(user_id, SHARE)


def test_an_agent_needs_the_persons_permission(server: Server) -> None:
    data = session(server, frozenset({"read"}))
    result = server.container.agent_runner.run("order_validation", request(data.caller.user_id), data)
    assert result.status is AgentStatus.DENIED
    assert "'demo'" in result.summary


def test_slow_broken_and_dishonest_agents_do_not_spoil_the_others(server: Server, temporary: Division) -> None:
    @temporary.agent("t_slow", "Slow", purpose="Sleeps.", method="Sleeps", needs=(), outputs={"a": "a"},
                     limits=("Test.",), timeout=1.0)  # fmt: skip
    def slow(ctx, params):  # type: ignore[no-untyped-def]
        for _ in range(100):
            time.sleep(0.05)
            ctx.check()
        return AgentOutput("late", {"a": 1})

    @temporary.agent("t_crash", "Crash", purpose="Breaks.", method="Breaks", needs=(), outputs={"a": "a"},
                     limits=("Test.",))  # fmt: skip
    def crash(ctx, params):  # type: ignore[no-untyped-def]
        raise ZeroDivisionError("secret detail")

    @temporary.agent("t_extra", "Extra", purpose="Returns too much.", method="Adds a key", needs=(),
                     outputs={"a": "a"}, limits=("Test.",))  # fmt: skip
    def extra(ctx, params):  # type: ignore[no-untyped-def]
        return AgentOutput("x", {"a": 1, "undeclared": 2})

    @temporary.agent("t_peek", "Peek", purpose="Reads what it did not declare.", method="Asks for the account",
                     needs=(Need.BARS,), outputs={"a": "a"}, limits=("Test.",))  # fmt: skip
    def peek(ctx, params):  # type: ignore[no-untyped-def]
        return AgentOutput("x", {"a": ctx.account.portfolio()})

    data = session(server)
    started = time.monotonic()
    results = server.container.agent_runner.run_many(
        ["t_slow", "t_crash", "t_extra", "t_peek", "trend"], request(data.caller.user_id), data
    )
    status = {r.agent_id: r.status for r in results}
    assert status == {
        "t_slow": AgentStatus.TIMEOUT, "t_crash": AgentStatus.FAILED, "t_extra": AgentStatus.FAILED,
        "t_peek": AgentStatus.DENIED, "trend": AgentStatus.OK,
    }  # fmt: skip
    assert time.monotonic() - started < 4
    assert "secret detail" not in results[1].summary
    with server.container.db.read_session() as db:
        stored = db.execute(select(AgentRunRecord).where(AgentRunRecord.user_id == data.caller.user_id)).scalars().all()
    assert sorted(r.agent_id for r in stored) == sorted(status)


def failing(temporary: Division, name: str = "t_crash") -> None:
    @temporary.agent(name, "Crash", purpose="Breaks.", method="Breaks", needs=(), outputs={"a": "a"},
                     limits=("Test.",))  # fmt: skip
    def crash(ctx, params):  # type: ignore[no-untyped-def]
        raise ZeroDivisionError


def test_an_agent_that_keeps_failing_rests_for_the_person_it_failed(server: Server, temporary: Division) -> None:
    failing(temporary)
    runner, data = server.container.agent_runner, session(server)
    work = request(data.caller.user_id)
    assert [runner.run("t_crash", work, data).status for _ in range(4)] == [*["failed"] * 3, "paused"]
    assert runner.resting(data.caller.user_id) == {"t_crash"}
    # Nobody else is affected, and neither are the other agents.
    other = server.container.agent_platform.session(Caller(server.person("bob").user_id, "trader", ALL_SCOPES))
    assert runner.run("t_crash", request(other.caller.user_id), other).status is AgentStatus.FAILED
    assert runner.run("trend", work, data).status is AgentStatus.OK


def test_an_agent_that_works_again_is_forgiven(server: Server, temporary: Division) -> None:
    broken = [True, True, False, True, True]

    @temporary.agent("t_moody", "Moody", purpose="Breaks at times.", method="Breaks", needs=(), outputs={"a": "a"},
                     limits=("Test.",))  # fmt: skip
    def moody(ctx, params):  # type: ignore[no-untyped-def]
        if broken.pop(0):
            raise ZeroDivisionError
        return AgentOutput("fine", {"a": 1})

    runner, data = server.container.agent_runner, session(server)
    seen = [runner.run("t_moody", request(data.caller.user_id), data).status for _ in range(5)]
    assert seen == ["failed", "failed", "ok", "failed", "failed"]
    assert runner.resting(data.caller.user_id) == set()


def test_work_that_the_person_stops_ends_at_once(server: Server, temporary: Division) -> None:
    @temporary.agent("t_slow", "Slow", purpose="Sleeps.", method="Sleeps", needs=(), outputs={"a": "a"},
                     limits=("Test.",))  # fmt: skip
    def slow(ctx, params):  # type: ignore[no-untyped-def]
        for _ in range(200):
            time.sleep(0.05)
            ctx.check()
        return AgentOutput("late", {"a": 1})

    data, cancel = session(server), threading.Event()
    threading.Timer(0.3, cancel.set).start()
    started = time.monotonic()
    result = server.container.agent_runner.run_many(["t_slow"], request(data.caller.user_id), data, cancel=cancel)[0]
    assert result.status is AgentStatus.STOPPED and time.monotonic() - started < 3
    assert server.container.agent_runner.resting(data.caller.user_id) == set(), "being stopped is not a fault"


def test_a_result_says_which_calculation_made_it(server: Server) -> None:
    data = session(server)
    result = server.container.agent_runner.run("trend", request(data.caller.user_id), data)
    version, code = result.version.split("+")
    assert version == AGENTS["trend"].as_dict()["version"] and code == AGENTS["trend"].as_dict()["code"]


def test_the_status_page_counts_runs_and_faults(server: Server, temporary: Division) -> None:
    failing(temporary)
    alice = server.person()
    for agent in ("trend", "trend", "t_crash"):
        assert alice.post(f"/agents/{agent}/run", {"instrument": SHARE}).status_code == 200
    seen = alice.get("/agents/status").json()
    trend, crash = seen["agents"]["trend"], seen["agents"]["t_crash"]
    assert (trend["runs"], trend["answered"], trend["broke"]) == (2, 2, 0) and trend["usual_ms"] > 0
    assert (crash["runs"], crash["answered"], crash["broke"], crash["usual_ms"]) == (1, 0, 1, None)
    assert set(seen["load"]) == {"quick", "heavy"} and seen["resting"] == []
    assert server.person("bob").get("/agents/status").json()["agents"] == {}


def test_a_run_says_which_prices_it_used(server: Server) -> None:
    data = session(server)
    result = server.container.agent_runner.run("trend", request(data.caller.user_id), data)
    assert result.is_real_data is True
    assert result.sources[0]["symbol"] == SHARE
    assert result.run_id.startswith("run_")


def test_order_words_in_any_case_reach_the_risk_layer(server: Server) -> None:
    data = session(server)
    preview = data.preview_order(
        {"instrument": SHARE, "side": "buy", "order_type": "market", "quantity_lots": 5, "stop_loss": 970.0}
    )
    assert preview["decision"]["approved"] is True
    assert data.account.orders() == []  # a preview places nothing
    with pytest.raises(InvalidRequestError, match="Quantity lots: Input should be less than or equal to 10000000"):
        data.preview_order({"instrument": SHARE, "side": "buy", "quantity_lots": 1e9})
