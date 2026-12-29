"""The one way to talk to a broker: known addresses, no repeats, and keeping to the broker's limits."""

from __future__ import annotations

import httpx
import pytest

from core.exceptions import BrokerError, BrokerNotSentError, BrokerUncertainError
from services.brokers.transport import BrokerTransport, Refusal, decimal, optional_decimal
from services.market_data.providers.base import RateGate


def made(handler=lambda _r: httpx.Response(200, json={}), *, reads=((100, 1.0),), orders=((100, 1.0),), sleeps=None):
    return BrokerTransport(
        "Example", ("api.example.test",), read_refusal=lambda status, body: Refusal("E1", "no"),
        read_gate=RateGate(reads), order_gate=RateGate(orders), secrets=("the-secret",),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=(sleeps.append if sleeps is not None else lambda _s: None),
    )  # fmt: skip


@pytest.mark.parametrize(
    "url",
    ["http://api.example.test/x", "https://evil.test/x", "https://api.example.test.evil.test/x",
     "https://user@api.example.test/x", "https://api.example.test:444/x", "ftp://api.example.test/x"],
)  # fmt: skip
def test_only_the_brokers_own_address_is_ever_called(url: str) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent")

    with pytest.raises(BrokerNotSentError, match="unexpected address"):
        made(handler).call("GET", url)


def test_orders_do_not_wait_in_a_queue_but_questions_may() -> None:
    sleeps: list[float] = []
    http = made(reads=((1, 1.0),), orders=((1, 1.0),), sleeps=sleeps)
    http.call("POST", "https://api.example.test/order", is_order=True)
    # An order that waited would leave at another price than the one that was checked.
    with pytest.raises(BrokerNotSentError, match="too many requests"):
        http.call("POST", "https://api.example.test/order", is_order=True)
    assert sleeps == []
    http.call("GET", "https://api.example.test/price")
    with pytest.raises(BrokerNotSentError):
        http.call("GET", "https://api.example.test/price")
    assert len(sleeps) == 1 and 0 < sleeps[0] <= 1.0


def test_an_answer_that_is_too_large_is_not_read() -> None:
    huge = b'{"a":"' + b"x" * (8 * 1024 * 1024) + b'"}'
    http = made(lambda _r: httpx.Response(200, content=huge))
    with pytest.raises(BrokerError, match="cannot be read"):
        http.call("GET", "https://api.example.test/x")
    with pytest.raises(BrokerUncertainError):
        http.call("POST", "https://api.example.test/x", is_order=True)


def test_a_brokers_words_are_cleaned_before_they_are_kept() -> None:
    text = made().clean("bad \x00 token the-secret \u202e reversed " + "y" * 500)
    assert "the-secret" not in text and "\x00" not in text and "\u202e" not in text and len(text) <= 240


def test_numbers_are_exact_or_an_error() -> None:
    assert str(decimal("0.1", "price", "Example")) == "0.1"
    for bad in (None, "", True, "many", "NaN", "Infinity", {}):
        with pytest.raises(BrokerError):
            decimal(bad, "price", "Example")
        assert optional_decimal(bad) is None
