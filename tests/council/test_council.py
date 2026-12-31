"""One session of the council from the question to the proposed action, through the HTTP interface.

The AI members are pretend ones. That proves what the application does with their answers. It proves nothing about a
real model.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from core.contracts.vocabulary import Timeframe
from infrastructure.database.models import AnalysisRecord, AuditLogRecord
from services.ai_gateway.contracts import AIRequest, AISource, AITask, RawReply
from services.council.council import DESKS, STEPS
from tests.support.ai import FakeProvider, fails
from tests.support.server import SHARE, Person, Server, running_server

MODELS = {
    "openai": "gpt-6.2-sol", "anthropic": "claude-opus-5-6", "gemini": "gemini-3.8-flash",
    "perplexity": "perplexity/sonar",
}  # fmt: skip


def claim(text: str, direction: str = "none", evidence: tuple[str, ...] = ("E1",), kind: str = "reading") -> Any:
    return {
        "text": text, "kind": kind, "direction": direction, "certainty": "medium", "evidence": list(evidence),
        "rationale": "It follows.",
    }  # fmt: skip


def member(*claims: Any, missing: tuple[str, ...] = ()) -> str:
    return json.dumps({"claims": list(claims), "missing": list(missing), "would_change_my_mind": "A new high."})


def web(*claims: Any) -> str:
    return json.dumps({"claims": list(claims), "missing": []})


SUMMARY = json.dumps({"text": "The members agree on little.", "uncertainty": "medium", "because": "Few tests."})
PAGE = AISource(1, "Results", "https://www.example.com/a", "Profit rose 9.4%.", "2026-06-09")


def provider(
    name: str, answer: str | Callable[[AIRequest], str], *, summary: str = SUMMARY, sources: tuple[AISource, ...] = ()
) -> FakeProvider:
    def act(request: AIRequest) -> RawReply:
        text = summary if request.task is AITask.SYNTHESIZE else answer if isinstance(answer, str) else answer(request)
        return RawReply(text, MODELS[name], 1_000, 200, sources=sources)

    return FakeProvider(name, act)


def everyone(**changes: FakeProvider) -> dict[str, FakeProvider]:
    report = {"text": "Profit rose 9.4%.", "kind": "report", "direction": "up", "certainty": "high", "results": [1]}
    return {
        "openai": provider("openai", member(claim("It is calm."))),
        "anthropic": provider("anthropic", member(claim("The tests are weak."), missing=("The order book",))),
        "gemini": provider("gemini", member(claim("The picture shows a narrow range."))),
        "perplexity": provider("perplexity", web(report), sources=(PAGE,)),
        **changes,
    }


@pytest.fixture
def open_server(tmp_path: Path) -> Iterator[Callable[..., Server]]:
    made: list[Any] = []

    def make(providers: dict[str, FakeProvider] | None = None, **options: Any) -> Server:
        context = running_server(tmp_path / str(len(made)), ai=tuple((providers or {}).values()), **options)
        made.append(context)
        return context.__enter__()

    (tmp_path / "0").mkdir()
    yield make
    for context in made:
        context.__exit__(None, None, None)


def hold(who: Person, question: str = "How strong is Reliance?", **body: Any) -> dict[str, Any]:
    started = who.post("/council/sessions", {"question": question, **body})
    assert started.status_code == 202, started.text
    return finish(who, started.json()["id"])


def finish(who: Person, session_id: str) -> dict[str, Any]:
    for _ in range(600):
        found = who.get(f"/council/sessions/{session_id}").json()
        if found["state"] != "running":
            return found
        time.sleep(0.05)
    raise AssertionError("The session did not end.")


def by_member(session: dict[str, Any]) -> dict[str, Any]:
    return {m["member"]: m for m in session["members"]}


# Without any key ---------------------------------------------------------------------------------------------


def test_without_a_key_the_desks_work_and_no_member_is_played_by_someone_else(open_server: Any) -> None:
    server = open_server()
    alice = server.person()
    session = hold(alice)
    assert session["state"] == "done" and session["instrument"] == SHARE
    assert [(s["id"], s["state"]) for s in session["steps"]] == [(i, "done") for i, _ in STEPS]
    members = by_member(session)
    assert {members[i]["state"] for i in ("jarvis", "ultron", "optimus", "bumblebee")} == {"no_key"}
    assert {c["member"] for c in session["claims"]} <= {d.id for d in DESKS}
    assert all(c["state"] == "holds" for c in session["claims"]) and session["claims"]
    assert session["summary"]["by"] == "rules" and session["summary"]["uncertainty"] == "high"
    assert "not a probability" in session["summary"]["text"] or "No argument points" in session["summary"]["text"]
    assert session["cost_usd"] == 0.0
    # Every result names its source and time, and what is missing is listed.
    assert all(e["sources"] and e["as_of"] for e in session["evidence"])
    assert any("No source in use has news or a date" in m for m in session["missing"])


def test_a_session_is_kept_and_belongs_to_one_person(open_server: Any) -> None:
    server = open_server()
    alice, bob = server.person("alice"), server.person("bob")
    session = hold(alice)
    listed = alice.get("/council/sessions").json()
    assert [(s["id"], s["state"], s["question"]) for s in listed] == [
        (session["id"], "done", "How strong is Reliance?")
    ]  # fmt: skip
    assert bob.get("/council/sessions").json() == []
    assert bob.get(f"/council/sessions/{session['id']}").status_code == 404
    assert bob.post(f"/council/sessions/{session['id']}/cancel").status_code == 404
    # The assistant's list of answers does not mix them up.
    assert alice.get("/assistant/answers").json() == []
    # After a restart it is read from the database.
    server.container.council._sessions.clear()
    assert alice.get(f"/council/sessions/{session['id']}").json()["claims"] == session["claims"]
    with server.container.db.read_session() as db:
        events = [e.event_type for e in db.query(AuditLogRecord).filter_by(actor_id=alice.user_id)]
    assert "COUNCIL_OPENED" in events


def test_a_session_that_a_restart_cut_off_is_not_shown_as_running(open_server: Any) -> None:
    server = open_server()
    alice = server.person()
    session = hold(alice)
    server.container.council._sessions.clear()
    with server.container.db.session() as db:
        row = db.get(AnalysisRecord, session["id"])
        row.report_json = {**row.report_json, "state": "running"}
    assert alice.get(f"/council/sessions/{session['id']}").json()["state"] == "interrupted"


# With the four members ---------------------------------------------------------------------------------------


def test_each_member_is_asked_by_itself_for_its_own_part(open_server: Any) -> None:
    ai = everyone()
    server = open_server(ai)
    alice = server.person()
    session = hold(alice, "How strong is Reliance? Mail me@example.test or call +91 98765 43210")
    members = by_member(session)
    assert [members[i]["state"] for i in ("jarvis", "ultron", "optimus", "bumblebee")] == ["answered"] * 4
    assert members["ultron"]["model"] == "claude-opus-5-6" and members["ultron"]["cost_usd"] > 0
    first = {name: p.calls[0] for name, p in ai.items()}
    assert first["openai"].task is AITask.ANALYZE and "whole picture" in first["openai"].system
    assert "the audit" in first["anthropic"].system and "<evidence>" in first["anthropic"].prompt
    # The picture is drawn here from the same prices.
    assert first["gemini"].task is AITask.VISION and first["gemini"].images[0].data.startswith(b"\x89PNG")
    # The member that searches gets the public name and the question, and none of the evidence.
    asked = first["perplexity"]
    assert asked.task is AITask.RESEARCH and asked.recency == "week"
    assert "Reliance Industries" in asked.prompt and "<evidence>" not in asked.prompt
    everything = " ".join(c.prompt + c.system for p in ai.values() for c in p.calls)
    for private in ("me@example.test", "98765", alice.email, alice.user_id, "1000000", "1,000,000"):
        assert private not in everything, private
    assert session["details_removed_from_question"] == 2
    # Nobody saw another member's answer before the summary.
    assert "The tests are weak" not in first["openai"].prompt + first["gemini"].prompt
    assert "The tests are weak" in ai["openai"].calls[-1].prompt
    assert ai["openai"].calls[-1].task is AITask.SYNTHESIZE


def test_a_claim_is_shown_with_what_its_check_found(open_server: Any) -> None:
    invented = member(claim("RSI is 77.7 and points up.", "up"), claim("It names nothing.", evidence=("E99",)))
    no_page = web({"text": "A split is planned.", "kind": "event", "direction": "up", "certainty": "high",
                   "results": [7]})  # fmt: skip
    ai = everyone(
        anthropic=provider("anthropic", invented), perplexity=provider("perplexity", no_page, sources=(PAGE,))
    )
    session = hold(open_server(ai).person())
    found = {c["text"]: c for c in session["claims"]}
    assert found["RSI is 77.7 and points up."]["state"] == "dropped"
    assert found["It names nothing."]["state"] == "dropped"
    assert found["A split is planned."]["why"] == "It names no page that the search returned."
    counted = {i for way in session["balance"]["ways"].values() for group in way for i in group}
    assert not counted & {c["id"] for c in session["claims"] if c["state"] == "dropped"}
    # The model that writes the summary never sees them.
    assert "77.7" not in ai["openai"].calls[-1].prompt


def test_the_summary_of_a_model_is_used_only_when_its_numbers_exist(open_server: Any) -> None:
    good = open_server(everyone())
    session = hold(good.person())
    assert session["summary"]["text"] == "The members agree on little."
    assert (session["summary"]["by"], session["summary"]["member"]) == ("gpt-6.2-sol", "jarvis")
    # The rules found no support, so a model cannot make it sound more certain.
    assert session["summary"]["uncertainty"] == "high"


def test_a_summary_with_an_invented_number_or_a_promise_is_replaced(open_server: Any) -> None:
    for text in ("It will rise 31.7% by March.", "This is a sure shot."):
        bad = json.dumps({"text": text, "uncertainty": "medium", "because": "x"})
        ai = {"openai": provider("openai", member(claim("It is calm.")), summary=bad)}
        server = open_server(ai) if text.startswith("It") else server  # noqa: F821
        server.container.ai._providers["openai"] = ai["openai"]
        session = hold(server.person(f"p{len(text)}"))
        assert session["summary"]["by"] == "rules" and text not in session["summary"]["text"]
        assert "A model's text was not used." in session["summary"]["checks"][0]


def test_one_member_that_fails_does_not_stop_the_others(open_server: Any) -> None:
    ai = everyone(gemini=FakeProvider("gemini", fails("rate_limit")), openai=provider("openai", "not JSON"))
    session = hold(open_server(ai).person())
    members = by_member(session)
    assert session["state"] == "done"
    assert (members["optimus"]["state"], members["jarvis"]["state"]) == ("failed", "failed")
    assert (members["ultron"]["state"], members["bumblebee"]["state"]) == ("answered", "answered")
    assert "2 AI members could not answer." in session["steps"][1]["detail"]
    # Each says why, and an answer that could not be used is still part of what the session cost.
    assert members["optimus"]["detail"] == "rate_limit happened"
    assert "did not have the required form" in members["jarvis"]["detail"]
    answered = sum(members[m]["cost_usd"] for m in ("ultron", "bumblebee"))
    assert session["cost_usd"] > answered


def test_the_limit_of_a_session_is_kept_before_money_is_spent(open_server: Any) -> None:
    ai = everyone()
    session = hold(open_server(ai, council_max_cost_usd=0.0).person())
    assert {m["state"] for m in session["members"] if m["member"] in ("jarvis", "ultron", "optimus")} == {"skipped"}
    assert all(p.calls == [] for p in ai.values())
    assert "limit of $0" in by_member(session)["ultron"]["detail"]


def test_only_the_chosen_members_are_asked(open_server: Any) -> None:
    ai = everyone()
    server = open_server(ai)
    session = hold(server.person(), members=["ultron"])
    assert [m["member"] for m in session["members"]][:1] == ["ultron"]
    assert ai["gemini"].calls == ai["perplexity"].calls == []
    assert server.person("bob").post(
        "/council/sessions", {"question": "How strong is Reliance?", "members": ["megatron"]}
    ).status_code == 400  # fmt: skip


# Stopping, limits, and rights --------------------------------------------------------------------------------


def test_a_running_session_can_be_stopped_and_only_one_runs_for_each_person(open_server: Any) -> None:
    asked, go_on = threading.Event(), threading.Event()

    def slow(request: AIRequest) -> str:
        asked.set()
        go_on.wait(10)
        return member(claim("It is calm."))

    server = open_server({"anthropic": provider("anthropic", slow)})
    alice = server.person()
    started = alice.post("/council/sessions", {"question": "How strong is Reliance?"}).json()
    assert asked.wait(30)
    now = alice.get(f"/council/sessions/{started['id']}").json()
    assert by_member(now)["ultron"]["state"] == "asking"
    again = alice.post("/council/sessions", {"question": "How strong is Reliance?"})
    assert again.status_code == 409 and "already in session" in again.json()["detail"]
    assert alice.post(f"/council/sessions/{started['id']}/cancel").status_code == 200
    session = finish(alice, started["id"])
    go_on.set()
    assert session["state"] == "stopped"
    assert by_member(session)["ultron"]["state"] == "skipped"
    assert [s["state"] for s in session["steps"]] == ["done", *["skipped"] * 7]
    assert "summary" not in session


def test_a_question_needs_an_instrument_and_readers_cannot_start_one(open_server: Any) -> None:
    server = open_server()
    alice = server.person()
    vague = alice.post("/council/sessions", {"question": "What should I look at today?"})
    assert vague.status_code == 400 and "Which instrument" in vague.json()["detail"]
    viewer = server.person("victor", role="viewer")
    assert viewer.post("/council/sessions", {"question": "How strong is Reliance?"}).status_code == 403
    assert viewer.get("/council").status_code == 200


def test_the_council_proposes_at_most_and_never_places(open_server: Any) -> None:
    server = open_server(everyone())
    alice = server.person()
    closes = [700.0 * 1.0009**i * (1 + 0.004 * (1 if i % 3 else -1)) for i in range(400)]
    server.provider.set_closes(SHARE, Timeframe.D1, closes, volume=2_000_000.0)
    server.provider.set_price(SHARE, closes[-1] - 0.1, closes[-1] + 0.1)
    session = hold(alice)
    proposal = session["proposal"]
    assert session["summary"]["view"]["label"] == "leans_up"
    assert proposal["action"] == "consider_paper_order" and proposal["risk_allows"] is True
    assert proposal["requires_your_approval"] is True and "Nothing has been placed" in proposal["note"]
    assert proposal["proven"] is True, "these made-up prices repeat a pattern, and the tests of prediction find it"
    assert alice.get("/demo/orders").json() == []
    # Without the right to trade on paper there is no proposal at all.
    assert hold(alice.key("read,analyze"))["proposal"] == {
        "action": "no_trade", "reason": "Your role cannot trade on paper."
    }  # fmt: skip


def test_an_instrument_without_prices_ends_with_the_reason(open_server: Any) -> None:
    session = hold(open_server().person(), "How strong is TCS?")
    assert session["state"] == "failed" and "There is no evidence to discuss." in session["problem"]
    assert session["steps"][0]["state"] == "skipped"


def test_a_fault_inside_ends_the_session_visibly(open_server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    server = open_server()

    def broken(*_: Any, **__: Any) -> Any:
        raise ZeroDivisionError("secret detail")

    monkeypatch.setattr("services.council.council.overlap", broken)
    session = hold(server.person())
    assert session["state"] == "failed" and "ZeroDivisionError" in session["problem"]
    assert "secret detail" not in json.dumps(session)


def test_the_seats_name_the_real_product_behind_each_identity(open_server: Any) -> None:
    server = open_server({"anthropic": provider("anthropic", member())}, anthropic_api_key="sk-ant-secret-value-123")
    seats = server.person().get("/council").json()
    assert [(i["name"], i["product"]) for i in seats["identities"]] == [("ULTRON", "Claude")]
    assert seats["identities"][0]["state"] == "not_tested"
    assert "sk-ant" not in json.dumps(seats)
    assert [s["id"] for s in seats["steps"]] == [i for i, _ in STEPS]


def test_usage_of_everyone_is_for_administrators(open_server: Any) -> None:
    server = open_server(everyone())
    root, alice = server.person("root", role="admin"), server.person("alice", role="trader")
    hold(alice)
    assert alice.get("/ai/usage").json()["cost_usd"] > 0
    assert root.get("/ai/usage").json()["cost_usd"] == 0
    assert root.get("/ai/usage?everyone=true").json()["cost_usd"] > 0
    assert alice.get("/ai/usage?everyone=true").status_code == 403
