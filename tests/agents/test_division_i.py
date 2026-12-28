"""One behaviour test per operations agent. They observe the application and change nothing."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pytest

from core.contracts.market import series_from_arrays
from core.contracts.vocabulary import DataClass, Timeframe
from tests.support.agents import NOW, FakeData, populate, run


def system(**parts: object) -> FakeData:
    data = populate(FakeData())
    data.parts.update(parts)
    return data


def broken() -> FakeData:
    data = system(
        providers=[{"id": "upstox", "title": "Upstox", "status": "failing", "detail": "HTTP 500"}],
        jobs=[{"name": "alerts", "last_status": "failed", "last_detail": "boom", "failures": 3, "runs": 9}],
    )  # fmt: skip
    data.parts["health"] = {**data.parts["health"], "worker": "stopped", "status": "degraded"}
    return data


def test_task_planning_reads_the_question() -> None:
    out = run("task_planning", FakeData(), None, question="Should I buy Reliance?")
    assert (out.data["task"], out.data["instrument"]) == ("trade_idea", "RELIANCE.NS")
    assert "position_sizing" in out.data["agents"]


def test_orchestration_counts_the_agents_that_failed() -> None:
    runs = [{"agent_id": "trend", "status": "ok", "duration_ms": 5}] * 3 + [
        {"agent_id": "volume", "status": "timeout", "duration_ms": 20_000}
    ]
    out = run("agent_orchestration", system(agent_runs=runs), None)
    assert out.data["failing"] == {"volume": 1}
    assert out.data["slowest"][0]["agent_id"] == "volume"
    assert out.data["registered"] == 129


def daily_until_yesterday(moves: np.ndarray) -> FakeData:
    closes = 100 * np.exp(np.cumsum(moves))
    start = (NOW - timedelta(days=len(moves))).replace(hour=0, minute=0)
    return FakeData(
        series_from_arrays("RELIANCE.NS", Timeframe.D1, closes, closes * 1.002, closes * 0.998, closes,
                           np.full(len(moves), 1e6), start=start, source="test source",
                           data_class=DataClass.END_OF_DAY)
    )  # fmt: skip


def test_data_quality_spots_a_probable_share_split() -> None:
    moves = np.random.default_rng(95).normal(0, 0.01, 200)
    assert run("data_quality_monitoring", daily_until_yesterday(moves)).data["quality"] == "good"
    moves[100] = np.log(0.5)
    out = run("data_quality_monitoring", daily_until_yesterday(moves))
    assert out.data["quality"] == "poor"
    assert out.data["suspected_splits"][0]["ratio"] == pytest.approx(0.5, abs=0.02)


def test_failure_detection_lists_the_worst_first() -> None:
    out = run("failure_detection", broken(), None)
    assert [f["part"] for f in out.data["failures"]] == ["worker", "job:alerts", "source:upstox"]
    assert run("failure_detection", system(), None).data["count"] == 0


def test_recovery_steps_say_what_repairs_itself() -> None:
    out = run("recovery_coordination", broken(), None)
    assert out.data["needs_you"] == 1
    assert "apps.worker.main" in out.data["steps"][0]["action"]


def test_configuration_check_flags_open_cors_and_shows_no_secret() -> None:
    data = system()
    data.parts["settings"] = {**data.parts["settings"], "cors_origins": ["*"], "env": "production"}
    out = run("configuration_validation", data, None)
    assert out.data["problems"] == ["Every website may call this server (CORS is *)."]
    assert any("register" in n for n in out.data["notes"])


def test_audit_monitoring_warns_about_tampering_and_guessing() -> None:
    at = (NOW - timedelta(hours=1)).isoformat()
    events = [{"event_type": "USER_LOGIN_FAILED", "created_at": at}] * 6
    out = run("audit_monitoring", system(audit={"valid": False}, audit_events=events), None)
    assert (out.data["chain_intact"], out.data["failed_logins"]) == (False, 6)
    assert len(out.warnings) == 2


def test_resource_monitoring_names_what_runs_short() -> None:
    data = system()
    data.parts["resources"] = {**data.parts["resources"], "disk_free_bytes": 5e9, "load_1m": 9.0}
    out = run("resource_monitoring", data, None)
    assert out.data["tight"] == ["processor", "disk"]


def test_notifications_surface_rules_that_cannot_be_checked() -> None:
    notes = [
        {"severity": "critical", "category": "risk", "is_read": False, "title": "Stop"},
        {"severity": "info", "category": "risk", "is_read": True, "title": "Fine"},
    ]
    rules = [{"instrument": "TCS.NS", "condition_type": "price_above", "is_active": True, "last_error": "no data"}]
    out = run("notification_management", system(notifications=notes, rules=rules), None)
    assert (out.data["unread"], out.data["noisiest"]) == (1, "risk")
    assert out.data["failing_rules"][0]["instrument"] == "TCS.NS"
    assert "serious" in out.summary


def test_system_health_is_degraded_when_requests_fail() -> None:
    out = run("system_health", system(metrics={"http_requests": 100.0, "http_server_errors": 5.0}), None)
    assert (out.data["status"], out.data["error_share"]) == ("degraded", 0.05)
    assert run("system_health", system(), None).data["status"] == "ok"
