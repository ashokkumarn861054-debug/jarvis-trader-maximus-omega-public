"""Broker accounts and orders through the web interface, on a pretend broker with Upstox's message shapes."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.security import totp
from services.execution.gateway.authorizations import PHRASE
from tests.support.broker import KEY, SECRET, TOKEN
from tests.support.server import PASSWORD, SHARE, Person, Server, running_server

LIVE = {
    "broker": "upstox", "environment": "live", "label": "Family account",
    "credentials": {"api_key": "app-key", "api_secret": SECRET},
}  # fmt: skip
BOUNDS = {
    "max_order_value": 20_000, "max_day_value": 50_000, "max_orders": 5, "max_quantity": 20, "symbols": [SHARE],
    "phrase": PHRASE,
}  # fmt: skip


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path, with_broker=True, live_trading_enabled=True) as made:
        assert made.broker is not None
        made.broker.prices[KEY] = (999.9, 1000.1)
        yield made


@pytest.fixture
def alice(server: Server) -> Person:
    return server.person("alice")


class Phone:
    """An authenticator app: it knows the key from the setup page and shows a new code every thirty seconds."""

    def __init__(self, person: Person) -> None:
        self.person = person
        made = person.post("/auth/second-step", {"password": PASSWORD})
        assert made.status_code == 200, made.text
        self.setup = made.json()
        text = self.setup["secret"].replace(" ", "")
        self.secret = base64.b32decode(text + "=" * (-len(text) % 8))
        assert person.post("/auth/second-step/confirm", {"code": self.code()}).json()["enabled"] is True

    def code(self) -> str:
        """The next code: each works once, so the clock moves on by one step."""
        clock = self.person.server.clock
        clock.advance(seconds=30)
        self.person.server.provider.set_price(SHARE, 999.9, 1000.1)
        self.person.server.container.market_data.clear_cache()
        return totp.code_at(self.secret, int(clock.now.timestamp()) // 30)

    def proof(self) -> dict[str, str]:
        return {"password": PASSWORD, "code": self.code()}


def sign_in(person: Person, account_id: str) -> httpx.Response:
    """Go to the broker's page and come back, as a browser does."""
    begun = person.post(f"/brokers/accounts/{account_id}/sign-in").json()
    address = httpx.URL(begun["address"])
    assert address.host == "api.upstox.com" and begun["redirect_address"].endswith("/brokers/callback")
    return person.post("/brokers/sign-in", {"state": address.params["state"], "answer": {"code": "one-time-code"}})


def connect(person: Person, phone: Phone) -> dict[str, Any]:
    made = person.post("/brokers/accounts", {**LIVE, **phone.proof()})
    assert made.status_code == 200, made.text
    assert made.json()["sign_in_needed"] is True
    back = sign_in(person, made.json()["id"])
    assert back.status_code == 200, back.text
    return dict(back.json())


def paper(person: Person, **extra: Any) -> tuple[bool, str]:
    """Try a paper order. Returns whether it was placed, and why not."""
    answer = person.post("/demo/orders", person.server.order(**extra))
    assert answer.status_code in (200, 422), answer.text
    return answer.status_code == 200, " ".join(answer.json().get("reasons", []))


def order(server: Server, account_id: str, quantity: float = 10, **extra: Any) -> dict[str, Any]:
    return {**server.order(quantity, stop_loss=980.0), "account_id": account_id, **extra}


def test_the_catalog_names_every_broker_and_never_claims_more_than_was_proved(alice: Person) -> None:
    found = alice.get("/brokers").json()
    names = {b["id"] for b in found["brokers"]}
    assert {"upstox", "zerodha", "alpaca", "oanda", "interactive_brokers", "groww", "angel_one", "saxo", "ig"} <= names
    for broker in found["brokers"]:
        assert broker["checked_on"] == "2026-12-29" and broker["documentation"].startswith("https://")
        # Tested with stand-ins at most, and nothing at all where there is no adapter.
        assert broker["evidence"].startswith("L1" if broker["systems"] else "None")
        assert bool(broker["systems"]) == (broker["status"] == "adapter")
    assert found["permission"]["phrase"] == PHRASE and "never sells" in found["open_order_policy"]
    assert found["redirect_address"] == "http://testserver/brokers/callback"


