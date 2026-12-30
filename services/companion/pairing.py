"""Gives the desktop companion a key of its own, without anybody typing or copying one.

The companion asks to be connected and shows a code. The person, signed in, sees the same code on the page and allows
it. The companion then fetches its key once, with a secret that only it knows. The key can read and ask questions. It
cannot trade, on paper or otherwise, and it can be revoked in the settings like any other.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from core.exceptions import ConflictError, NotFoundError
from services.accounts.permissions import ANALYZE, READ, Principal, role_scopes
from services.accounts.service import AccountService

#: No vowels, so that no word appears, and nothing that looks like something else.
_ALPHABET = "BCDFGHJKMNPQRSTVWXZ23456789"
LASTS = timedelta(minutes=10)
KEY_DAYS = 365
_MOST_OPEN = 5


@dataclass
class _Pairing:
    id: str
    secret_hash: str
    code: str
    device: str
    until: datetime
    state: str = "waiting"
    api_key: str | None = None


class Pairings:
    """Requests to connect a companion. They are kept in memory only and end after ten minutes."""

    def __init__(self, accounts: AccountService, clock: Callable[[], datetime]) -> None:
        self._accounts, self._clock = accounts, clock
        self._open: dict[str, _Pairing] = {}
        self._lock = threading.Lock()

    def _tidy(self) -> None:
        now = self._clock()
        for key in [k for k, p in self._open.items() if p.until <= now]:
            del self._open[key]

    def _find(self, pairing_id: str) -> _Pairing:
        self._tidy()
        found = self._open.get(pairing_id)
        if found is None:
            raise NotFoundError("This request to connect has ended. Start it again in the companion.")
        return found

    def begin(self, device: str) -> dict[str, Any]:
        """Open a request. The secret is returned to the companion only."""
        secret = secrets.token_urlsafe(32)
        code = "".join(secrets.choice(_ALPHABET) for _ in range(8))
        pairing = _Pairing(
            secrets.token_urlsafe(12), hashlib.sha256(secret.encode()).hexdigest(), f"{code[:4]}-{code[4:]}",
            " ".join(device.split())[:60] or "this computer", self._clock() + LASTS,
        )  # fmt: skip
        with self._lock:
            self._tidy()
            if len(self._open) >= _MOST_OPEN:
                raise ConflictError("Too many companions are waiting to be connected. Try again in ten minutes.")
            self._open[pairing.id] = pairing
        return {"id": pairing.id, "secret": secret, "code": pairing.code, "expires_at": pairing.until.isoformat()}

    def look(self, pairing_id: str) -> dict[str, Any]:
        """What the page shows to the person who decides."""
        with self._lock:
            found = self._find(pairing_id)
            return {"id": found.id, "code": found.code, "device": found.device, "state": found.state,
                    "expires_at": found.until.isoformat(), "scopes": [READ, ANALYZE]}  # fmt: skip

    def decide(self, owner: Principal, pairing_id: str, allow: bool) -> dict[str, Any]:
        with self._lock:
            found = self._find(pairing_id)
            if found.state != "waiting":
                raise ConflictError("This request was already answered.")
            found.state = "deciding"
        try:
            if allow:
                name = f"Desktop companion on {found.device}"
                for old in self._accounts.keys(owner.user_id):
                    if old["name"] == name and not old["revoked"]:
                        self._accounts.revoke_key(owner.user_id, old["key_id"])
                scopes = [s for s in (READ, ANALYZE) if s in role_scopes(owner.role)]
                found.api_key = self._accounts.create_key(owner, name, scopes, KEY_DAYS)["api_key"]
        except Exception:
            found.state = "waiting"
            raise
        found.state = "allowed" if allow else "refused"
        return {"state": found.state}

    def collect(self, pairing_id: str, secret: str) -> dict[str, Any]:
        """The key, once. The companion asks again and again until the person has decided."""
        with self._lock:
            found = self._find(pairing_id)
            if not hmac.compare_digest(found.secret_hash, hashlib.sha256(secret.encode()).hexdigest()):
                raise NotFoundError("This request to connect has ended. Start it again in the companion.")
            if found.state in ("allowed", "refused"):
                del self._open[pairing_id]
            return {"state": "waiting" if found.state == "deciding" else found.state, "api_key": found.api_key}
