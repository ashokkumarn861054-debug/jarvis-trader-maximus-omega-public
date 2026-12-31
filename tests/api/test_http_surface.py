"""Headers, limits, errors, health checks, and the documentation page."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from starlette.websockets import WebSocketDisconnect

from apps.api.middleware import CONTENT_SECURITY_POLICY, client_address, is_own_name, parse_networks
from core.exceptions import ApexError
from infrastructure.database.models import AuditLogRecord
from services.jobs.leases import JobLeases
from services.jobs.worker import BackgroundWorker, Job
from tests.support.database import memory_database
from tests.support.market import Clock
from tests.support.server import SHARE, Server, running_server


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path) as running:
        yield running


def test_every_answer_has_security_headers(server: Server) -> None:
    for path in ("/api/v1/health", "/api/v1/auth/me", "/api/v1/nothing-here", "/", "/api/docs"):
        headers = server.client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff", path
        assert headers["x-frame-options"] == "DENY"
        assert headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        # Push-to-talk works on our own pages. Everything else that a page could ask for stays closed.
        assert headers["permissions-policy"] == (
            "camera=(), microphone=(self), on-device-speech-recognition=(self), geolocation=(), payment=()"
        )
        assert re.fullmatch(r"[A-Za-z0-9_-]{8,64}", headers["x-trace-id"])
    assert "unsafe" not in CONTENT_SECURITY_POLICY


def test_a_request_identifier_is_kept_only_when_it_is_safe(server: Server) -> None:
    kept = server.client.get("/api/v1/health", headers={"X-Trace-ID": "abcDEF-123_456"})
    assert kept.headers["x-trace-id"] == "abcDEF-123_456"
    replaced = server.client.get("/api/v1/health", headers={"X-Trace-ID": "bad id <script>"})
    assert "<" not in replaced.headers["x-trace-id"]


@pytest.mark.parametrize(
    ("host", "own"),
    [
        ("127.0.0.1:8000", True), ("localhost:8000", True), ("[::1]:8000", True), ("192.168.1.20:8000", True),
        ("app.localhost", True), ("Desk-PC:8000", True), ("desk-pc.local", True), ("", True),
        ("attacker.example:8000", False), ("127.0.0.1.attacker.example", False), ("localhost.attacker.example", False),
        ("desk-pc.attacker.example", False), ("notlocalhost", False),
    ],
)  # fmt: skip
def test_a_name_that_a_website_could_make_up_is_told_apart(host: str, own: bool) -> None:
    assert is_own_name(host, {"desk-pc", "desk-pc.local"}) is own


def test_a_website_cannot_pass_itself_off_as_this_server(tmp_path: Path) -> None:
    """A name that leads to 127.0.0.1 would otherwise let the scripts of that site make the first account here."""
    with running_server(tmp_path, env="development", port=8000) as server:
        foreign = {"Host": "attacker.example:8000", "Origin": "http://attacker.example:8000"}
        body = {"email": "thief@example.test", "password": "long enough words 7"}
        refused = server.client.post("/api/v1/auth/register", json=body, headers=foreign)
        assert refused.status_code == 403 and "http://127.0.0.1:8000" in refused.text
        assert refused.headers["X-Frame-Options"] == "DENY"
        assert server.client.get("/", headers=foreign).status_code == 403
        with pytest.raises(WebSocketDisconnect), server.client.websocket_connect(
            f"/api/v1/ws/stream/{SHARE}", headers=foreign
        ):  # fmt: skip
            pass
        own = {"Host": "127.0.0.1:8000"}
        assert server.client.get("/api/v1/health", headers=own).status_code == 200
        assert server.client.post("/api/v1/auth/register", json=body, headers=own).status_code in (200, 201)
    with running_server(tmp_path / "named", env="development", allowed_hosts=("desk.example",)) as server:
        assert server.client.get("/api/v1/health", headers={"Host": "desk.example"}).status_code == 200
        assert server.client.get("/api/v1/health", headers={"Host": "other.example"}).status_code == 400


def test_no_other_website_may_call_this_server_from_the_start(server: Server) -> None:
    answer = server.client.get("/api/v1/health", headers={"Origin": "http://localhost:3000"})
    assert "access-control-allow-origin" not in answer.headers


def test_answers_about_accounts_are_never_cached(server: Server) -> None:
    assert server.client.get("/api/v1/auth/config").headers["cache-control"] == "no-store"


def test_too_many_requests_are_refused_but_health_checks_are_not(tmp_path: Path) -> None:
    with running_server(tmp_path, rate_limit_per_minute=5) as server:
        codes = [server.client.get("/api/v1/auth/config").status_code for _ in range(7)]
        assert codes == [200] * 5 + [429] * 2
        refused = server.client.get("/api/v1/auth/config")
        assert int(refused.headers["retry-after"]) >= 1
        assert refused.headers["x-content-type-options"] == "nosniff"
        assert server.client.get("/api/v1/health").status_code == 200


def test_a_large_request_is_refused_before_it_is_read(server: Server) -> None:
    person = server.person()
    answer = person.post("/demo/journal", {"note": "x" * 1_200_000})
    assert answer.status_code == 413
    assert answer.json()["error"] == "PAYLOAD_TOO_LARGE"

    def endless() -> Iterator[bytes]:
        # No length is declared, so the limit has to be applied while reading.
        for _ in range(40):
            yield b"x" * 100_000

    streamed = person.request("POST", "/demo/journal", content=endless(), headers={"Content-Type": "application/json"})
    assert streamed.status_code == 413


def _scope(peer: str, forwarded: str | None = None) -> dict[str, object]:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return {"type": "http", "client": (peer, 1234), "headers": headers}


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        # A caller cannot choose its own address by sending the header.
        ("203.0.113.9", "1.2.3.4", "203.0.113.9"),
        ("10.0.0.5", "198.51.100.7", "198.51.100.7"),
        # Only the part added by the trusted proxy counts.
        ("10.0.0.5", "1.1.1.1, 198.51.100.7", "198.51.100.7"),
        ("10.0.0.5", "198.51.100.7, 10.0.0.9", "198.51.100.7"),
        ("10.0.0.5", "not-an-address", "10.0.0.5"),
        ("10.0.0.5", None, "10.0.0.5"),
    ],
)
def test_the_callers_address_behind_a_proxy(peer: str, forwarded: str | None, expected: str) -> None:
    assert client_address(_scope(peer, forwarded), parse_networks(["10.0.0.0/8"])) == expected


def test_a_bug_gives_a_reference_and_no_details(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(server.container.accounts, "preferences", explode)
    answer = server.person().get("/preferences")
    assert answer.status_code == 500
    assert "secret internal detail" not in answer.text
    assert answer.headers["x-trace-id"] in answer.json()["detail"]


# Health -------------------------------------------------------------------------------------------------------


def test_health_is_cheap_public_and_honest(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """In the earlier release each public health check re-read the whole audit log."""

    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a health check must not verify the audit chain")

    monkeypatch.setattr(server.container.db, "verify_audit", never)
    body = server.client.get("/api/v1/health").json()
    assert body["status"] == "ok"
    assert body["audit_chain_valid"] is True
    assert body["live_trading_enabled"] is False
    assert server.client.get("/api/v1/ready").status_code == 200


def test_a_changed_audit_entry_is_noticed(server: Server) -> None:
    person = server.person()
    person.post("/demo/emergency-stop", {"active": True})
    with server.container.db.session() as db:
        row = db.query(AuditLogRecord).filter_by(event_type="EMERGENCY_STOP_UPDATED").one()
        row.payload_json = {**row.payload_json, "active": False}
    assert server.container.check_audit().valid is False
    assert server.client.get("/api/v1/health").json()["status"] == "degraded"
    assert server.client.get("/api/v1/ready").status_code == 503
    assert person.get("/audit/verify").json()["audit_chain_valid"] is False


def test_metrics_need_a_token_when_one_is_set(tmp_path: Path) -> None:
    with running_server(tmp_path, metrics_token="metrics-token-value") as server:  # noqa: S106
        assert server.client.get("/api/v1/metrics").status_code == 403
        wrong = server.client.get("/api/v1/metrics", headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 403
        right = server.client.get("/api/v1/metrics", headers={"Authorization": "Bearer metrics-token-value"})
        assert "http_requests_total" in right.text
        assert "live_trading_enabled 0" in right.text


def test_metrics_never_contain_addresses_with_identifiers(server: Server) -> None:
    person = server.person()
    order = person.post("/demo/orders", server.order()).json()["order_id"]
    person.get(f"/demo/orders/{order}/fills")
    text = server.client.get("/api/v1/metrics").text
    assert order not in text
    assert "/api/v1/demo/orders/{order_id}/fills" in text


# Documentation page -------------------------------------------------------------------------------------------


def test_the_documentation_page_works_under_the_content_policy(server: Server) -> None:
    """The framework's own page loads scripts from another site, which the policy blocks, so it was blank."""
    page = server.client.get("/api/docs")
    assert page.status_code == 200
    assert "http" not in " ".join(re.findall(r'(?:src|href)="([^"]+)"', page.text))
    assert not re.search(r"<script(?![^>]*\bsrc=)", page.text)
    for source in re.findall(r'(?:src|href)="(/[^"]+)"', page.text):
        assert server.client.get(source).status_code == 200, source
    described = server.client.get("/api/openapi.json").json()
    assert "/api/v1/demo/orders" in described["paths"]