def test_a_real_account_from_the_first_click_to_a_filled_order(server: Server, alice: Person) -> None:
    assert server.broker is not None
    # Real accounts need the password at once, and a real-money permission needs the authenticator app too.
    refused = alice.post("/brokers/accounts", LIVE)
    assert refused.status_code == 403 and refused.json()["error"] == "STEP_UP_REQUIRED"
    phone = Phone(alice)
    account = connect(alice, phone)
    assert account["mode"] == "live_read_only" and account["badge"] == "REAL ACCOUNT, READ ONLY"
    assert account["status"] == "connected" and account["reconciled"] is True and account["obstacles"] == []
    assert account["balances"]["currency"] == "INR" and account["day"]["worth"] == 1_000_000.0

    # Read-only means read-only.
    blocked = alice.post("/broker-orders", order(server, account["id"]))
    assert blocked.status_code == 422
    assert "MODE_ALLOWS_ORDERS" in blocked.json()["codes"]
    assert server.broker.sent("POST") == 0

    allowed = alice.post(f"/brokers/accounts/{account['id']}/permission", {**BOUNDS, **phone.proof()})
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["mode"] == "live_trading" and allowed.json()["permission"]["active"] is True

    draft = alice.post("/broker-orders", order(server, account["id"])).json()
    assert draft["state"] == "draft" and server.broker.sent("POST") == 0
    assert draft["account_label"] == "Family account" and draft["mode"] == "live_trading"
    assert draft["order_value"] and draft["preview"]["risk_amount"] and all(c["passed"] for c in draft["checks"])

    wrong = alice.post(f"/broker-orders/{draft['id']}/confirm", {"digest": "0" * 64})
    assert wrong.status_code == 409 and server.broker.sent("POST") == 0
    done = alice.post(f"/broker-orders/{draft['id']}/confirm", {"digest": draft["digest"]})
    assert done.status_code == 200, done.text
    assert done.json()["state"] == "filled" and server.broker.sent("POST") == 1
    # The same click again answers the same and sends nothing.
    again = alice.post(f"/broker-orders/{draft['id']}/confirm", {"digest": draft["digest"]})
    assert again.json()["state"] == "filled" and server.broker.sent("POST") == 1

    shown = alice.get(f"/broker-orders/{draft['id']}").json()
    assert shown["fills"][0]["price"] == "1000.1"
    assert [e["to"] for e in shown["events"] if e["to"]][:3] == ["draft", "sending", "accepted"]
    listed = alice.get("/broker-orders", params={"account_id": account["id"]}).json()
    assert [o["state"] for o in listed] == ["filled", "refused"]
    assert alice.get("/broker-orders", params={"open_only": True}).json() == []

    ready = alice.get("/live/readiness").json()
    assert ready["ready"] is True and ready["blocking_reasons"] == []
    assert "No real order has ever been sent" in ready["evidence"]
    ended = alice.delete(f"/brokers/accounts/{account['id']}/permission").json()
    assert ended["mode"] == "live_read_only"
    assert alice.get("/live/readiness").json()["ready"] is False


def test_a_waiting_order_can_be_changed_and_cancelled(server: Server, alice: Person) -> None:
    assert server.broker is not None
    phone = Phone(alice)
    account = connect(alice, phone)
    alice.post(f"/brokers/accounts/{account['id']}/permission", {**BOUNDS, **phone.proof()})
    server.broker.policy = "open"
    body = order(server, account["id"], order_type="LIMIT", limit_price=995.0)
    draft = alice.post("/broker-orders", body).json()
    sent = alice.post(f"/broker-orders/{draft['id']}/confirm", {"digest": draft["digest"]}).json()
    assert sent["state"] == "working"
    path = f"/broker-orders/{draft['id']}"
    shown = alice.post(f"{path}/change", {"limit_price": 994.0}).json()
    assert server.broker.sent("PUT") == 0
    changed = alice.post(f"{path}/change", {"limit_price": 994.0, "digest": shown["digest"]})
    assert changed.status_code == 200, changed.text
    assert float(changed.json()["limit_price"]) == 994.0 and server.broker.sent("PUT") == 1
    # Closing the application account would leave the order without anyone who watches over it.
    left = alice.delete("/auth/account", json={"password": PASSWORD})
    assert left.status_code == 409 and "not finished" in left.json()["detail"]
    gone = alice.post(f"{path}/cancel").json()
    assert gone["state"] == "cancelled" and server.broker.sent("DELETE") == 1
    assert alice.delete(f"/brokers/accounts/{account['id']}").json()["status"] == "disconnected"
    assert alice.get("/brokers/accounts").json() == []
    assert alice.delete("/auth/account", json={"password": PASSWORD}).status_code == 200


