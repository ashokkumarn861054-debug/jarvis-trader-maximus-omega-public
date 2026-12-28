"""The reference pages are written from the code, so they have to match it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.build_reference import pages
from services.agents.registry import by_division

ROOT = Path(__file__).resolve().parent.parent.parent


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