def test_no_request_leaves_out_an_unknown_field_in_silence(server: Server) -> None:
    """A misspelled "stoploss" was dropped, and the order went on without it."""
    described = server.client.get("/api/openapi.json").json()
    names, open_ones = described["components"]["schemas"], []
    for path, methods in described["paths"].items():
        for how in methods.values():
            schema = how.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
            for part in [schema, *schema.get("anyOf", [])]:
                if "$ref" in part and names[part["$ref"].split("/")[-1]].get("additionalProperties") is not False:
                    open_ones.append(path)
    assert open_ones == []
    person = server.person()
    for path in ("/demo/orders/preview", "/demo/orders"):
        answer = person.post(path, {**server.order(), "stoploss": 980.0})
        assert answer.status_code == 422
        assert answer.json()["fields"] == [{"field": "stoploss", "problem": "There is no field with this name"}]
    assert person.get("/demo/orders").json() == []


# Background worker --------------------------------------------------------------------------------------------


def test_the_worker_fills_waiting_orders_and_sends_alerts(server: Server) -> None:
    person = server.person()
    waiting = person.post("/demo/orders", server.order(order_type="LIMIT", limit_price=990.0)).json()
    assert waiting["status"] == "PENDING"
    person.post("/monitors", {"instrument": SHARE, "condition_type": "price_below", "target": 995})
    server.provider.set_price(SHARE, 985.0, 985.2)
    server.container.market_data.clear_cache()
    done = server.container.worker.run_due()
    assert done["alerts"] == "1 alerts sent"
    assert person.get("/demo/orders").json()[0]["status"] == "FILLED"
    assert person.get("/notifications/unread-count").json()["unread"] >= 1
    # Nothing is due again until the interval has passed.
    assert server.container.worker.run_due() == {}


