"""Dependencies that identify the caller and check permissions."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

from fastapi import Request, WebSocket
from starlette.requests import HTTPConnection

from apps.api.middleware import client_address, is_https, parse_networks
from core.exceptions import PermissionDeniedError, SecurityError
from services.accounts.permissions import SCOPES, Principal

if TYPE_CHECKING:
    from apps.api.container import AppContainer

SESSION_COOKIE = "jarvis_session"
#: A cookie is sent by the browser on its own, so a change also needs this header. Another site cannot add it.
CLIENT_HEADER = "x-jarvis-client"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_container(connection: HTTPConnection) -> AppContainer:
    return cast("AppContainer", connection.app.state.container)


def caller_address(connection: HTTPConnection) -> str:
    container = get_container(connection)
    return client_address(connection.scope, parse_networks(container.settings.trusted_proxies))


def request_is_https(connection: HTTPConnection) -> bool:
    container = get_container(connection)
    return is_https(connection.scope, parse_networks(container.settings.trusted_proxies))


def same_origin(connection: HTTPConnection) -> bool:
    """Whether the page that made this request belongs to this server or an allowed origin."""
    origin = connection.headers.get("origin")
    if not origin:
        return True
    if origin in get_container(connection).settings.cors_origins:
        return True
    host = connection.headers.get("host", "").lower()
    return bool(host) and urlsplit(origin).netloc.lower() == host


def identify(connection: HTTPConnection) -> Principal:
    """The caller from an API key, a bearer token, or the sign-in cookie, in that order."""
    accounts = get_container(connection).accounts
    key = connection.headers.get("x-api-key")
    if key:
        return accounts.from_key(key)
    authorization = connection.headers.get("authorization", "")
    if authorization:
        kind, _, token = authorization.partition(" ")
        if kind.lower() != "bearer" or not token.strip():
            raise SecurityError("Use a Bearer token, an X-API-Key header, or sign in.", code="NOT_AUTHENTICATED")
        return accounts.from_token(token.strip())
    cookie = connection.cookies.get(SESSION_COOKIE)
    if cookie:
        return accounts.from_token(cookie, cookie=True)
    raise SecurityError("Sign in, or send a Bearer token or an X-API-Key header.", code="NOT_AUTHENTICATED")


class Requires:
    """Route dependency: the caller must hold ``scope``. Every route that is not public declares one."""

    def __init__(self, scope: str) -> None:
        if scope not in SCOPES:
            raise ValueError(f"Unknown scope {scope}")
        self.scope = scope

    def __call__(self, request: Request) -> Principal:
        principal = identify(request)
        if principal.method == "cookie" and request.method not in _SAFE_METHODS:
            if not request.headers.get(CLIENT_HEADER) or not same_origin(request):
                raise PermissionDeniedError("This change did not come from the JARVIS TRADER page.")
        principal.require(self.scope)
        return principal


def identify_socket(websocket: WebSocket, scope: str) -> Principal:
    """The same checks for a WebSocket, which browsers open without asking the other site's permission."""
    if not same_origin(websocket):
        raise PermissionDeniedError("This connection did not come from the JARVIS TRADER page.")
    principal = identify(websocket)
    principal.require(scope)
    return principal