def test_the_emergency_stop_reaches_every_account_and_needs_proof_to_release(server: Server, alice: Person) -> None:
    assert server.broker is not None
    phone = Phone(alice)
    account = connect(alice, phone)
    alice.post(f"/brokers/accounts/{account['id']}/permission", {**BOUNDS, **phone.proof()})
    server.broker.policy = "open"
    draft = alice.post("/broker-orders", order(server, account["id"], order_type="LIMIT", limit_price=995.0)).json()
    alice.post(f"/broker-orders/{draft['id']}/confirm", {"digest": draft["digest"]})
    stopped = alice.post("/emergency-stops", {"scope": "all", "reason": "something looks wrong"}).json()
    assert stopped["accounts"][0]["cancelled"] == [draft["id"]] and stopped["paper"]["emergency_stop"] is True
    assert alice.get(f"/broker-orders/{draft['id']}").json()["state"] == "cancelled"
    assert "something looks wrong" in alice.get("/emergency-stops").json()[0]["text"]
    refused = alice.post("/broker-orders", order(server, account["id"]))
    assert "EMERGENCY_STOP" in refused.json()["codes"]
    assert paper(alice) == (False, "The emergency stop is on. No new positions can be opened.")
    path = f"/emergency-stops/{stopped['stop']['id']}/clear"
    assert alice.post(path, {"password": PASSWORD}).status_code == 403
    assert alice.post(path, phone.proof()).json()["status"] == "cleared"
    assert alice.get("/emergency-stops").json() == []
    assert paper(alice)[0] is True


def test_a_stop_for_the_whole_server_is_for_administrators_and_covers_everyone(server: Server, alice: Person) -> None:
    trader = server.person("bob", role="trader")
    assert trader.post("/emergency-stops", {"scope": "server"}).status_code == 403
    stop = alice.post("/emergency-stops", {"scope": "server", "reason": "maintenance"}).json()["stop"]
    assert paper(trader) == (False, "The emergency stop is on. No new positions can be opened.")
    # The person it covers sees it, and cannot turn it off.
    assert trader.get("/emergency-stops").json()[0]["scope"] == "server"
    assert trader.post(f"/emergency-stops/{stop['id']}/clear", {"password": PASSWORD}).status_code == 404
    assert alice.post(f"/emergency-stops/{stop['id']}/clear", {"password": PASSWORD}).status_code == 200
    assert paper(trader)[0] is True


def test_a_stop_for_one_strategy_leaves_the_others_alone(server: Server, alice: Person) -> None:
    assert alice.post("/emergency-stops", {"scope": "strategy"}).status_code == 400
    alice.post("/emergency-stops", {"scope": "strategy", "target": "breakout"})
    assert paper(alice, strategy_tag="breakout")[0] is False
    assert paper(alice, strategy_tag="trend")[0] is True


def test_differences_block_orders_until_the_owner_accepts_the_brokers_record(server: Server, alice: Person) -> None:
    assert server.broker is not None
    phone = Phone(alice)
    account = connect(alice, phone)
    server.broker.move(KEY, 7, 1000.0)
    looked = alice.post(f"/brokers/accounts/{account['id']}/sync").json()
    assert looked["ok"] is True and looked["differences"] and looked["account"]["reconciled"] is False
    path = f"/brokers/accounts/{account['id']}"
    refused = alice.post(f"{path}/permission", {**BOUNDS, **phone.proof()})
    assert refused.status_code == 403 and "agree" in refused.json()["detail"]
    assert alice.post(f"{path}/accept", {}).status_code == 403
    accepted = alice.post(f"{path}/accept", {"restart_limits": True, **phone.proof()}).json()
    assert accepted["differences"] == [] and accepted["account"]["reconciled"] is True


