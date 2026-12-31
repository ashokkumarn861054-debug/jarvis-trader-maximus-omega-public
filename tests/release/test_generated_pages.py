"""The reference pages are written from the code, so they have to match it."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from apps.api.main import ROUTERS
from scripts import build_verification_report as verification
from scripts.build_reference import pages
from services.agents.registry import by_division
from tests.levels import level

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
    read = {name for path in sources for name in re.findall(r"APEX_[A-Z0-9_]+[A-Z0-9]", path.read_text("utf-8"))}
    page = (ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
    assert sorted(name for name in read if f"`{name}`" not in page) == []


def test_every_route_named_in_the_documentation_exists() -> None:
    routes: set[tuple[str, str]] = set()
    for module in ROUTERS:
        for route in module.router.routes:
            routes |= {(method, _shape(route.path)) for method in getattr(route, "methods", None) or ()}
    pages_read = [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]
    mentioned = {
        (page.name, method, _shape(path))
        for page in pages_read
        for method, path in re.findall(r"\b(GET|POST|PUT|DELETE|PATCH) (/api/v1/[^\s`)?]+)", page.read_text("utf-8"))
    }
    assert sorted(m for m in mentioned if (m[1], m[2]) not in routes) == []


def test_every_test_named_in_the_documentation_exists() -> None:
    """A protection is proved by its test, so a page must not go on naming one that is gone."""
    missing = []
    for page in sorted((ROOT / "docs").rglob("*.md")):
        for file, name in set(re.findall(r"(tests/[a-z_/]+\.py)::(test_[a-z0-9_]+)", page.read_text("utf-8"))):
            source = ROOT / file
            if not source.is_file() or f"def {name}(" not in source.read_text("utf-8"):
                missing.append(f"{page.name}: {file}::{name}")
    assert missing == []
    threats = (ROOT / "docs" / "security" / "THREAT_MODEL.md").read_text("utf-8")
    described = re.findall(r"^### (\d+)\. ", threats, re.M)
    proved = re.findall(r"^\| (\d+) \| `tests/", threats, re.M)
    assert described == proved == [str(n) for n in range(1, 15)]


def test_every_link_between_the_pages_leads_somewhere() -> None:
    broken = []
    for page in [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]:
        text = re.sub(r"```.*?```", "", page.read_text("utf-8"), flags=re.S)
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            file, _, anchor = target.partition("#")
            goal = (page.parent / file).resolve() if file else page
            if not goal.exists():
                broken.append(f"{page.name}: {target}")
            elif anchor and goal.suffix == ".md":
                heads = re.findall(r"^#+ (.+)$", goal.read_text("utf-8"), re.M)
                names = {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-") for h in heads}
                if anchor not in names:
                    broken.append(f"{page.name}: {target} has no such heading")
    assert broken == []


def test_the_verification_report_says_what_the_result_files_say() -> None:
    evidence = verification.load()
    shown = verification.PAGE.read_text(encoding="utf-8")
    assert shown == verification.render(evidence), "run: python scripts/build_verification_report.py"
    checks = evidence["verify"]
    assert checks["tests"]["failed"] == 0 and all(r["state"] == "passed" for r in checks["results"])
    assert sum(checks["tests"]["levels"].values()) == checks["tests"]["selected"] - checks["tests"]["skipped"]
    assert "L2" not in checks["tests"]["levels"], "no automated test reaches a real account"


def test_every_test_folder_has_a_level_and_is_described() -> None:
    folders = {p.parent.name for p in (ROOT / "tests").glob("*/test_*.py")}
    told = (ROOT / "docs" / "TESTING.md").read_text(encoding="utf-8")
    assert {level(f"tests/{name}/test_x.py") for name in folders} == {"L0", "L1"}
    assert level("tests/release/test_journey.py") == level("tests.api.test_x") == "L1"
    assert level("tests/quant/test_x.py") == level("tests.quant.test_x") == "L0"
    assert not [name for name in folders if f"`tests/{name}`" not in told]
