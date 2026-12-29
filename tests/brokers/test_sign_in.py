"""Signing in on the broker's own page, and when a sign-in ends."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from adapters.brokers import upstox, zerodha
from core.exceptions import BrokerError, BrokerRejectedError
from tests.brokers.shapes import SECRET, Recorder

BACK = "http://127.0.0.1:8000/brokers/callback"
KEYS = {"api_key": "app-key", "api_secret": SECRET}
NOW = datetime(2026, 6, 10, 5, 30, tzinfo=UTC)


def test_the_upstox_address_holds_the_state_and_never_the_secret() -> None:
    address = urlsplit(upstox.UpstoxSignIn.address(KEYS, BACK, "the-state"))
    query = parse_qs(address.query)
    assert (address.scheme, address.hostname) == ("https", "api.upstox.com")
    assert query == {
        "response_type": ["code"],
        "client_id": ["app-key"],
        "redirect_uri": [BACK],
        "state": ["the-state"],
    }
    assert SECRET not in address.geturl()


def test_the_zerodha_address_carries_the_state_through() -> None:
    address = urlsplit(zerodha.ZerodhaSignIn.address(KEYS, BACK, "the-state"))
    query = parse_qs(address.query)
    assert address.hostname == "kite.zerodha.com" and query["api_key"] == ["app-key"]
    # Kite adds these parameters to the address it returns to.
    assert parse_qs(query["redirect_params"][0]) == {"state": ["the-state"]}
    assert SECRET not in address.geturl()


def test_upstox_swaps_the_code_for_a_token() -> None:
    recorder = Recorder({("POST", "/v2/login/authorization/token"): {"access_token": "the-token", "user_id": "4XAB12"}})
    http = upstox.transport(httpx.Client(transport=httpx.MockTransport(recorder)))
    found = upstox.UpstoxSignIn.finish(http, KEYS, BACK, {"code": "one-time"}, NOW)
    assert found["access_token"] == "the-token"  # noqa: S105
    assert recorder.bodies("POST") == [
        {"code": "one-time", "client_id": "app-key", "client_secret": SECRET, "redirect_uri": BACK,
         "grant_type": "authorization_code"}
    ]  # fmt: skip


def test_zerodha_signs_the_request_token_as_documented() -> None:
    answer = {"status": "success", "data": {"access_token": "the-token", "user_id": "AB1234"}}
    recorder = Recorder({("POST", "/session/token"): answer})
    http = zerodha.transport(httpx.Client(transport=httpx.MockTransport(recorder)))
    found = zerodha.ZerodhaSignIn.finish(http, KEYS, BACK, {"request_token": "one-time"}, NOW)
    assert found["access_token"] == "the-token"  # noqa: S105
    body = recorder.bodies("POST")[0]
    assert body["checksum"] == hashlib.sha256(f"app-keyone-time{SECRET}".encode()).hexdigest()
    assert SECRET not in str(body) and recorder.seen[0].headers["X-Kite-Version"] == "3"


@pytest.mark.parametrize(
    ("module", "sign_in", "path"),
    [
        (upstox, upstox.UpstoxSignIn, "/v2/login/authorization/token"),
        (zerodha, zerodha.ZerodhaSignIn, "/session/token"),
    ],
)
def test_a_sign_in_that_was_refused_or_came_back_empty_is_an_error(module, sign_in, path) -> None:
    recorder = Recorder({("POST", path): {"status": "success", "data": {}}})
    http = module.transport(httpx.Client(transport=httpx.MockTransport(recorder)))
    with pytest.raises(BrokerRejectedError, match="did not confirm"):
        sign_in.finish(http, KEYS, BACK, {"error": "access_denied"}, NOW)
    assert recorder.seen == []
    with pytest.raises(BrokerError, match="without giving a token"):
        sign_in.finish(http, KEYS, BACK, {"code": "x", "request_token": "x"}, NOW)


@pytest.mark.parametrize(
    ("now", "upstox_ends", "zerodha_ends"),
    [
        # 11:00 in Mumbai: both end the next morning, at 3:30 and at 6:00.
        (datetime(2026, 6, 10, 5, 30, tzinfo=UTC), datetime(2026, 6, 10, 22, 0, tzinfo=UTC),
         datetime(2026, 6, 11, 0, 30, tzinfo=UTC)),
        # 4:00 in Mumbai: Upstox has just ended a day, Zerodha ends in two hours.
        (datetime(2026, 6, 9, 22, 30, tzinfo=UTC), datetime(2026, 6, 10, 22, 0, tzinfo=UTC),
         datetime(2026, 6, 10, 0, 30, tzinfo=UTC)),
    ],
)  # fmt: skip
def test_a_token_ends_when_the_broker_says(now: datetime, upstox_ends: datetime, zerodha_ends: datetime) -> None:
    assert upstox.token_expiry(now) == upstox_ends and zerodha.token_expiry(now) == zerodha_ends
