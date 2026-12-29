"""Every route checks who is calling, and an API key can never do more than it was given."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from apps.api.deps import Requires
from apps.api.main import ROUTERS
from tests.support.server import PASSWORD, SHARE, Server, running_server

#: The only routes anyone may call. Adding one here is a decision, not an accident.
PUBLIC = {
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/ready"),
    ("GET", "/api/v1/metrics"),
    ("GET", "/api/v1/auth/config"),
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/login"),
}
READ_ONLY_CHANGES = {
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/notifications/read"),
}


def declared_routes() -> list[tuple[str, str, str | None]]:
    """Every HTTP route with the permission it declares."""
    out = []
    for module in ROUTERS:
        for route in module.router.routes:
            methods = getattr(route, "methods", None)
            if not methods:
                continue
            scopes = [d.call.scope for d in route.dependant.dependencies if isinstance(d.call, Requires)]
            assert len(scopes) <= 1, f"{route.path} declares more than one permission"
            out += [(m, route.path, scopes[0] if scopes else None) for m in methods if m not in ("HEAD", "OPTIONS")]
    return out


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    with running_server(tmp_path_factory.mktemp("permissions")) as running:
        yield running


def test_every_route_declares_a_permission_or_is_listed_as_public() -> None:
    unprotected = {(method, path) for method, path, scope in declared_routes() if scope is None}
    assert unprotected == PUBLIC


def test_nothing_that_changes_data_accepts_the_read_permission() -> None:
    changes = {(m, p) for m, p, scope in declared_routes() if m != "GET" and scope == "read"}
    assert changes == READ_ONLY_CHANGES


def test_every_protected_route_refuses_a_caller_without_credentials(server: Server) -> None:
    for method, path, scope in declared_routes():
        if scope is None:
            continue
        address = path
        for name in ("symbol", "order_id", "key_id", "user_id", "rule_id", "dataset_id", "experiment_id", "version_id"):
            address = address.replace("{" + name + "}", "x")
        for extra in ("agent_id", "run_id", "session_id", "analysis_id", "instrument", "event_id", "screenshot_id"):
            address = address.replace("{" + extra + "}", "x")
        for broker in ("account_id", "stop_id"):
            address = address.replace("{" + broker + "}", "x")
        assert "{" not in address, address
        answer = server.client.request(method, address, json={})
        assert answer.status_code == 401, (method, path, answer.status_code)
        assert answer.json()["error"] == "NOT_AUTHENTICATED"


def test_a_read_only_key_cannot_trade_stop_trading_or_make_keys(server: Server) -> None:
    """In the earlier release a read-only key could do all three."""
    owner = server.person("reader")
    key = owner.key("read")
    assert key.get(f"/markets/quote/{SHARE}").status_code == 200

    attempts: list[tuple[str, str, Any]] = [
        ("POST", "/demo/orders", server.order()),
        ("POST", "/demo/orders/preview", server.order()),
        ("POST", "/demo/emergency-stop", {"active": True}),
        ("POST", "/demo/account/reset", {"starting_balance": 5000}),
        ("POST", "/keys", {"name": "stronger", "scopes": "read,analyze,demo"}),
        ("POST", "/keys", {"name": "admin", "scopes": "admin"}),
        ("PUT", "/risk/limits", {"limits": {"max_open_positions": 50}}),
        ("PUT", "/preferences", {"default_timeframe": "H1"}),
        ("POST", "/research/backtest", {"instrument": SHARE}),
        ("GET", "/admin/users", None),
        ("GET", "/admin/audit", None),
        ("GET", "/history/export", None),
        ("DELETE", "/auth/account", {"password": "x"}),
    ]
    for method, path, body in attempts:
        answer = key.request(method, path, json=body)
        assert answer.status_code == 403, (method, path, answer.text)
        assert answer.json()["error"] == "PERMISSION_DENIED"

    assert owner.get("/demo/orders").json() == []
    assert owner.get("/demo/account").json()["emergency_stop"] is False
    assert len(owner.get("/keys").json()) == 1


def test_a_trading_key_can_trade_but_not_change_the_account(server: Server) -> None:
    key = server.person("keytrader").key("read,demo")
    placed = key.post("/demo/orders", server.order())
    assert placed.status_code == 200, placed.text
    assert placed.json()["status"] == "FILLED"
    assert key.post("/keys", {"name": "another", "scopes": "read"}).status_code == 403
    assert key.put("/risk/limits", {"limits": {"max_open_positions": 50}}).status_code == 403
    assert key.post("/research/backtest", {"instrument": SHARE}).status_code == 403


@pytest.mark.parametrize(
    "scopes", ["admin", "manage", "read,manage", ["read", "admin"], "root", "", "READ ,, everything"]
)
def test_a_key_with_an_unknown_or_account_permission_is_refused(server: Server, scopes: Any) -> None:
    owner = server.person(f"asker-{uuid4().hex}")
    answer = owner.post("/keys", {"name": "key", "scopes": scopes})
    assert answer.status_code in (400, 403), answer.text
    assert owner.get("/keys").json() == []


def test_a_viewer_can_look_but_not_trade_or_hold_a_trading_key(server: Server) -> None:
    viewer = server.person("viewer", role="viewer")
    assert viewer.get("/demo/portfolio").status_code == 200
    assert viewer.post("/demo/orders", server.order()).status_code == 403
    assert viewer.post("/keys", {"name": "key", "scopes": "demo"}).status_code == 403
    assert viewer.post("/keys", {"name": "key", "scopes": "read"}).status_code == 200


def test_a_key_loses_power_when_its_owner_does(server: Server) -> None:
    admin = server.person("chief", role="admin")
    owner = server.person("demoted")
    key = owner.key("read,demo")
    changed = admin.put(f"/admin/users/{owner.user_id}", {"role": "viewer"})
    assert changed.status_code == 200
    assert key.post("/demo/orders", server.order()).status_code == 403
    assert key.get("/demo/portfolio").status_code == 200
    # The owner's sessions end, so that the old role cannot be used from an open page.
    assert owner.get("/auth/me").json()["error"] == "TOKEN_REVOKED"

    admin.put(f"/admin/users/{owner.user_id}", {"active": False})
    assert key.get("/demo/portfolio").status_code == 401


def test_a_revoked_or_expired_key_stops_working(server: Server) -> None:
    owner = server.person("revoker")
    key = owner.key("read")
    key_id = owner.get("/keys").json()[0]["key_id"]
    assert owner.delete(f"/keys/{key_id}").status_code == 200
    assert key.get("/auth/me").json()["error"] == "INVALID_API_KEY"

    short = owner.key("read", expires_in_days=1)
    assert short.get("/auth/me").status_code == 200
    server.clock.advance(days=2)
    assert short.get("/auth/me").json()["error"] == "API_KEY_EXPIRED"
    server.clock.advance(days=-2)


def test_one_person_cannot_touch_what_belongs_to_another(server: Server) -> None:
    owner, other = server.person("owner"), server.person("other")
    order = owner.post("/demo/orders", server.order()).json()["order_id"]
    alert = owner.post("/monitors", {"instrument": SHARE, "condition_type": "price_above", "target": 2000}).json()
    key = owner.post("/keys", {"name": "mine", "scopes": "read"}).json()["key_id"]
    for method, path, body in [
        ("POST", f"/demo/orders/{order}/close", None),
        ("POST", f"/demo/orders/{order}/journal", {"note": "mine now"}),
        ("PUT", f"/demo/orders/{order}/protection", {"stop_loss": 1.0}),
        ("DELETE", f"/monitors/{alert['rule_id']}", None),
        ("DELETE", f"/keys/{key}", None),
    ]:
        assert other.request(method, path, json=body).status_code == 404, path
    assert other.get(f"/demo/orders/{order}/fills").json() == []
    assert other.get("/monitors").json() == []
    assert owner.get("/demo/orders").json()[0]["status"] == "FILLED"


def test_the_audit_log_shows_each_person_only_their_own_events(server: Server) -> None:
    """In the earlier release everyone saw everyone's events."""
    first, second = server.person("audited"), server.person("curious")
    first.post("/demo/emergency-stop", {"active": True, "reason": "private reason"})
    mine = second.get("/audit/logs?limit=500")
    assert {e["actor_id"] for e in mine.json()} == {second.user_id}
    assert "private reason" not in mine.text
    assert second.get("/admin/audit").status_code == 403
    assert any(e["event_type"] == "EMERGENCY_STOP_UPDATED" for e in first.get("/audit/logs").json())


def test_an_administrator_sees_everything_but_the_last_one_cannot_be_removed(tmp_path: Path) -> None:
    with running_server(tmp_path) as server:
        # The first account on a server is its administrator.
        first = server.client.post(
            "/api/v1/auth/register", json={"email": "first@example.test", "password": PASSWORD}
        ).json()
        assert first["role"] == "admin"
        second = server.person("second")
        headers = {"Authorization": f"Bearer {first['access_token']}"}
        users = server.client.get("/api/v1/admin/users", headers=headers).json()
        assert [u["role"] for u in users] == ["admin", "trader"]
        refused = server.client.put(f"/api/v1/admin/users/{first['user_id']}", json={"role": "viewer"}, headers=headers)
        assert refused.status_code == 409
        events = server.client.get("/api/v1/admin/audit", headers=headers).json()
        assert second.user_id in {e["actor_id"] for e in events}