def test_nothing_here_is_open_to_api_keys_or_other_people(server: Server, alice: Person) -> None:
    account = connect(alice, Phone(alice))
    key, bob, viewer = alice.key("read,analyze,demo"), server.person("bob"), server.person("carol", role="viewer")
    path = f"/brokers/accounts/{account['id']}"
    reads = ["/brokers/accounts", path, "/broker-orders"]
    writes = [
        ("POST", "/brokers/accounts", LIVE), ("DELETE", path, None), ("POST", f"{path}/sign-in", None),
        ("POST", f"{path}/sync", None), ("POST", f"{path}/accept", {"password": PASSWORD}),
        ("POST", f"{path}/permission", {**BOUNDS, "password": PASSWORD}), ("DELETE", f"{path}/permission", None),
        ("POST", "/broker-orders", order(server, account["id"])), ("POST", "/emergency-stops", {"scope": "all"}),
    ]  # fmt: skip
    for person in (key, viewer):
        assert {person.get(p).status_code for p in reads} == {403}
        assert {person.request(m, p, json=b).status_code for m, p, b in writes} == {403}
    # Someone else's account looks exactly like one that does not exist.
    for method, place in [("GET", path), ("DELETE", path), ("POST", f"{path}/sync"), ("POST", f"{path}/sign-in")]:
        assert bob.request(method, place).status_code == 404
    assert bob.post("/broker-orders", order(server, account["id"])).status_code == 404
    assert bob.get("/brokers/accounts").json() == []


def test_no_answer_ever_holds_a_key_or_the_full_account_number(server: Server, alice: Person) -> None:
    account = connect(alice, Phone(alice))
    texts = [
        alice.get("/brokers/accounts").text, alice.get(f"/brokers/accounts/{account['id']}").text,
        alice.get("/history/export").text, alice.get("/providers").text, alice.get("/providers/diagnostics").text,
    ]  # fmt: skip
    for text in texts:
        assert SECRET not in text and TOKEN not in text and "4XAB12" not in text
    assert account["hint"].endswith("B12")


def test_a_sign_in_cannot_be_finished_by_someone_else_or_twice(server: Server, alice: Person) -> None:
    made = alice.post("/brokers/accounts", {**LIVE, **Phone(alice).proof()}).json()
    begun = alice.post(f"/brokers/accounts/{made['id']}/sign-in").json()
    answer = {"state": httpx.URL(begun["address"]).params["state"], "answer": {"code": "one-time-code"}}
    assert server.person("bob").post("/brokers/sign-in", answer).status_code == 400
    assert alice.post("/brokers/sign-in", {**answer, "state": "x" * 40}).status_code == 400
    assert alice.post("/brokers/sign-in", answer).status_code == 200
    assert alice.post("/brokers/sign-in", answer).status_code == 409


def test_the_return_page_holds_no_answer_and_is_never_kept(server: Server) -> None:
    page = server.client.get("/brokers/callback", params={"code": "secret-code", "state": "x"})
    assert page.status_code == 200 and "secret-code" not in page.text
    assert page.headers["cache-control"] == "no-store" and page.headers["referrer-policy"] == "no-referrer"


def test_the_second_step_is_set_up_with_a_picture_and_removed_with_a_code(server: Server, alice: Person) -> None:
    assert alice.get("/auth/second-step").json() == {"enabled": False, "since": None}
    assert alice.post("/auth/second-step", {"password": "wrong password"}).status_code == 401
    phone = Phone(alice)
    squares = phone.setup["squares"]
    assert len(squares) == len(squares[0]) >= 21 and set("".join(squares)) == {"0", "1"}
    assert alice.get("/auth/second-step").json()["enabled"] is True
    # A second setup would quietly replace the first, so it is refused.
    assert alice.post("/auth/second-step", {"password": PASSWORD}).status_code == 409
    account = connect(alice, phone)
    alice.post(f"/brokers/accounts/{account['id']}/permission", {**BOUNDS, **phone.proof()})
    assert alice.post("/auth/second-step/remove", {"password": PASSWORD}).status_code == 403
    code = phone.proof()
    assert alice.post("/auth/second-step/remove", code).json()["status"] == "removed"
    after = alice.get(f"/brokers/accounts/{account['id']}").json()
    assert after["mode"] == "live_read_only" and "authenticator" in after["permission"]["ended_because"]


