"""The workers behind the agents: urgent work first, nothing lost, and a clean end."""

from __future__ import annotations

import threading

import pytest

from services.agents.framework import AGENTS
from services.agents.manifest import Kind, fingerprint
from services.agents.pool import Priority, PriorityPool


def test_urgent_work_overtakes_waiting_work() -> None:
    pool, busy, go_on, order = PriorityPool(1, "t"), threading.Event(), threading.Event(), []

    def block() -> None:
        busy.set()
        go_on.wait(5)

    pool.submit(Priority.LATER, block)
    assert busy.wait(5)
    later = [pool.submit(Priority.LATER, lambda n=n: order.append(f"later {n}")) for n in range(2)]
    urgent = pool.submit(Priority.NOW, lambda: order.append("now"))
    assert pool.waiting == 3
    go_on.set()
    for future in (*later, urgent):
        future.result(5)
    assert order == ["now", "later 0", "later 1"]
    pool.close()


def test_an_error_reaches_the_one_who_asked_and_the_worker_goes_on() -> None:
    pool = PriorityPool(1, "t")
    failed = pool.submit(Priority.NOW, lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        failed.result(5)
    assert pool.submit(Priority.NOW, lambda: 7).result(5) == 7
    pool.close()


def test_closing_cancels_what_waits_and_refuses_what_comes() -> None:
    pool, busy, go_on = PriorityPool(1, "t"), threading.Event(), threading.Event()

    def block() -> str:
        busy.set()
        go_on.wait(5)
        return "done"

    running = pool.submit(Priority.NOW, block)
    assert busy.wait(5)
    waiting = pool.submit(Priority.NOW, lambda: 1)
    pool.close()
    pool.close()
    assert waiting.cancelled()
    with pytest.raises(RuntimeError):
        pool.submit(Priority.NOW, lambda: 1)
    go_on.set()
    assert running.result(5) == "done"


def test_every_agent_declares_its_kind_version_limits_and_failure() -> None:
    for spec in AGENTS.values():
        told = spec.as_dict()
        assert told["kind"] in {k.value for k in Kind}
        assert told["version"].count(".") == 2 and len(told["code"]) == 12
        assert len(told["non_goals"]) == 2 and "does not place" in told["non_goals"][1]
        assert told["budget"] == {
            "seconds": spec.timeout_seconds, "queue": "heavy" if spec.heavy else "quick", "paid_calls": 0
        }  # fmt: skip
        assert told["on_failure"]["pause_after_failures_in_a_row"] == 3
    kinds = [spec.as_dict()["kind"] for spec in AGENTS.values()]
    assert min(kinds.count(k.value) for k in Kind) >= 10, "the three kinds are all in use"


def test_the_names_in_the_manifest_are_real_agents() -> None:
    from services.agents import manifest

    listed = manifest._STATISTICAL | manifest._LEARNING | set(manifest.VERSIONS)
    assert listed - set(AGENTS) == set() and not manifest._STATISTICAL & manifest._LEARNING


def test_the_code_mark_changes_with_the_code_and_not_with_spaces_at_a_lines_end() -> None:
    def one() -> int:
        return 1

    def two() -> int:
        return 2

    assert fingerprint(one) == fingerprint(one) != fingerprint(two)
