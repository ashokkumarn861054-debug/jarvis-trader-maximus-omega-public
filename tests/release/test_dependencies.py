"""The two lists of tested package versions must match what pyproject.toml asks for, and each other."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _name(requirement: str) -> str:
    return re.split(r"[\[<>=!~; ]", requirement, maxsplit=1)[0].lower().replace("_", "-")


def _pinned(file: str) -> dict[str, str]:
    lines = (ROOT / file).read_text(encoding="utf-8").splitlines()
    pins = (line.split(";")[0].strip() for line in lines if re.match(r"[A-Za-z0-9]", line))
    return {_name(pin): pin.split("==")[1] for pin in pins}


def test_every_declared_package_is_pinned_where_it_is_installed_from() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = project["optional-dependencies"]
    run = {_name(r) for r in (*project["dependencies"], *extras["ml"], *extras["mcp"])}
    develop = run | {_name(r) for r in extras["dev"]}
    assert run - set(_pinned("requirements.txt")) == set()
    assert develop - set(_pinned("requirements-dev.txt")) == set()


def test_the_tests_run_with_the_versions_that_people_install() -> None:
    installed, tested = _pinned("requirements.txt"), _pinned("requirements-dev.txt")
    assert len(installed) > 40
    assert {k: (v, tested.get(k)) for k, v in installed.items() if tested.get(k) != v} == {}
