"""Signed permits: the only thing a broker adapter accepts.

The gateway signs a permit after every check has passed. It names the action and covers every field of the request, it
lasts a few seconds, and it works once. An adapter asks :meth:`PermitOffice.spend` before it sends anything, so code
that gets hold of an adapter still cannot place an order with it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from core.contracts.broker import OrderChange, OrderTicket
from core.exceptions import PermissionDeniedError

Action = Literal["place", "modify", "cancel"]
Subject = OrderTicket | OrderChange | str

PERMIT_LIFETIME = timedelta(seconds=15)


@dataclass(frozen=True)
class Permit:
    action: Action
    account_id: str
    order_id: str
    digest: str
    nonce: str
    expires_at: datetime
    seal: str


def digest(action: str, account_id: str, subject: Subject) -> str:
    """A hash of exactly what will be sent. A cancel is known by the broker's order number."""
    body: Any = subject if isinstance(subject, str) else asdict(subject)
    text = json.dumps({"action": action, "account": account_id, "subject": body}, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PermitOffice:
    """Makes and checks permits. The key exists only in this process and is never stored."""

    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._key = secrets.token_bytes(32)
        self._clock = clock
        self._spent: dict[str, datetime] = {}
        self._lock = threading.Lock()

    def _seal(self, *parts: str) -> str:
        return hmac.new(self._key, "\n".join(parts).encode("utf-8"), hashlib.sha256).hexdigest()

    def issue(self, action: Action, account_id: str, order_id: str, subject: Subject) -> Permit:
        expires = self._clock() + PERMIT_LIFETIME
        body, nonce = digest(action, account_id, subject), secrets.token_hex(16)
        seal = self._seal(action, account_id, order_id, body, nonce, expires.isoformat())
        return Permit(action, account_id, order_id, body, nonce, expires, seal)

    def spend(self, permit: Permit | None, action: Action, account_id: str, subject: Subject) -> None:
        """Raise unless the permit is genuine, current, unused, and for exactly this request."""
        if permit is None:
            raise PermissionDeniedError("A request to a broker needs a permit from the order gateway.")
        expected = self._seal(
            permit.action,
            permit.account_id,
            permit.order_id,
            permit.digest,
            permit.nonce,
            permit.expires_at.isoformat(),
        )
        if not hmac.compare_digest(expected, permit.seal):
            raise PermissionDeniedError("This permit was not made by the order gateway.")
        if permit.action != action or permit.account_id != account_id:
            raise PermissionDeniedError("This permit is for something else.")
        if not hmac.compare_digest(permit.digest, digest(action, account_id, subject)):
            raise PermissionDeniedError("The request was changed after it was approved.")
        now = self._clock()
        if now > permit.expires_at:
            raise PermissionDeniedError("The permit has expired.")
        with self._lock:
            self._spent = {nonce: until for nonce, until in self._spent.items() if until >= now}
            if permit.nonce in self._spent:
                raise PermissionDeniedError("The permit was already used.")
            self._spent[permit.nonce] = permit.expires_at
