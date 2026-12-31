"""Registering, signing in, cookies, sessions, preferences, export, and deletion."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from core.exceptions import ConfigurationError, SecurityError
from core.security.guards import safe_join_path
from infrastructure.database.models import ScreenshotRecord, UserRecord
from services.accounts.service import owned_tables
from tests.support.server import PASSWORD, SHARE, Server, running_server, test_settings

WRITE = {"X-Apex-Client": "web"}


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path, login_max_failures=3) as running:
        yield running


def register(server: Server, email: str = "new@example.test", **extra: object) -> dict[str, object]:
    answer = server.client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD, **extra})
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def test_register_and_sign_in_return_a_working_token(server: Server) -> None:
    made = register(server, " New@Example.TEST ")
    assert made["email"] == "new@example.test"
    signed_in = server.client.post("/api/v1/auth/login", json={"email": "NEW@example.test", "password": PASSWORD})
    token = signed_in.json()["access_token"]
    me = server.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["user_id"] == made["user_id"]
    assert me["live_trading_enabled"] is False
    assert register(server, "second@example.test")["role"] == "trader"


@pytest.mark.parametrize(
    "email", ["no-at-sign", "two@@example.test", "a@nodot", "@example.test", "sp ace@example.test"]
)
def test_a_bad_address_is_refused(server: Server, email: str) -> None:
    answer = server.client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert answer.status_code in (400, 422)


def test_the_same_address_cannot_register_twice(server: Server) -> None:
    register(server)
    again = server.client.post("/api/v1/auth/register", json={"email": "NEW@example.test", "password": PASSWORD})
    assert again.status_code == 409


def test_a_rejected_request_never_repeats_the_password(server: Server) -> None:
    answer = server.client.post("/api/v1/auth/register", json={"email": "a@b.co", "password": "short"})
    assert answer.status_code == 422
    assert "short" not in answer.text.replace("at least", "")
    assert answer.json()["fields"][0]["field"] == "password"


def test_an_unknown_account_and_a_wrong_password_look_the_same(server: Server) -> None:
    register(server)
    wrong = server.client.post("/api/v1/auth/login", json={"email": "new@example.test", "password": "wrong password"})
    unknown = server.client.post("/api/v1/auth/login", json={"email": "who@example.test", "password": "wrong password"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_guessing_passwords_is_slowed_down(server: Server) -> None:
    register(server)
    bad = {"email": "new@example.test", "password": "wrong password"}
    codes = [server.client.post("/api/v1/auth/login", json=bad).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 429, 429]
    right = server.client.post("/api/v1/auth/login", json={"email": "new@example.test", "password": PASSWORD})
    assert right.status_code == 429
    # Someone else at the same address is not affected by one account's failures.
    register(server, "other@example.test")
    other = server.client.post("/api/v1/auth/login", json={"email": "other@example.test", "password": PASSWORD})
    assert other.status_code == 200


# The page's cookie -------------------------------------------------------------------------------------------


def test_the_page_gets_a_cookie_that_scripts_cannot_read(server: Server) -> None:
    body = {"email": "web@example.test", "password": PASSWORD, "cookie": True}
    answer = server.client.post("/api/v1/auth/register", json=body)
    assert "access_token" not in answer.json()
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert server.client.get("/api/v1/auth/me").json()["signed_in_with"] == "cookie"


def test_a_change_with_the_cookie_needs_the_page_header_and_the_same_site(server: Server) -> None:
    """The browser sends the cookie on its own, so another site could otherwise make changes."""
    server.client.post(
        "/api/v1/auth/register", json={"email": "web@example.test", "password": PASSWORD, "cookie": True}
    )
    stop = {"active": True}
    plain = server.client.post("/api/v1/demo/emergency-stop", json=stop)
    assert plain.status_code == 403
    foreign = {**WRITE, "Origin": "https://attacker.example"}
    assert server.client.post("/api/v1/demo/emergency-stop", json=stop, headers=foreign).status_code == 403
    own = {**WRITE, "Origin": "http://testserver"}
    assert server.client.post("/api/v1/demo/emergency-stop", json=stop, headers=own).status_code == 200
    assert server.client.get("/api/v1/demo/account").json()["emergency_stop"] is True


def test_the_cookie_is_secure_when_the_site_uses_https(server: Server) -> None:
    body = {"email": "web@example.test", "password": PASSWORD, "cookie": True}
    answer = server.client.post("https://testserver/api/v1/auth/register", json=body)
    assert "secure" in answer.headers["set-cookie"].lower()
    assert answer.headers["strict-transport-security"].startswith("max-age=")


def test_signing_out_everywhere_ends_every_session(server: Server) -> None:
    person = server.person("leaver")
    assert person.post("/auth/logout").status_code == 200
    assert person.get("/auth/me").status_code == 200, "signing out one browser leaves the others"
    assert person.post("/auth/logout?everywhere=true").status_code == 200
    assert person.get("/auth/me").json()["error"] == "TOKEN_REVOKED"


def test_changing_the_password_ends_other_sessions_and_needs_the_old_one(server: Server) -> None:
    person = server.person("changer")
    wrong = person.put("/auth/password", {"current_password": "not this", "new_password": "a new password"})
    assert wrong.status_code == 401
    done = person.put("/auth/password", {"current_password": PASSWORD, "new_password": "a new password"})
    assert done.status_code == 200
    assert person.get("/auth/me").status_code == 401
    fresh = {"Authorization": f"Bearer {done.json()['access_token']}"}
    assert server.client.get("/api/v1/auth/me", headers=fresh).status_code == 200
    old = server.client.post("/api/v1/auth/login", json={"email": person.email, "password": PASSWORD})
    assert old.status_code == 401


@pytest.mark.parametrize(
    "header", ["Basic abc", "Bearer", "Bearer ", "Bearer x.y", "Token abc", "Bearer " + "a" * 9000]
)
def test_a_broken_authorization_header_is_a_clean_refusal(server: Server, header: str) -> None:
    answer = server.client.get("/api/v1/auth/me", headers={"Authorization": header})
    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == "Bearer"


# Who may register ---------------------------------------------------------------------------------------------


def test_the_administrator_is_made_at_the_computer_itself(tmp_path: Path) -> None:
    """Whoever is first becomes the administrator. On an open network that must not be a stranger."""
    with running_server(tmp_path) as server:

        def caller(address: str) -> TestClient:
            return TestClient(server.client.app, client=(address, 50_000))

        body = {"email": "first@example.test", "password": PASSWORD}
        for stranger in ("192.168.1.77", "::ffff:192.168.1.77", "2001:db8::7"):
            refused = caller(stranger).post("/api/v1/auth/register", json=body)
            assert refused.status_code == 403 and "manage_users create" in refused.text
        assert caller("::ffff:127.0.0.1").post("/api/v1/auth/register", json=body).status_code == 200
        # Once there is an administrator, others may register as traders where the operator leaves that open.
        second = caller("192.168.1.77").post(
            "/api/v1/auth/register", json={"email": "second@example.test", "password": PASSWORD}
        )
        assert second.status_code == 200 and second.json()["role"] == "trader"


def test_registration_can_be_closed_by_the_operator(tmp_path: Path) -> None:
    with running_server(tmp_path, registration_open=False) as server:
        assert server.client.get("/api/v1/auth/config").json()["registration_open"] is False
        answer = server.client.post("/api/v1/auth/register", json={"email": "a@b.co", "password": PASSWORD})
        assert answer.status_code == 403
        # The operator's command line still works.
        assert server.container.accounts.register("a@b.co", PASSWORD, force=True).role == "admin"


def test_private_use_prices_allow_one_account_only(tmp_path: Path) -> None:
    """Upstox allows its prices to be used by the account holder only, not shown to other people."""
    with running_server(tmp_path, upstox_private_use=True) as server:
        register(server, "only@example.test")
        assert server.client.get("/api/v1/auth/config").json()["registration_open"] is False
        second = server.client.post("/api/v1/auth/register", json={"email": "two@example.test", "password": PASSWORD})
        assert second.status_code == 403
        assert "private use" in second.json()["detail"]


# Preferences, limits, export, and deletion --------------------------------------------------------------------


def test_preferences_are_checked_and_kept(server: Server) -> None:
    person = server.person("chooser")
    assert person.get("/preferences").json()["default_instrument"] == "NIFTY50"
    saved = person.put(
        "/preferences", {"watchlist": ["reliance.ns", "TCS.NS", "RELIANCE.NS"], "default_timeframe": "h1"}
    )
    assert saved.status_code == 200, saved.text
    now = person.get("/preferences").json()
    assert now["watchlist"] == ["RELIANCE.NS", "TCS.NS"]
    assert now["default_timeframe"] == "H1"
    assert person.put("/preferences", {"watchlist": ["NOT-REAL-XYZ"]}).status_code == 400
    assert person.put("/preferences", {"default_risk_pct": 0.5}).status_code == 422
    assert person.get("/preferences").json() == now


def test_own_limits_can_only_be_stricter(server: Server) -> None:
    person = server.person("careful")
    loose = person.put("/risk/limits", {"limits": {"max_open_positions": 500, "max_risk_per_trade_pct": 0.005}})
    assert loose.status_code == 200, loose.text
    in_force = person.get("/risk/policy").json()["in_force"]
    assert in_force["max_open_positions"] == 10
    assert in_force["max_risk_per_trade_pct"] == 0.005
    # 10 shares risk about 300 rupees, which is allowed. 200 shares risk about 6,000, over half a percent.
    assert person.post("/demo/orders", server.order(10)).status_code == 200
    refused = person.post("/demo/orders", server.order(200))
    assert refused.status_code == 422
    assert person.put("/risk/limits", {"limits": {"nonsense": 1}}).status_code == 400


def test_the_export_has_everything_except_secrets(server: Server) -> None:
    person = server.person("exporter")
    person.post("/demo/orders", server.order())
    key = person.post("/keys", {"name": "export key", "scopes": "read"}).json()["api_key"]
    answer = person.get("/history/export")
    data = answer.json()
    assert data["orders_count"] == 1
    assert data["tables"]["api_keys"][0]["name"] == "export key"
    assert key not in answer.text
    assert "password_hash" not in answer.text
    assert "key_hash" not in answer.text
    assert {"users", "demo_orders", "paper_fills", "account_ledger"} <= set(data["tables"])


def test_deleting_an_account_leaves_no_rows_and_no_files(server: Server) -> None:
    """In the earlier release the encrypted chart images stayed on the disk."""
    person, keeper = server.person("goner"), server.person("keeper")
    for who in (person, keeper):
        who.post("/demo/orders", server.order())
        who.post("/monitors", {"instrument": SHARE, "condition_type": "price_above", "target": 2000})
        who.put("/preferences", {"default_timeframe": "H1"})
        name = f"{who.user_id}.bin"
        safe_join_path(server.container.settings.storage_dir, name).write_bytes(b"encrypted")
        with server.container.db.session() as db:
            db.add(
                ScreenshotRecord(
                    id=f"scr_{who.user_id}", user_id=who.user_id, storage_filename=name, mime_type="image/png",
                    sha256="0" * 64, size_bytes=9,
                )
            )  # fmt: skip
    folder = server.container.settings.storage_dir

    assert person.delete("/auth/account", json={"password": "not the password"}).status_code == 401
    assert person.get("/auth/me").status_code == 200
    assert person.delete("/auth/account", json={"password": PASSWORD}).status_code == 200
    assert person.get("/auth/me").status_code == 401
    assert sorted(p.name for p in folder.iterdir()) == [f"{keeper.user_id}.bin"]
    with server.container.db.read_session() as db:
        assert db.get(UserRecord, person.user_id) is None
        for table in owned_tables():
            count = select(func.count()).select_from(table).where(table.c.user_id == person.user_id)
            assert db.execute(count).scalar_one() == 0, table.name
    assert len(keeper.get("/demo/orders").json()) == 1
    assert server.container.check_audit().valid


def test_the_audit_log_never_holds_an_email_address(server: Server) -> None:
    person = server.person("private")
    server.client.post("/api/v1/auth/login", json={"email": person.email, "password": "wrong password"})
    server.client.post("/api/v1/auth/login", json={"email": person.email, "password": PASSWORD})
    text = person.get("/audit/logs?limit=500").text
    assert "USER_LOGIN" in text
    assert person.email not in text


# Starting safely ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize("secret", ["short", "replace-with-a-long-random-secret-value-now", "x" * 64])
def test_a_public_server_does_not_start_with_a_weak_secret(tmp_path: Path, environment: str, secret: str) -> None:
    with pytest.raises(ConfigurationError):
        test_settings(tmp_path, env=environment, secret_key=secret)


def test_paths_cannot_leave_the_storage_folder(tmp_path: Path) -> None:
    with pytest.raises(SecurityError):
        safe_join_path(tmp_path, "../outside")
