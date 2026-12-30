"""Connecting the companion, and what its key can and cannot do."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from apps.companion.link import Link, LinkError, NotConnectedError, OfflineError, checked_address
from services.companion.pairing import LASTS
from services.monitoring.notifications import notify
from tests.support.server import SHARE, Server, running_server

HERE = "http://127.0.0.1:8000"


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with running_server(tmp_path) as running:
        yield running


def near(server: Server, address: str = "127.0.0.1") -> TestClient:
    """A program at this address, instead of the usual pretend client."""
    return TestClient(server.client.app, base_url=HERE, client=(address, 50_123))


def linked(server: Server, name: str = "owner") -> tuple[Link, httpx.Client]:
    owner, link = server.person(name), Link(HERE, client=near(server))
    pairing = link.ask_to_connect("DESK")
    assert owner.post(f"/companion/pairings/{pairing['id']}/decision", {"allow": True}).status_code == 200
    assert link.collect(pairing)
    return link, server.client


def test_the_person_compares_a_code_and_the_companion_gets_its_own_key(server: Server) -> None:
    owner, link = server.person("owner"), Link(HERE, client=near(server))
    pairing = link.ask_to_connect("  Living   room PC ")
    assert link.page_for(pairing) == f"{HERE}/#/companion/{pairing['id']}"
    assert link.collect(pairing) is None  # Nobody has decided yet.
    shown = owner.get(f"/companion/pairings/{pairing['id']}").json()
    assert shown["code"] == pairing["code"]
    assert shown["device"] == "Living room PC"
    assert shown["scopes"] == ["read", "analyze"]
    assert "secret" not in shown
    assert owner.post(f"/companion/pairings/{pairing['id']}/decision", {"allow": True}).json() == {"state": "allowed"}
    assert link.collect(pairing)
    assert link.state()["application"] == "APEX-QUANTUM"
    kept = owner.get("/keys").json()
    assert [k["name"] for k in kept] == ["Desktop companion on Living room PC"]
    # The key is handed out once.
    with pytest.raises(LinkError, match="has ended"):
        link.collect(pairing)


def test_the_companions_key_can_read_and_ask_and_nothing_else(server: Server) -> None:
    link, _ = linked(server)
    client, headers = near(server), {"X-API-Key": link._key or ""}
    assert client.get(f"/api/v1/markets/quote/{SHARE}", headers=headers).status_code == 200
    forbidden = [
        ("POST", "/demo/orders", server.order()),
        ("POST", "/emergency-stops", {"scope": "all", "target": "", "reason": ""}),
        ("POST", "/demo/emergency-stop", {"active": False, "reason": ""}),
        ("POST", "/keys", {"name": "more", "scopes": "read"}),
        ("GET", "/brokers/accounts", None),
        ("POST", "/broker-orders", {}),
        ("PUT", "/risk/limits", {}),
    ]
    for method, path, body in forbidden:
        answer = client.request(method, f"/api/v1{path}", headers=headers, json=body)
        assert answer.status_code == 403, (method, path, answer.status_code, answer.text)
    # It cannot let another program in.
    second = link.ask_to_connect("another")
    answer = client.post(f"/api/v1/companion/pairings/{second['id']}/decision", headers=headers, json={"allow": True})
    assert answer.status_code == 403
    assert link.collect(second) is None


def test_the_link_has_no_way_to_an_order() -> None:
    """The routes that the companion knows are listed here. A new one is a decision, not an accident."""
    source = Path("apps/companion/link.py").read_text(encoding="utf-8")
    routes = set(re.findall(r'"(?:GET|POST|PUT|DELETE|PATCH)", f?"([^"]+)"', source))
    assert routes == {
        "/companion/pairings", "/companion/pairings/{pairing['id']}/collect", "/companion/state", "/council",
        "/assistant/ask", "/council/sessions", "/council/sessions/{session_id}", "/notifications/read",
    }  # fmt: skip
    others = [p for p in Path("apps/companion").glob("*.py") if p.name != "link.py"]
    assert not [p.name for p in others if "httpx" in p.read_text(encoding="utf-8")]


@pytest.mark.parametrize(
    ("address", "headers"),
    [
        ("192.168.1.20", {}),
        ("127.0.0.1", {"Origin": "https://evil.example"}),
        ("127.0.0.1", {"Origin": HERE}),
        ("127.0.0.1", {"Sec-Fetch-Site": "none"}),
    ],
)
def test_only_a_program_on_this_computer_can_ask(server: Server, address: str, headers: dict[str, str]) -> None:
    client = near(server, address)
    answer = client.post("/api/v1/companion/pairings", json={"device": "x"}, headers=headers)
    assert answer.status_code == 403
    mine = near(server).post("/api/v1/companion/pairings", json={"device": "x"}).json()
    path = f"/api/v1/companion/pairings/{mine['id']}/collect"
    assert client.post(path, json={"secret": mine["secret"]}, headers=headers).status_code == 403


def test_a_refused_or_unknown_request_gives_no_key(server: Server) -> None:
    owner, link = server.person("owner"), Link(HERE, client=near(server))
    pairing = link.ask_to_connect("DESK")
    with pytest.raises(LinkError, match="has ended"):
        link.collect({**pairing, "secret": "x" * 43})
    owner.post(f"/companion/pairings/{pairing['id']}/decision", {"allow": False})
    assert owner.post(f"/companion/pairings/{pairing['id']}/decision", {"allow": True}).status_code == 409
    with pytest.raises(LinkError, match="did not allow"):
        link.collect(pairing)
    assert owner.get("/keys").json() == []
    assert not link.has_key


def test_a_request_ends_after_ten_minutes_and_only_five_wait(server: Server) -> None:
    owner, link = server.person("owner"), Link(HERE, client=near(server))
    waiting = [link.ask_to_connect(f"PC {n}") for n in range(5)]
    with pytest.raises(LinkError, match="Too many"):
        link.ask_to_connect("PC 6")
    server.clock.advance(seconds=LASTS.total_seconds() + 1)
    assert owner.get(f"/companion/pairings/{waiting[0]['id']}").status_code == 404
    assert link.ask_to_connect("PC 7")["code"]


def test_connecting_the_same_computer_again_ends_the_earlier_key(server: Server) -> None:
    owner = server.person("owner")
    links = []
    for _ in range(2):
        link = Link(HERE, client=near(server))
        pairing = link.ask_to_connect("DESK")
        owner.post(f"/companion/pairings/{pairing['id']}/decision", {"allow": True})
        link.collect(pairing)
        links.append(link)
    with pytest.raises(NotConnectedError):
        links[0].state()
    assert links[1].state()["money"] == "paper"


def test_the_report_tells_stops_notes_and_work(server: Server) -> None:
    owner = server.person("owner")
    link = Link(HERE, client=near(server))
    pairing = link.ask_to_connect("DESK")
    owner.post(f"/companion/pairings/{pairing['id']}/decision", {"allow": True})
    link.collect(pairing)
    calm = link.state()
    assert (calm["stopped"], calm["money"], calm["work"], calm["notifications"]) == (False, "paper", [], [])
    owner.post("/emergency-stops", {"scope": "all", "target": "", "reason": "test"})
    assert link.state()["stopped"] is True
    session = link.convene("Is the trend of Reliance real?", "ultron")
    assert session["instrument"] == SHARE
    seen = link.session(session["id"])
    assert seen["id"] == session["id"]


def test_marking_as_read_empties_the_list(server: Server) -> None:
    owner = server.person("owner")
    link = Link(HERE, client=near(server))
    pairing = link.ask_to_connect("DESK")
    owner.post(f"/companion/pairings/{pairing['id']}/decision", {"allow": True})
    link.collect(pairing)
    with server.container.db.session() as db:
        notify(db, owner.user_id, "info", "paper_trading", "RELIANCE.NS order filled", "BUY 10 at 1000.")
        notify(db, server.person("someone").user_id, "alert", "order", "Not yours", "Somebody else's message.")
    notes = link.state()["notifications"]
    assert [(n["severity"], n["title"]) for n in notes] == [("info", "RELIANCE.NS order filled")]
    link.mark_read([n["id"] for n in notes])
    assert link.state()["notifications"] == []


@pytest.mark.parametrize(
    "address",
    [
        "http://192.168.1.5:8000",
        "http://example.com",
        "ftp://127.0.0.1",
        "127.0.0.1:8000",
        "https://me@host",
        "http://127.0.0.1/x",
    ],
)
def test_the_key_never_travels_in_the_open(address: str) -> None:
    with pytest.raises(LinkError):
        checked_address(address)


def test_addresses_that_are_fine() -> None:
    assert checked_address("http://127.0.0.1:8000/") == HERE
    assert checked_address("http://localhost:9000") == "http://localhost:9000"
    assert checked_address("http://[::1]:8000") == "http://[::1]:8000"
    assert checked_address("https://desk.example") == "https://desk.example"


def test_what_can_go_wrong_is_said_in_words() -> None:
    def link(handler: object) -> Link:
        return Link(HERE, "jrv_x", client=httpx.Client(base_url=HERE, transport=httpx.MockTransport(handler)))  # type: ignore[arg-type]

    def nobody(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(OfflineError, match="not running"):
        link(nobody).state()
    with pytest.raises(LinkError, match="Something else"):
        link(lambda request: httpx.Response(200, text="<html>")).state()
    with pytest.raises(LinkError, match="error 500"):
        link(lambda request: httpx.Response(500, json=["x"])).state()
    with pytest.raises(LinkError, match="Too long"):
        link(lambda request: httpx.Response(400, json={"error": "X", "detail": "Too long"})).ask("x")
    with pytest.raises(NotConnectedError):
        Link(HERE, client=httpx.Client(base_url=HERE)).state()


def test_the_key_goes_only_to_this_address() -> None:
    """The client of a real start follows no redirect and uses no proxy, so the key stays between the two programs."""
    link = Link(HERE, "jrv_x")
    assert link._client.follow_redirects is False
    assert link._client.trust_env is False
    link.close()
