"""Every route is given input that is wrong on purpose. None of it may crash the server.

The routes and the shapes of their bodies come from the application's own API description, so a new route is covered
without touching this file. A crash is an answer with status 500. A refusal (4xx) or "not available" (503) is fine.
"""

from __future__ import annotations

import copy
import io
import json
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from core.exceptions import ApexError
from tests.support.server import SHARE, Person, Server, running_server

#: How many cases the routes are divided into.
SHARES = 8
_TEXT: tuple[Any, ...] = (
    "",
    " ",
    "x" * 5_000,
    "NaN",
    "-1",
    "\u0000",
    "💥 ünïcode",
    "../../../etc/passwd",
    "<script>alert(1)</script>",
    "'; DROP TABLE users; --",
    "%s%n{0}",
    "9999-99-99",
    None,
    7,
    [],
    {},
)
_NUMBER: tuple[Any, ...] = (
    -1,
    0,
    1e308,
    -1e308,
    10**30,
    2**63,
    1e-320,
    float("nan"),
    float("inf"),
    float("-inf"),
    "abc",
    None,
    [],
    True,
)
_WHOLE_BODIES: tuple[str, ...] = ("", "{", "[]", "null", "1", '"text"', "{}", '{"a":' * 200 + "1" + "}" * 200)
_PATH_VALUES: tuple[str, ...] = ("nothing-here", "%00", "%2e%2e%2f%2e%2e", "x" * 300, "-1", "1e999", "%F0%9F%92%A5")
_QUERY_VALUES: tuple[str, ...] = ("", "abc", "-1", "0", "1e309", "nan", "inf", "x" * 500, "9999999999999999999")
_NAMED: dict[str, Any] = {
    "instrument": SHARE,
    "symbol": SHARE,
    "timeframe": "D1",
    "side": "BUY",
    "order_type": "MARKET",
    "quantity_lots": 1,
    "email": "nobody@example.test",
    "password": "a long enough password",
    "idempotency_key": "hostile-000001",
    "question": "How is the market?",
    "strategy_id": "ema_trend",
    "instruments": [SHARE, "TCS.NS"],
}


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    with running_server(tmp_path_factory.mktemp("hostile"), ai_daily_budget_usd=0.0) as running:
        yield running


@pytest.fixture(scope="module")
def admin(server: Server) -> Person:
    return server.person("hostile-admin", role="admin")


