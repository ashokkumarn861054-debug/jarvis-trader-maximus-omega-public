"""Checks on the repository itself: the pages only call routes that exist, and no secret is committed."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from apps.api.main import create_app
from core.configuration.settings import DEFAULT_MARKET_DATA_PROVIDERS
from core.contracts.vocabulary import source_name
from scripts.security_scan import scan_repository
from tests.support.server import test_settings

ROOT = Path(__file__).resolve().parents[2]
METHODS = {
    "get": "get", "post": "post", "put": "put", "remove": "delete",
    "upload": "post", "uploadForImage": "post", "image": "get",
}  # fmt: skip


def _first_argument(source: str, start: int) -> str:
    """The text of the first argument of a call, given the position just after its opening bracket."""
    depth, quote, i = 0, "", start
    while i < len(source):
        char = source[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote and not (quote == "`" and depth < 0):
                quote = ""
        elif char in "\"'`":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif char == "," and depth == 0:
            break
        i += 1
    return source[start:i]


def _path(literal: str) -> str:
    """A route from a JavaScript string: inserted values become ``{}`` and the query string goes."""
    # An inserted value that follows a "/" is part of the path. Anything inserted elsewhere is a query string.
    literal = re.sub(r"(?<=/)\$\{(?:[^{}]|\{[^{}]*\})*\}", "{}", literal).split("${")[0]
    return literal.split("?")[0].rstrip("/") or "/"


def web_calls() -> list[tuple[str, str, str]]:
    calls = []
    for file in sorted((ROOT / "apps" / "web" / "js").rglob("*.js")):
        source = file.read_text(encoding="utf-8")
        for match in re.finditer(r"\bapi\.(get|post|put|remove|upload|uploadForImage|image)\(", source):
            argument = _first_argument(source, match.end())
            literals = [a or b for a, b in re.findall(r"\"(/[^\"]*)\"|`(/[^`]*)`", argument)]
            where = f"{file.name}:{source.count(chr(10), 0, match.start()) + 1}"
            assert literals, f"{where} calls the server with a path this check cannot read: {argument.strip()}"
            calls += [(METHODS[match.group(1)], _path(literal), where) for literal in literals]
    return calls


def test_every_call_the_pages_make_has_a_route(tmp_path: Path) -> None:
    schema = create_app(test_settings(tmp_path)).openapi()
    routes = [
        (method, re.compile(re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(path.removeprefix("/api/v1")))))
        for path, operations in schema["paths"].items()
        for method in operations
    ]
    calls = web_calls()
    assert len(calls) > 80, "the pages make many calls; finding few means this check no longer reads them"
    missing = [
        f"{where}: {method.upper()} {path}"
        for method, path, where in calls
        if not any(method == known and pattern.fullmatch(path) for known, pattern in routes)
    ]
    assert missing == []


def test_no_secret_is_committed() -> None:
    assert scan_repository(ROOT) == []


@pytest.mark.parametrize(
    ("label", "secret"),
    [
        ("Anthropic API key", "sk-ant-api03-" + "Ab1_-" * 8),
        ("OpenAI API key", "sk-proj-" + "Ab1_-" * 8),
        ("OpenAI API key", "sk-" + "Ab12" * 8),
        ("Google API key", "AIza" + "Ab1_-" * 7),
        ("GitHub token", "ghp_" + "Ab12" * 9),
        ("AWS access key", "AKIA" + "ABCD" * 4),
        ("Private key", "-----BEGIN " + "RSA PRIVATE KEY-----"),
    ],
)
def test_the_scanner_finds_a_committed_secret(tmp_path: Path, label: str, secret: str) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)  # noqa: S607
    (tmp_path / "notes.txt").write_text(f"token = {secret}\n", encoding="utf-8")
    subprocess.run(["git", "add", "notes.txt"], cwd=tmp_path, check=True)  # noqa: S607
    assert scan_repository(tmp_path) == [f"notes.txt: matched {label}"]


def test_the_unfixed_pillow_advisory_stays_out_of_reach() -> None:
    """The dependency audit skips CVE-2026-137940 only because nothing here uses ImageMath or reads TIFF files."""
    sources = [
        p for folder in ("apps", "core", "services", "infrastructure", "scripts") for p in (ROOT / folder).rglob("*.py")
    ]
    assert sources
    assert [str(p.relative_to(ROOT)) for p in sources if "ImageMath" in p.read_text(encoding="utf-8")] == []


def _needed_to_start(script: Path, web: Path) -> set[str]:
    """The script and everything it imports before it runs, as the addresses the browser asks for."""
    found: set[Path] = set()
    waiting = [script.resolve()]
    while waiting:
        file = waiting.pop()
        if file not in found:
            found.add(file)
            text = file.read_text(encoding="utf-8")
            waiting += [
                (file.parent / m).resolve() for m in re.findall(r"^(?:im|ex)port\s[^;]*?from \"(.+?)\"", text, re.M)
            ]
    return {f"/web/{file.relative_to(web.resolve()).as_posix()}" for file in found}


def test_the_page_can_be_installed_on_a_phone(tmp_path: Path) -> None:
    web = ROOT / "apps" / "web"
    manifest = json.loads((web / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert (manifest["start_url"], manifest["display"]) == ("/", "standalone")
    for icon in manifest["icons"]:
        with Image.open(web / icon["src"].removeprefix("/web/")) as picture:
            assert f"{picture.width}x{picture.height}" == icon["sizes"], icon["src"]
    worker = (web / "sw.js").read_text(encoding="utf-8")
    kept = json.loads(re.search(r"const SHELL = (\[.*?\]);", worker, re.S).group(1))  # type: ignore[union-attr]
    assert not _needed_to_start(web / "js" / "app.js", web) - set(kept), "without a network the page would not start"
    with TestClient(create_app(test_settings(tmp_path))) as client:
        for path in [*kept, "/sw.js"]:
            assert client.get(path).status_code == 200, path
    assert not [p for p in kept if p.startswith("/api/")], "answers of the API must never be kept for offline use"


def test_a_price_source_has_one_name() -> None:
    """The pages and the sentences that the server writes call a source the same."""
    script = (ROOT / "apps" / "web" / "js" / "ui.js").read_text(encoding="utf-8")
    listed = re.search(r"const SOURCES = \{(.+?)\};", script).group(1)  # type: ignore[union-attr]
    names = dict(re.findall(r'(\w+): "([^"]+)"', listed))
    assert {source: source_name(source).removeprefix("the ") for source in names} == names
    assert {source for source in DEFAULT_MARKET_DATA_PROVIDERS if "_" in source} <= set(names)
    assert source_name("upstox") == "Upstox"
