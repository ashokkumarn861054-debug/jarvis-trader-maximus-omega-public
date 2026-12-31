"""One careful way to talk to a broker.

A failed price request can simply be repeated. A failed order cannot, because the first one may have arrived. So this
transport never repeats anything by itself, and it tells three cases apart:

* the request certainly did not arrive (:class:`BrokerNotSentError`),
* the broker answered and refused (:class:`BrokerRejectedError`), and
* nobody knows (:class:`BrokerUncertainError`), which includes every time-out and every server error.

Addresses, headers, and tokens never appear in an error, because some brokers put the account number in the address.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx

from core.exceptions import (
    BrokerError,
    BrokerNotSentError,
    BrokerRejectedError,
    BrokerSignInError,
    BrokerUncertainError,
)
from core.observability import METRICS, TRACE, redact
from services.market_data.providers.base import RateGate

_MAX_BYTES = 8 * 1024 * 1024
#: The longest that a question to a broker waits for its turn, in seconds.
_PATIENCE = 2.0
_HIDDEN = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]+")
#: The request had not left, so it is safe to say that nothing was placed.
_NEVER_LEFT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)


@dataclass(frozen=True)
class Refusal:
    """What a broker's error body says, in one shape."""

    code: str = ""
    message: str = ""
    #: The stored sign-in is no longer accepted.
    sign_in: bool = False


ReadRefusal = Callable[[int, Any], Refusal]


class BrokerTransport:
    def __init__(
        self,
        name: str,
        hosts: Sequence[str],
        *,
        read_refusal: ReadRefusal,
        read_gate: RateGate,
        order_gate: RateGate,
        client: httpx.Client | None = None,
        timeout_seconds: float = 10.0,
        secrets: Sequence[str] = (),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.name = name
        self._sleep = sleep
        self._hosts = frozenset(hosts)
        self._read_refusal = read_refusal
        self._gates = {False: read_gate, True: order_gate}
        self._secrets = tuple(s for s in secrets if s)
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds)),
            headers={"User-Agent": "apex-quantum", "Accept": "application/json"},
            follow_redirects=False,
            limits=httpx.Limits(max_connections=5, max_keepalive_connections=2),
        )

    def close(self) -> None:
        self._client.close()

    def clean(self, text: Any) -> str:
        """A broker's own words, safe to store and show."""
        plain = _HIDDEN.sub(" ", str(text or "")).strip()
        return redact(plain, self._secrets)[:240]

    def _take_turn(self, is_order: bool) -> None:
        """Keep to the broker's limits. A question may wait a moment for its turn, but an order never does."""
        gate = self._gates[is_order]
        wait = gate.try_acquire()
        if 0 < wait <= _PATIENCE and not is_order:
            self._sleep(wait)
            wait = gate.try_acquire()
        if wait > 0:
            raise BrokerNotSentError(f"{self.name}: too many requests. Try again in {max(1.0, wait):.0f} s.")

    def call(
        self,
        method: str,
        url: str,
        *,
        is_order: bool = False,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        form: Mapping[str, Any] | None = None,
    ) -> Any:
        """Send one request and return the decoded answer. ``is_order`` decides what a failure means."""
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in self._hosts or parts.username or parts.port:
            raise BrokerNotSentError(f"{self.name}: refused to call an unexpected address.")
        self._take_turn(is_order)
        started = time.perf_counter()

        def note(outcome: str, *, is_problem: bool) -> None:
            # The address holds account and order numbers, so only the kind of call is kept.
            METRICS.increment("broker_calls_total", broker=self.name, outcome=outcome)
            took = (time.perf_counter() - started) * 1000.0
            what = "order" if is_order else "question"
            TRACE.add("broker", f"{self.name}: {what}", outcome, is_problem=is_problem, duration_ms=took)

        try:
            reply = self._client.request(
                method, url, headers=dict(headers or {}), params=dict(params) if params else None, json=json_body,
                data=dict(form) if form is not None else None,
            )  # fmt: skip
        except _NEVER_LEFT:
            note("not_reached", is_problem=True)
            raise BrokerNotSentError(f"{self.name} could not be reached. Nothing was sent.") from None
        except httpx.HTTPError as exc:
            note("no_answer", is_problem=True)
            if is_order:
                raise BrokerUncertainError(
                    f"{self.name} did not answer ({type(exc).__name__}). The order may or may not have arrived."
                ) from None
            raise BrokerError(f"{self.name} did not answer in time.") from None
        note(str(reply.status_code), is_problem=reply.status_code >= 400)
        return self._decode(reply, is_order)

    def _decode(self, reply: httpx.Response, is_order: bool) -> Any:
        status = reply.status_code
        data: Any = None
        readable = len(reply.content) <= _MAX_BYTES
        if readable and reply.content:
            try:
                data = json.loads(reply.content, parse_float=Decimal)
            except ValueError:
                readable = False
        if 200 <= status < 300:
            if readable:
                return data
            # The order was probably taken, but the answer that proves it cannot be read.
            if is_order:
                raise BrokerUncertainError(f"{self.name} answered an order with something that cannot be read.")
            raise BrokerError(f"{self.name} sent an answer that cannot be read.")
        if status >= 500 or 300 <= status < 400:
            if is_order:
                raise BrokerUncertainError(f"{self.name} answered with error {status}. The order may have arrived.")
            raise BrokerError(f"{self.name} answered with error {status}.")
        if status == 429:
            raise BrokerNotSentError(f"{self.name} refused the request, because too many were sent.")
        found = self._read_refusal(status, data)
        code = self.clean(found.code)[:60]
        if found.sign_in:
            raise BrokerSignInError(f"{self.name} no longer accepts the sign-in. Sign in to it again.")
        detail = self.clean(found.message) or f"error {status}"
        shown = f"{self.name} refused it: {detail}" + (f" ({code})" if code and code not in detail else "")
        raise BrokerRejectedError(shown, broker_code=code)


def decimal(value: Any, name: str, broker: str) -> Decimal:
    """A number from a broker's answer. Anything else is an error, never a zero."""
    if isinstance(value, bool) or value is None or value == "":
        raise BrokerError(f"{broker}'s answer had no usable {name}.")
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except ArithmeticError:
        raise BrokerError(f"{broker}'s answer had no usable {name}.") from None
    if not number.is_finite():
        raise BrokerError(f"{broker}'s answer had no usable {name}.")
    return number


def optional_decimal(value: Any) -> Decimal | None:
    """A number that a broker may leave out."""
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except ArithmeticError:
        return None
    return number if number.is_finite() else None


def mapping(value: Any, broker: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise BrokerError(f"{broker} sent an answer in an unexpected shape.")
    return value


def rows(value: Any, broker: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise BrokerError(f"{broker} sent an answer in an unexpected shape.")
    return value