def _resolve(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    for key in ("anyOf", "allOf", "oneOf"):
        if key in schema:
            options = [o for o in schema[key] if o.get("type") != "null"]
            return _resolve(spec, options[0]) if options else {}
    return schema


def _plausible(spec: dict[str, Any], schema: dict[str, Any], name: str = "") -> Any:
    """A value of the right shape, so that a single wrong field is reached by the code behind the route."""
    if name in _NAMED:
        return copy.deepcopy(_NAMED[name])
    schema = _resolve(spec, schema)
    if "default" in schema and schema["default"] is not None:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        properties = schema.get("properties", {})
        return {key: _plausible(spec, value, key) for key, value in properties.items()}
    if kind == "array":
        return [_plausible(spec, schema.get("items", {}))]
    if kind in ("number", "integer"):
        return schema.get("minimum", schema.get("exclusiveMinimum", 0) + 1)
    if kind == "boolean":
        return False
    return "a" * max(1, schema.get("minLength", 1))


def _wrong_values(spec: dict[str, Any], schema: dict[str, Any]) -> tuple[Any, ...]:
    kind = _resolve(spec, schema).get("type")
    if kind in ("number", "integer"):
        return _NUMBER
    if kind == "string":
        return _TEXT
    if kind == "boolean":
        return ("maybe", 2, None, [])
    if kind == "array":
        return ([], [None], [""], ["x"] * 2_000, [float("nan")], "text", None)
    return ({}, {"a": float("nan")}, {"a" * 300: "b"}, {"a": [[[[1]]]]}, "text", 5, None)


def _bodies(spec: dict[str, Any], schema: dict[str, Any]) -> Iterator[str]:
    yield from _WHOLE_BODIES
    resolved = _resolve(spec, schema)
    base = _plausible(spec, resolved)
    yield json.dumps(base)
    if not isinstance(base, dict):
        return
    for name, field in resolved.get("properties", {}).items():
        yield json.dumps({k: v for k, v in base.items() if k != name})
        for value in _wrong_values(spec, field):
            yield json.dumps({**base, name: value})
    if resolved.get("additionalProperties") is not False:
        yield json.dumps({**base, "unexpected": "field"})


def _routes(spec: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            yield method.upper(), path, operation


def _url(path: str, value: str | None = None) -> str:
    filled = path
    for part in [p for p in path.split("/") if p.startswith("{")]:
        name = part.strip("{}")
        filled = filled.replace(part, value if value is not None else str(_NAMED.get(name, "nothing-here")))
    return filled


def _picture(width: int, height: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(out, format="PNG")
    return out.getvalue()


def _files() -> Iterator[tuple[str, bytes, str]]:
    yield "empty.png", b"", "image/png"
    yield "noise.png", bytes(range(256)) * 40, "image/png"
    yield "cut.png", _picture(64, 64)[:40], "image/png"
    yield "tiny.png", _picture(1, 1), "image/png"
    yield "wide.png", _picture(20_000, 2), "image/png"
    yield "page.html", b"<script>alert(1)</script>", "text/html"
    yield "../../evil.png", _picture(32, 32), "image/png"
    yield "text.csv", b"date,open,high,low,close\n2026-01-01,nan,inf,-1,abc\n", "text/csv"
    yield "nul.csv", b"\x00\x00\x00", "text/csv"


def _ask(client: TestClient, admin: Person, method: str, url: str, **kwargs: Any) -> tuple[int, str, float]:
    started = time.monotonic()
    headers = {**admin.headers, **kwargs.pop("headers", {})}
    answer = client.request(method, url, headers=headers, **kwargs)
    if answer.status_code == 401:
        # An earlier request changed the account. Sign in again, so that later ones still reach the code.
        user = admin.server.container.accounts.user_by_email(admin.email)
        admin.headers["Authorization"] = f"Bearer {admin.server.container.accounts.issue_token(user)}"
        answer = client.request(method, url, headers={**headers, **admin.headers}, **kwargs)
    return answer.status_code, answer.text[:300], time.monotonic() - started


@pytest.mark.divisible
@pytest.mark.parametrize("share", range(SHARES))
def test_no_input_crashes_a_route(server: Server, admin: Person, share: int) -> None:
    """Each case takes every eighth route, so that the cases can run beside each other."""
    spec = server.client.app.openapi()  # type: ignore[attr-defined]
    client = TestClient(server.client.app, raise_server_exceptions=False, base_url=str(server.client.base_url))
    crashes: list[str] = []
    slow: list[str] = []
    sent = 0

    def check(label: str, method: str, url: str, **kwargs: Any) -> None:
        nonlocal sent
        sent += 1
        status, text, seconds = _ask(client, admin, method, url, **kwargs)
        if status >= 500 and status != 503:
            crashes.append(f"{status} {method} {url} {label[:200]} -> {text[:160]}")
        if seconds > 15:
            slow.append(f"{seconds:.0f}s {method} {url} {label[:200]}")

    for method, path, operation in list(_routes(spec))[share::SHARES]:
        parameters = operation.get("parameters", [])
        if "{" in path:
            for value in _PATH_VALUES:
                check("path", method, _url(path, value))
        for parameter in parameters:
            if parameter["in"] == "query":
                for value in _QUERY_VALUES:
                    check(f"{parameter['name']}={value[:20]!r}", method, _url(path), params={parameter["name"]: value})
        content = operation.get("requestBody", {}).get("content", {})
        if "application/json" in content:
            for body in _bodies(spec, content["application/json"]["schema"]):
                check(body, method, _url(path), content=body, headers={"Content-Type": "application/json"})
        elif "multipart/form-data" in content:
            fields = _resolve(spec, content["multipart/form-data"]["schema"]).get("properties", {})
            file_field = next((n for n, f in fields.items() if f.get("format") == "binary"), "file")
            data = {n: str(_NAMED.get(n, "a")) for n in fields if n != file_field}
            for name, payload, kind in _files():
                check(name, method, _url(path), files={file_field: (name, payload, kind)}, data=data)
        else:
            check("no body", method, _url(path))

    # Whatever was accepted along the way must not break reading it back, or the background jobs.
    for method, path, _ in _routes(spec):
        if method == "GET":
            check("after everything else", method, _url(path))
    for job in server.container.worker.jobs:
        try:
            job.run()
        except ApexError:
            pass
        except Exception as exc:
            crashes.append(f"job {job.name}: {type(exc).__name__}: {exc}")

    assert sent > 1_000 // SHARES, "the API description gave too little to try"
    assert not crashes, f"{len(crashes)} crashes:\n" + "\n".join(crashes[:60])
    assert not slow, "too slow:\n" + "\n".join(slow[:20])
