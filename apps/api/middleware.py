"""Request handling shared by every route: identifiers, limits, timing, metrics, and security headers."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
import uuid
from collections.abc import Collection, Sequence
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from core.exceptions import RateLimitExceededError
from core.observability import METRICS, TRACE, get_logger, referenced, request_id_var
from core.security.guards import SlidingWindowRateLimiter

log = get_logger("http")

_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_JSON_LIMIT = 1_000_000
_UNLIMITED_PATHS = frozenset({"/api/v1/health", "/api/v1/ready"})

CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data: blob:",
        "font-src 'self'",
        "connect-src 'self'",
        "manifest-src 'self'",
        "worker-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    # The microphone is for push-to-talk on our own pages. The browser still asks the person.
    "Permissions-Policy": (
        "camera=(), microphone=(self), on-device-speech-recognition=(self), geolocation=(), payment=()"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
}

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_networks(entries: Sequence[str]) -> tuple[Network, ...]:
    return tuple(ipaddress.ip_network(entry, strict=False) for entry in entries)


def _is_trusted(address: str, trusted: Sequence[Network]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip.version == network.version and ip in network for network in trusted)


def client_address(scope: Scope, trusted: Sequence[Network]) -> str:
    """The caller's address. ``X-Forwarded-For`` counts only when it comes from a proxy the operator trusts.

    The list is read from the right, because everything further left was supplied by the caller.
    """
    peer = scope.get("client")
    address = str(peer[0]) if peer else "unknown"
    if not trusted or not _is_trusted(address, trusted):
        return address
    forwarded = Headers(scope=scope).get("x-forwarded-for", "")
    for hop in reversed([part.strip() for part in forwarded.split(",") if part.strip()]):
        if not _is_trusted(hop, trusted):
            try:
                return str(ipaddress.ip_address(hop))
            except ValueError:
                return address
    return address


def is_https(scope: Scope, trusted: Sequence[Network]) -> bool:
    if scope.get("scheme") in ("https", "wss"):
        return True
    peer = scope.get("client")
    if not peer or not _is_trusted(str(peer[0]), trusted):
        return False
    return Headers(scope=scope).get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"


def is_own_name(host: str, own_names: Collection[str]) -> bool:
    """Whether the address in a request is one that only this computer or its network can have."""
    name = host.strip().lower()
    name = name[1:].partition("]")[0] if name.startswith("[") else name.partition(":")[0]
    # A browser always names the address. Only an old program that is no browser leaves it out.
    if not name or name in own_names or name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


class OwnNamesMiddleware:
    """On a person's own computer, answer to nothing but its own addresses.

    A website can point a name of its own at 127.0.0.1 after its page has loaded. For the browser this server is then a
    part of that website, whose scripts may read and send as they like. The name in the request gives it away.
    """

    def __init__(self, app: ASGIApp, *, port: int, own_names: Collection[str] | None = None) -> None:
        self.app, self._port = app, port
        computer = socket.gethostname().lower()
        self._own = frozenset(own_names) if own_names is not None else frozenset({computer, f"{computer}.local"})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or is_own_name(Headers(scope=scope).get("host", ""), self._own):
            await self.app(scope, receive, send)
            return
        METRICS.increment("http_unknown_host_total")
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        text = (
            f"APEX-QUANTUM does not know this address. Open http://127.0.0.1:{self._port} instead. If the address is "
            "yours, add its name to APEX_ALLOWED_HOSTS in the settings and start again."
        )
        await PlainTextResponse(text, status_code=403)(scope, receive, send)


class _BodyTooLargeError(Exception):
    pass


class RequestContextMiddleware:
    """Plain ASGI middleware, so streamed responses and WebSockets pass through untouched."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        limiter: SlidingWindowRateLimiter,
        trusted_proxies: Sequence[Network],
        upload_limit: int,
        import_limit: int = 30_000_000,
    ) -> None:
        self.app = app
        self._limiter = limiter
        self._trusted = trusted_proxies
        self._upload_limit = upload_limit + 100_000
        self._import_limit = import_limit

    def _body_limit(self, path: str) -> int:
        if path.startswith("/api/v1/screenshots/"):
            return self._upload_limit
        if path.startswith("/api/v1/data/import"):
            return self._import_limit
        return _JSON_LIMIT

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            with referenced():
                await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        headers = Headers(scope=scope)
        supplied = headers.get("x-trace-id") or headers.get("x-request-id") or ""
        request_id = supplied if _REQUEST_ID.match(supplied) else uuid.uuid4().hex[:16]
        token = request_id_var.set(request_id)
        path: str = scope["path"]
        status = 500
        sent = False
        secure = is_https(scope, self._trusted)

        async def send_with_headers(message: Message) -> None:
            nonlocal status, sent
            if closed:
                # The caller already has its refusal. Whatever the route still says is dropped.
                return
            if message["type"] == "http.response.start":
                sent = True
                status = message["status"]
                out = MutableHeaders(scope=message)
                for name, value in _SECURITY_HEADERS.items():
                    out.setdefault(name, value)
                if secure:
                    out.setdefault("Strict-Transport-Security", "max-age=31536000")
                if path.startswith("/api/"):
                    out.setdefault("Cache-Control", "no-store")
                out["X-Trace-ID"] = request_id
                out["X-Response-Time-Ms"] = f"{(time.perf_counter() - started) * 1000.0:.2f}"
            await send(message)

        async def refuse(code: int, error: str, detail: str, extra: dict[str, str] | None = None) -> None:
            body = json.dumps({"error": error, "detail": detail}).encode()
            raw = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
            raw += [(k.lower().encode(), v.encode()) for k, v in (extra or {}).items()]
            await send_with_headers({"type": "http.response.start", "status": code, "headers": raw})
            await send_with_headers({"type": "http.response.body", "body": body})

        limit = self._body_limit(path)
        received = 0
        closed = False

        async def limited_receive() -> Message:
            nonlocal received, closed
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Answered here, because the framework reports any error while reading as a malformed body.
                    if not sent:
                        await refuse(413, "PAYLOAD_TOO_LARGE", f"The request is larger than {limit // 1000:,} KB.")
                    closed = True
                    raise _BodyTooLargeError
            return message

        try:
            if path.startswith("/api/") and path not in _UNLIMITED_PATHS:
                try:
                    self._limiter.check(client_address(scope, self._trusted))
                except RateLimitExceededError as exc:
                    METRICS.increment("http_rate_limited_total")
                    await refuse(429, exc.code, exc.message, {"Retry-After": str(exc.retry_after_seconds)})
                    return
            declared = headers.get("content-length", "")
            if declared.isdigit() and int(declared) > limit:
                await refuse(413, "PAYLOAD_TOO_LARGE", f"The request is larger than {limit // 1000:,} KB.")
                return
            await self.app(scope, limited_receive, send_with_headers)
        except _BodyTooLargeError:
            pass
        except Exception as exc:
            log.exception("unhandled_error", extra={"path": path, "error": type(exc).__name__})
            if sent:
                raise
            await refuse(
                500,
                "INTERNAL_ERROR",
                f"Something went wrong. An administrator finds it on the System page under the reference {request_id}.",
            )
        finally:
            elapsed = (time.perf_counter() - started) * 1000.0
            route = _route_label(scope)
            METRICS.observe_ms("http_request_duration_ms", elapsed, method=scope["method"], route=route)
            METRICS.increment("http_requests_total", method=scope["method"], route=route, status=str(status))
            if path.startswith("/api/"):
                TRACE.add(
                    "request", f"{scope['method']} {route}", str(status), is_problem=status >= 500, duration_ms=elapsed
                )
            log.info(
                "request",
                extra={"method": scope["method"], "route": route, "status": status, "duration_ms": round(elapsed, 1)},
            )
            request_id_var.reset(token)


def _route_label(scope: Scope) -> str:
    """The route's pattern, not the address, so that metrics stay bounded."""
    route: Any = scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str) and path:
        return path
    return "static" if not str(scope["path"]).startswith("/api/") else "unmatched"
