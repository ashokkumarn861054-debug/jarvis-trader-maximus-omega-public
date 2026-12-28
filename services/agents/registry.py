"""Loads every division, so that ``AGENTS`` holds the whole catalogue."""

from __future__ import annotations

from importlib import import_module

from core.exceptions import NotFoundError
from services.agents.framework import AGENTS, DIVISIONS, AgentSpec

_MODULES = (
    "a_market",
    "b_technical",
    "c_quant",
    "d_microstructure",
    "e_learning",
    "f_strategies",
    "g_risk",
    "h_execution",
    "i_operations",
    "j_governance",
)

for _name in _MODULES:
    import_module(f"services.agents.divisions.{_name}")


def get_agent(agent_id: str) -> AgentSpec:
    spec = AGENTS.get(agent_id)
    if spec is None:
        raise NotFoundError(f"There is no agent called '{agent_id[:60]}'.")
    return spec


def by_division() -> dict[str, list[AgentSpec]]:
    return {letter: [a for a in AGENTS.values() if a.division == letter] for letter in DIVISIONS}
