"""What every one of the agents promises: a distinct job, declared inputs and outputs, limits, and no way to trade."""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest

from core.exceptions import JarvisError
from services.agents.framework import AGENTS, DIVISIONS, AgentContext, AgentSpec, Permission, clean
from tests.support.agents import FakeData, populate, run

ALL = list(AGENTS.values())


def test_there_are_more_than_a_hundred_agents_in_ten_divisions() -> None:
    assert len(ALL) >= 100
    assert [a.number for a in ALL] == list(range(1, len(ALL) + 1))
    assert {a.division for a in ALL} == set(DIVISIONS)


def test_every_agent_does_its_own_job() -> None:
    for field in ("title", "purpose", "method"):
        values = [getattr(a, field) for a in ALL]
        assert len(set(values)) == len(values), field
    bodies = [re.sub(r"^.*?\bdef \w+", "", inspect.getsource(a.run), count=1, flags=re.S) for a in ALL]
    assert len(set(bodies)) == len(bodies), "two agents run the same code"


@pytest.mark.parametrize("spec", ALL, ids=lambda s: s.id)
def test_contract(spec: AgentSpec) -> None:
    assert spec.title and spec.purpose.endswith((".", "?")) and spec.method
    assert spec.outputs and all(spec.outputs.values())
    assert spec.limitations and all(text.endswith(".") for text in spec.limitations)
    assert spec.params.model_config.get("extra") == "forbid"
    assert 1 <= spec.timeout_seconds <= 180
    described = spec.as_dict()
    assert described["implementation"].startswith("services.agents.divisions.")
    json.dumps(described)


@pytest.mark.parametrize("spec", ALL, ids=lambda s: s.id)
def test_without_any_prices_an_agent_says_why_instead_of_crashing(spec: AgentSpec) -> None:
    """The account and the application exist; no source has a single price."""
    instrument = "EURUSD" if spec.id == "macro_economic_intelligence" else "RELIANCE.NS"
    try:
        output = run(spec.id, populate(FakeData()), instrument)
    except JarvisError as exc:
        assert exc.message
        return
    json.dumps(clean(output.data))


def test_no_agent_has_a_way_to_place_an_order() -> None:
    assert {p.value for p in Permission} == {
        "read_market", "read_account", "read_research", "read_system", "preview_order",
    }  # fmt: skip
    offered = [name for name in dir(AgentContext) if not name.startswith("_")]
    assert not [n for n in offered if re.search(r"place|submit|cancel_order|modify|close_position|transfer", n)]


def test_every_agent_has_a_test_of_its_own_behaviour() -> None:
    folder = Path(__file__).parent
    tested = set()
    for path in folder.glob("test_division_*.py"):
        tested |= set(re.findall(r'\brun\(\s*"([a-z_0-9]+)"', path.read_text(encoding="utf-8")))
    assert sorted(set(AGENTS) - tested) == []