@pytest.mark.parametrize("how", ["password", "everywhere", "administrator"])
def test_a_permission_ends_with_the_session_it_was_given_in(server: Server, alice: Person, how: str) -> None:
    bob = server.person("bob", role="trader")
    phone = Phone(bob)
    account = connect(bob, phone)
    given = bob.post(f"/brokers/accounts/{account['id']}/permission", {**BOUNDS, **phone.proof()}).json()
    assert given["mode"] == "live_trading"
    if how == "password":
        bob.put("/auth/password", {"current_password": PASSWORD, "new_password": "another horse battery"})
    elif how == "everywhere":
        bob.post("/auth/logout?everywhere=true")
    else:
        alice.put(f"/admin/users/{bob.user_id}", {"role": "trader"})
    after = server.container.brokers.overview.account(bob.user_id, account["id"])
    assert after["mode"] == "live_read_only" and after["permission"]["active"] is False


def test_loosening_a_risk_limit_needs_proof_and_every_version_is_kept(alice: Person) -> None:
    strict = alice.put("/risk/limits", {"limits": {"max_open_positions": 3}, "reason": "starting small"})
    assert strict.status_code == 200 and strict.json()["loosened"] == []
    refused = alice.put("/risk/limits", {"limits": {"max_open_positions": 5}})
    assert refused.status_code == 403 and refused.json()["error"] == "STEP_UP_REQUIRED"
    assert alice.get("/risk/policy").json()["yours"] == {"max_open_positions": 3}
    wider = alice.put("/risk/limits", {"limits": {"max_open_positions": 5}, "password": PASSWORD, "reason": "ready"})
    assert wider.json()["loosened"] == ["max_open_positions"]
    # Removing a limit of your own is loosening it too.
    assert alice.put("/risk/limits", {"limits": {}}).status_code == 403
    history = alice.get("/risk/limits/history").json()
    assert [(v["version"], v["reason"], v["loosened"]) for v in history] == [
        (2, "ready", ["max_open_positions"]), (1, "starting small", [])
    ]  # fmt: skip


def test_real_money_stays_shut_until_the_operator_allows_it(tmp_path: Path) -> None:
    with running_server(tmp_path, with_broker=True) as closed:
        assert closed.broker is not None
        closed.broker.prices[KEY] = (999.9, 1000.1)
        alice = closed.person("alice")
        phone = Phone(alice)
        account = connect(alice, phone)
        refused = alice.post(f"/brokers/accounts/{account['id']}/permission", {**BOUNDS, **phone.proof()})
        assert refused.status_code == 403 and refused.json()["error"] == "LIVE_TRADING_DISABLED"
        assert "APEX_LIVE_TRADING_ENABLED" in account["obstacles"][0]
        ready = alice.get("/live/readiness").json()
        assert ready["ready"] is False and ready["checks"]["operator_switch"] is False


def test_the_worker_compares_accounts_and_cancels_what_a_stop_covers(server: Server, alice: Person) -> None:
    assert server.broker is not None
    phone = Phone(alice)
    account = connect(alice, phone)
    alice.post(f"/brokers/accounts/{account['id']}/permission", {**BOUNDS, **phone.proof()})
    server.broker.policy = "open"
    draft = alice.post("/broker-orders", order(server, account["id"], order_type="LIMIT", limit_price=995.0)).json()
    alice.post(f"/broker-orders/{draft['id']}/confirm", {"digest": draft["digest"]})
    # A stop that could not reach the broker when it was turned on is applied by the next round.
    server.container.switches.set(alice.user_id, "account", account["id"])
    assert server.container.sync_brokers().startswith("1 accounts compared")
    assert alice.get(f"/broker-orders/{draft['id']}").json()["state"] == "cancelled"
    assert "broker_accounts" in {job.name for job in server.container.worker.jobs}
