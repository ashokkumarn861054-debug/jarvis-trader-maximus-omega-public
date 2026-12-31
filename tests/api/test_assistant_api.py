"""Agents and the supervisor over HTTP, including every agent against a real paper account."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from services.agents.framework import AGENTS
from tests.support.server import SHARE, Server, running_server


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path) as running:
        yield running


def test_the_catalogue_describes_every_agent(server: Server) -> None:
    person = server.person()
    listed = person.get("/agents").json()
    assert listed["count"] == len(listed["agents"]) == len(AGENTS)
    assert len(listed["divisions"]) == 10
    one = person.get("/agents/trend").json()
    assert one["permissions"] == ["read_market"]
    assert person.get("/agents/no_such_agent").status_code == 404
    assert server.client.get("/api/v1/agents").status_code == 401


def test_only_people_who_may_analyse_can_run_agents(server: Server) -> None:
    viewer = server.person("vera", role="viewer")
    reader = server.person().key("read")
    for who in (viewer, reader):
        assert who.post("/agents/run", {"agents": ["trend"], "instrument": SHARE}).status_code == 403
        assert who.post("/agents/trend/run", {"instrument": SHARE}).status_code == 403
        assert who.post("/assistant/ask", {"question": "Is the system healthy?"}).status_code == 403


def test_every_agent_works_against_a_real_paper_account_without_failing(server: Server) -> None:
    person = server.person()
    assert person.post("/demo/orders", server.order(10)).status_code == 200
    ids = list(AGENTS)
    status: dict[str, str] = {}
    summaries: dict[str, str] = {}
    for start in range(0, len(ids), 25):
        made = person.post("/agents/run", {"agents": ids[start : start + 25], "instrument": SHARE, "bars": 400})
        assert made.status_code == 200, made.text
        for result in made.json()["results"]:
            status[result["agent_id"]] = result["status"]
            summaries[result["agent_id"]] = result["summary"]
    assert len(status) == len(AGENTS)
    broken = {a: summaries[a] for a, s in status.items() if s in ("failed", "timeout", "denied")}
    assert broken == {}
    # The account agents really read the order that was just placed.
    for name in ("exposure_monitoring", "broker_reconciliation", "slippage_monitoring", "execution_quality",
                 "position_sizing", "risk_limit_enforcement", "duplicate_order_prevention"):  # fmt: skip
        assert status[name] == "ok", f"{name}: {summaries[name]}"
    assert person.get("/demo/portfolio").json()["open_positions_count"] == 1  # no agent traded


def test_runs_are_listed_only_to_their_owner(server: Server) -> None:
    person, other = server.person("olga"), server.person("piet")
    result = person.post("/agents/trend/run", {"instrument": SHARE}).json()
    assert result["status"] == "ok"
    assert person.get(f"/agents/runs/{result['run_id']}").json()["agent_id"] == "trend"
    assert [r["run_id"] for r in person.get("/agents/runs").json()] == [result["run_id"]]
    assert other.get(f"/agents/runs/{result['run_id']}").status_code == 404
    assert other.get("/agents/runs").json() == []


def test_requests_are_checked(server: Server) -> None:
    person = server.person()
    assert person.post("/agents/run", {"agents": list(AGENTS)[:26]}).status_code == 422
    assert person.post("/agents/run", {"agents": []}).status_code == 422
    assert person.post("/agents/run", {"agents": ["no_such_agent"]}).status_code == 404
    assert person.post("/agents/trend/run", {"instrument": "NOTHING"}).status_code in (400, 404)
    assert person.post("/assistant/ask", {"question": "hi"}).status_code == 422
    assert person.post("/assistant/ask", {"question": "Buy?", "extra": 1}).status_code == 422


def test_asking_is_recorded_and_old_routes_still_answer(server: Server) -> None:
    person = server.person()
    asked = person.post("/assistant/ask", {"question": f"Analyse {SHARE}"}).json()
    assert asked["status"] == "ok"
    old = person.post("/agent/run", {"instrument": SHARE})
    assert old.status_code == 200
    assert old.json()["task"] == "trade_idea"
    specialists = person.post("/agent/specialists", {"instrument": SHARE})
    assert specialists.status_code == 200
    assert {r["status"] for r in specialists.json()["results"]} <= {"ok", "no_data", "needs_input", "not_applicable"}
    assert person.get("/ai/status").json()["mode"] == "rules"
    events = [e["event_type"] for e in person.get("/audit/logs").json()]
    assert "ASSISTANT_ASKED" in events
    assert "AGENTS_RUN" in events