def test_two_workers_never_run_the_same_job_at_once() -> None:
    clock, db = Clock(), memory_database()
    first, second = JobLeases(db, "first", clock), JobLeases(db, "second", clock)
    assert first.acquire("job", lease_seconds=60)
    assert not second.acquire("job", lease_seconds=60)
    clock.advance(seconds=61)
    assert second.acquire("job", lease_seconds=60), "a crashed worker's lease runs out"
    first.release("job", ok=True)
    assert not first.acquire("job", lease_seconds=60), "a late worker cannot release someone else's lease"
    second.release("job", ok=False, detail="it broke")
    assert second.status()[0]["failures"] == 1


def test_one_failing_job_does_not_stop_the_others() -> None:
    def broken() -> str:
        raise ApexError("a source is down")

    def buggy() -> str:
        raise ValueError("a bug")

    leases = JobLeases(memory_database(), "worker", Clock())
    worker = BackgroundWorker(
        leases, [Job("broken", 1, 60, broken), Job("buggy", 1, 60, buggy), Job("fine", 1, 60, lambda: "done")]
    )
    assert worker.run_due() == {"broken": "a source is down", "buggy": "ValueError", "fine": "done"}
    assert {s["name"]: s["last_status"] for s in leases.status()} == {
        "broken": "failed",
        "buggy": "failed",
        "fine": "ok",
    }


def test_the_worker_starts_and_stops_with_the_application(tmp_path: Path) -> None:
    with running_server(tmp_path, worker_enabled=True) as server:
        assert server.container.worker.running
        assert server.client.get("/api/v1/health").json()["worker"] == "running"
        container = server.container
    assert not container.worker.running


def test_errors_are_json_with_a_code(server: Server) -> None:
    person = server.person()
    for path, status, code in [
        ("/markets/quote/NOT-REAL-XYZ", 400, "INVALID_REQUEST"),
        ("/markets/quote/TCS.NS", 503, "NO_MARKET_DATA"),
        ("/research/experiments/none", 404, "NOT_FOUND"),
        ("/markets/ohlcv/RELIANCE.NS?count=0", 422, "VALIDATION_ERROR"),
    ]:
        answer = person.get(path)
        assert (answer.status_code, answer.json()["error"]) == (status, code), answer.text
        json.dumps(answer.json(), allow_nan=False)
