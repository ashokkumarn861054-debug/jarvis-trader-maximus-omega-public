"""One reference leads from a request to everything it caused, and never to what was asked or answered."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from core.exceptions import ConfigurationError
from core.observability import TraceLog, carry, referenced, request_id_var
from core.observability.logging import TextFormatter
from services.jobs.worker import BackgroundWorker, Job
from services.market_data.providers.base import ProviderError
from tests.support.ai import FakeProvider, says
from tests.support.server import SHARE, running_server


def test_steps_are_kept_by_reference_and_problems_apart() -> None:
    log = TraceLog(size=5, problems=5)
    with referenced("first-request"):
        log.add("source", "upstox", "failed", is_problem=True, detail="token=abcdef123456 was refused")
    with referenced() as second:
        for _ in range(20):
            log.add("source", "upstox")
    # Many good steps do not push the failure out, and a secret in a message is masked.
    (step,) = log.of("first-request")
    assert step["outcome"] == "failed" and "abcdef123456" not in step["detail"]
    assert len(log.of(second)) == 5
    assert [p["reference"] for p in log.problems()] == ["first-request"]
    assert log.problems(kinds=["agent"]) == []
    assert log.share_failed("source", 60) == (5, 0)
    assert request_id_var.get() is None


def test_a_thread_of_a_pool_keeps_the_reference_only_when_it_is_carried() -> None:
    def seen(_: int) -> str | None:
        return request_id_var.get()

    with ThreadPoolExecutor(max_workers=4) as pool, referenced("work-1234"):
        assert set(pool.map(carry(seen), range(40))) == {"work-1234"}
        assert set(pool.map(seen, range(4))) == {None}


def test_a_line_of_the_log_names_the_reference_that_the_error_message_shows() -> None:
    record = logging.LogRecord("apex.x", logging.INFO, "", 0, "request", (), None)
    record.status = 500
    with referenced("abcd1234efgh"):
        line = TextFormatter().format(record)
    assert line.endswith("request status=500 reference=abcd1234efgh")


def test_one_question_leads_to_its_agents_sources_and_audit_entries(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        owner = server.person("owner")
        server.container.market_data.clear_cache()
        made = owner.post(
            "/demo/orders",
            {"instrument": SHARE, "side": "BUY", "quantity_lots": 1, "stop_loss": 950.0, "idempotency_key": "trace-1"},
            headers={"X-Trace-ID": "order-reference-1"},
        )
        assert made.status_code in (200, 201), made.text
        assert made.headers["X-Trace-ID"] == "order-reference-1"
        found = owner.get("/system/trace/order-reference-1").json()
        kinds = {s["kind"] for s in found["steps"]}
        assert {"request", "source", "audit"} <= kinds
        assert [e["event_type"] for e in found["audit"]] == ["PAPER_ORDER_FILLED"]

        run = owner.post("/agents/trend/run", {"instrument": SHARE}, headers={"X-Trace-ID": "agent-reference"})
        assert run.status_code == 200
        steps = owner.get("/system/trace/agent-reference").json()["steps"]
        # The agent runs in a thread of its own pool, and its calls to the source as well.
        assert ("agent", "trend") in {(s["kind"], s["name"]) for s in steps}


def test_failures_of_sources_and_models_are_listed_for_the_administrator_only(tmp_path: Path) -> None:
    broken = FakeProvider("anthropic", says("not what was asked for"))
    with running_server(tmp_path, ai=[broken]) as server:
        owner, guest = server.person("owner"), server.person("guest", role="trader")
        server.provider.failure = ProviderError("The source is down.")
        server.container.market_data.clear_cache()
        assert owner.get("/markets/quote/TCS.NS").status_code >= 400
        found = owner.get("/system/attention").json()
        problem = next(p for p in found["problems"] if p["kind"] == "source")
        assert problem["detail"] == "The source is down." and problem["reference"]
        assert owner.get(f"/system/trace/{problem['reference']}").json()["steps"]
        for path in ("/system/attention", f"/system/trace/{problem['reference']}"):
            assert guest.get(path).status_code == 403
        assert owner.get("/system/trace/..%2Fsecret").status_code in (404, 422)


def test_a_failed_background_job_is_listed_under_a_reference_of_its_own(tmp_path: Path) -> None:
    def broken() -> str:
        raise ConfigurationError("The disk is too full.")

    with running_server(tmp_path) as server:
        owner = server.person("owner")
        BackgroundWorker(server.container.leases, [Job("tidy_up", 60.0, 60.0, broken)]).run_due()
        problem = next(p for p in owner.get("/system/attention").json()["problems"] if p["name"] == "tidy_up")
        assert problem["detail"] == "The disk is too full." and problem["reference"]
        assert request_id_var.get() is None


@pytest.mark.parametrize("text", ["password: hunter2hunter2", "Bearer abcdefghijklmnop", "sk-abcdefghijklmnop"])
def test_details_never_hold_a_secret(text: str) -> None:
    log = TraceLog()
    log.add("model", "x", "failed", is_problem=True, detail=text)
    assert "[REDACTED]" in log.problems()[0]["detail"]
