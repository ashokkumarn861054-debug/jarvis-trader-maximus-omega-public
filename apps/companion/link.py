"""Talks to the application. This is the companion's only way to it, and it knows no route that changes money."""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

import httpx

PREFIX = "/api/v1"


class LinkError(Exception):
    """Something the person can read and act on."""


class OfflineError(LinkError):
    """The application does not answer."""


class NotConnectedError(LinkError):
    """The companion has no key, or its key was taken away."""


def checked_address(address: str) -> str:
    """The address of the application. Without encryption only this computer is allowed, as the key travels along."""
    parts = urlsplit(address.strip().rstrip("/"))
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.path or parts.query:
        raise LinkError(f"'{address}' is not an address such as http://127.0.0.1:8000.")
    if parts.scheme == "http":
        try:
            near = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            near = False
        if not near:
            raise LinkError("Another computer needs an https address, because the companion's key would be readable.")
    return f"{parts.scheme}://{parts.netloc}"


class Link:
    def __init__(self, address: str, key: str | None = None, *, client: httpx.Client | None = None) -> None:
        self.address = checked_address(address)
        self._key = key
        # A redirect is not followed, so the key cannot be led to another address. A proxy is not for this computer.
        self._client = client or httpx.Client(
            base_url=self.address, timeout=httpx.Timeout(10.0, read=120.0), follow_redirects=False, trust_env=False
        )

    @property
    def has_key(self) -> bool:
        return bool(self._key)

    def use_key(self, key: str | None) -> None:
        self._key = key

    def close(self) -> None:
        self._client.close()

    def _call(self, method: str, path: str, body: Any = None, *, signed: bool = True) -> Any:
        headers = {}
        if signed:
            if not self._key:
                raise NotConnectedError("The companion is not connected yet.")
            headers["X-API-Key"] = self._key
        try:
            answer = self._client.request(method, f"{PREFIX}{path}", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise OfflineError("APEX-QUANTUM is not running on this computer.") from exc
        if answer.status_code == 401:
            raise NotConnectedError("The companion's key is no longer valid. Connect it again.")
        try:
            data = answer.json()
        except ValueError as exc:
            raise LinkError("Something else than APEX-QUANTUM answers at this address.") from exc
        if answer.status_code >= 400:
            text = data.get("detail") if isinstance(data, dict) else None
            raise LinkError(text if isinstance(text, str) else f"That did not work (error {answer.status_code}).")
        return data

    # Connecting -----------------------------------------------------------------------------------------------

    def ask_to_connect(self, device: str) -> dict[str, Any]:
        found: dict[str, Any] = self._call("POST", "/companion/pairings", {"device": device}, signed=False)
        return found

    def page_for(self, pairing: dict[str, Any]) -> str:
        """The page on which the person compares the code and allows the companion."""
        return f"{self.address}/#/companion/{pairing['id']}"

    def collect(self, pairing: dict[str, Any]) -> str | None:
        """The key after the person allowed it, or None while they have not decided."""
        found = self._call(
            "POST", f"/companion/pairings/{pairing['id']}/collect", {"secret": pairing["secret"]}, signed=False
        )
        if found["state"] == "refused":
            raise LinkError("You did not allow the connection.")
        key = found.get("api_key")
        if key:
            self.use_key(key)
        return key if isinstance(key, str) else None

    # What it shows and asks -----------------------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        found: dict[str, Any] = self._call("GET", "/companion/state")
        return found

    def seats(self) -> dict[str, Any]:
        found: dict[str, Any] = self._call("GET", "/council")
        return found

    def ask(self, question: str, instrument: str | None = None) -> dict[str, Any]:
        """A question to JARVIS. The same as on the page "Ask JARVIS"."""
        body = {"question": question} | ({"instrument": instrument} if instrument else {})
        found: dict[str, Any] = self._call("POST", "/assistant/ask", body)
        return found

    def convene(self, question: str, member: str, instrument: str | None = None) -> dict[str, Any]:
        """A council session with one of the AI members."""
        body: dict[str, Any] = {"question": question, "members": [member]}
        if instrument:
            body["instrument"] = instrument
        found: dict[str, Any] = self._call("POST", "/council/sessions", body)
        return found

    def session(self, session_id: str) -> dict[str, Any]:
        found: dict[str, Any] = self._call("GET", f"/council/sessions/{session_id}")
        return found

    def mark_read(self, ids: list[str]) -> None:
        self._call("POST", "/notifications/read", {"ids": ids})
