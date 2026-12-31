"""The numbered evidence that every member of the council gets, and nothing else.

It comes from the agents' calculations and carries its source and time. It holds no name, no account number, and no
money amount of the person: what the account needs to know stays on this computer.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from core.contracts.vocabulary import source_name
from services.agents.framework import AGENTS, AgentResult, AgentStatus, Need

MAX_ITEMS = 24
_MAX_VALUES = 8
#: Results that describe the person's own account. They are used for the action at the end and never sent anywhere.
_PRIVATE = frozenset({Need.ACCOUNT, Need.ORDER_PREVIEW, Need.SYSTEM, Need.EXPERIMENTS, Need.FORECASTS})
#: Agents that measure one thing in different ways. What they agree on is one observation and not several.
_ONE_THING = {a: "trend" for a in ("trend", "multi_timeframe", "market_structure", "regime_detection")}


@dataclass(frozen=True)
class Evidence:
    id: str
    agent: str
    title: str
    division: str
    says: str
    values: dict[str, Any]
    stance: float | None
    confidence: float | None
    real: bool | None
    as_of: str | None
    sources: tuple[str, ...]
    run_id: str | None

    @property
    def about(self) -> str:
        """What was measured. Evidence about the same thing does not count twice."""
        return _ONE_THING.get(self.agent, self.agent)

    @property
    def direction(self) -> str:
        if self.stance is None:
            return "none"
        return "up" if self.stance > 0.1 else "down" if self.stance < -0.1 else "flat"

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "agent": self.agent, "title": self.title, "division": self.division, "says": self.says,
            "values": self.values, "direction": self.direction, "real": self.real, "as_of": self.as_of,
            "sources": list(self.sources), "run_id": self.run_id,
        }  # fmt: skip

    def as_line(self) -> str:
        """How a model sees it: short, dated, and with its source."""
        origin = ", ".join(self.sources) or "no price source"
        values = json.dumps(self.values, default=str, separators=(",", ":"))
        return f"{self.id} | {self.title} | {origin} | as of {self.as_of or 'unknown'} | {self.says} | {values}"


def _short(data: dict[str, Any]) -> dict[str, Any]:
    """The first few single values. Long lists stay here: a model does not need them to judge the result."""
    kept: dict[str, Any] = {}
    for key, value in data.items():
        if len(kept) == _MAX_VALUES:
            break
        if isinstance(value, bool) or (isinstance(value, str) and len(value) <= 80):
            kept[key] = value
        elif isinstance(value, int | float) and math.isfinite(value):
            kept[key] = float(f"{value:.6g}") if isinstance(value, float) else value
    return kept


def gather(results: Sequence[AgentResult]) -> list[Evidence]:
    found: list[Evidence] = []
    for r in results:
        if r.status is not AgentStatus.OK or set(AGENTS[r.agent_id].needs) & _PRIVATE:
            continue
        times = [str(s.get("price_time") or s.get("last_bar") or "") for s in r.sources]
        prices = [f"{s['symbol']} from {source_name(str(s['source']))}" for s in r.sources if s.get("source")]
        found.append(
            Evidence(
                f"E{len(found) + 1}", r.agent_id, r.title, r.division, r.summary, _short(r.data), r.stance,
                r.confidence, r.is_real_data, max(times, default="") or None,
                tuple(dict.fromkeys(prices))[:3],
                r.run_id,
            )
        )  # fmt: skip
        if len(found) == MAX_ITEMS:
            break
    return found
