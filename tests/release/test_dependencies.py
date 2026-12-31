"""The two lists of tested package versions must match what pyproject.toml asks for, and each other."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _name(requirement: str) -> str:
    return re.split(r"[\[<>=!~; ]", requirement, maxsplit=1)[0].lower().replace("_", "-")


def _pinned(file: str) -> dict[str, str]:
    lines = (ROOT / file).read_text(encoding="utf-8").splitlines()
    pins = (line.split(";")[0].strip(" \\") for line in lines if re.match(r"[A-Za-z0-9]", line))
    return {_name(pin): pin.split("==")[1] for pin in pins}


def test_every_declared_package_is_pinned_where_it_is_installed_from() -> None:
    whole = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = whole["project"]
    extras = project["optional-dependencies"]
    run = {_name(r) for r in (*project["dependencies"], *extras["ml"], *extras["mcp"])}
    companion = {_name(r) for r in whole["dependency-groups"]["companion"]}
    develop = run | companion | {_name(r) for r in extras["dev"]}
    assert run - set(_pinned("requirements.txt")) == set()
    assert companion - set(_pinned("requirements-companion.txt")) == set()
    assert develop - set(_pinned("requirements-dev.txt")) == set()


def test_the_tests_run_with_the_versions_that_people_install() -> None:
    installed, tested = _pinned("requirements.txt"), _pinned("requirements-dev.txt")
    assert len(installed) > 40
    assert {k: (v, tested.get(k)) for k, v in installed.items() if tested.get(k) != v} == {}
    companion = _pinned("requirements-companion.txt")
    assert {k: (v, tested.get(k)) for k, v in companion.items() if tested.get(k) != v} == {}


def test_every_package_file_is_checked_against_a_known_checksum() -> None:
    """With a checksum on every entry, pip refuses a file that is not the one these lists were made with."""
    for file in ("requirements.txt", "requirements-companion.txt", "requirements-dev.txt"):
        text = (ROOT / file).read_text(encoding="utf-8")
        entries = re.split(r"\n(?=[A-Za-z0-9])", text)[1:]
        assert len(entries) >= len(_pinned(file)) > 0
        assert [e.split(" ")[0] for e in entries if not re.search(r"--hash=sha256:[0-9a-f]{64}", e)] == []
        assert "://" not in text  # Every package comes from the index, none from an address of its own.


def test_the_companion_runs_with_its_own_short_list() -> None:
    """Its environment holds nothing of the application, so nothing it loads may need more than that list."""
    listed = {"httpx", "PySide6"}
    needed: set[str] = set()
    for file in (ROOT / "apps" / "companion").glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            names += [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            needed |= {n.split(".")[0] for n in names if n.split(".")[0] not in sys.stdlib_module_names}
            own = [n for n in names if n.split(".")[0] in ("core", "services", "adapters", "infrastructure")]
            assert set(own) <= {"core.configuration.envfile"}, (file.name, own)
    assert needed - {"apps", "core"} == listed


def test_large_packages_wait_until_they_are_needed() -> None:
    """They make up a third of the memory and half of the start, and showing prices needs none of them."""
    program = "import json, sys, apps.api.main; print(json.dumps(sorted(sys.modules)))"
    answer = subprocess.run([sys.executable, "-c", program], cwd=ROOT, capture_output=True, check=True, timeout=120)
    loaded = set(json.loads(answer.stdout))
    assert "scipy" in loaded, "the program did not load the application"
    assert not loaded & {"sklearn", "pandas", "xgboost", "anthropic", "mcp", "PySide6", "matplotlib"}
