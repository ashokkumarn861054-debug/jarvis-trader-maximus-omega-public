"""The reference pages are written from the code, so they have to match it."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from apps.api.main import ROUTERS
from scripts.build_reference import pages
from services.agents.registry import by_division

ROOT = Path(__file__).resolve().parent.parent.parent


def _shape(path: str) -> str:
    """A path with every parameter written the same way, so that names do not have to match."""
    return re.sub(r"\{[^}]*\}", "{}", path.rstrip("."))


@pytest.mark.parametrize("name", sorted(pages()))
def test_the_reference_page_is_current(name: str) -> None:
    on_disk = (ROOT / name).read_text(encoding="utf-8")
    assert on_disk == pages()[name], f"{name} is out of date: run python scripts/build_reference.py"


def test_the_agent_registry_lists_exactly_the_agents_that_exist() -> None:
    listed = json.loads((ROOT / "agents_registry.json").read_text(encoding="utf-8"))
    ids = [row["id"] for row in listed["agents"]]
    assert sorted(ids) == sorted(spec.id for specs in by_division().values() for spec in specs)
    assert len(ids) == len(set(ids))
    assert listed["total"] == len(ids)


def test_every_environment_variable_the_application_reads_is_documented() -> None:
    sources = [ROOT / "core" / "configuration" / "settings.py", ROOT / "core" / "configuration" / "envfile.py"]
    sources += sorted((ROOT / "scripts").glob("*.py"))
    read = {name for path in sources for name in re.findall(r"JARVIS_[A-Z0-9_]+[A-Z0-9]", path.read_text("utf-8"))}
    page = (ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
    assert sorted(name for name in read if f"`{name}`" not in page) == []


def test_every_route_named_in_the_documentation_exists() -> None:
    routes: set[tuple[str, str]] = set()
    for module in ROUTERS:
        for route in module.router.routes:
            routes |= {(method, _shape(route.path)) for method in getattr(route, "methods", None) or ()}
    pages_read = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
    mentioned = {
        (page.name, method, _shape(path))
        for page in pages_read
        for method, path in re.findall(r"\b(GET|POST|PUT|DELETE|PATCH) (/api/v1/[^\s`)?]+)", page.read_text("utf-8"))
    }
    assert sorted(m for m in mentioned if (m[1], m[2]) not in routes) == []
