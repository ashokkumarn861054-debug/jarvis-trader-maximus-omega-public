"""Weighs the results of agents. The assistant and the council use the same rules.

Opinions are weighed by their confidence, and agreement matters as much as strength. The result says which way the
evidence leans and how clearly. It is not a probability, and most opinions only describe the past, so an answer always
says what the tests of prediction found.
"""

from __future__ import annotations

from typing import Any

from services.agents.framework import AgentResult, AgentStatus
from services.agents.tools import counted

#: Results that answer whether anything has predicted this instrument's next move better than chance. Most opinions
#: only describe the past, so an answer always says what these tests found.
#: What is kept about the origin of a price.
_ORIGIN = ("symbol", "source", "data_class", "state", "last_bar", "price_time")
_PROOF = {"technical_signal_validation": "useful", "time_series": "has_edge", "statistical_analysis": "has_memory"}


def weigh(results: list[AgentResult]) -> dict[str, Any]:
    """Weighs the opinions by their confidence. Agreement matters as much as strength."""
    views = [
        (float(r.stance), float(r.confidence or 0.0), r)
        for r in results
        if r.status is AgentStatus.OK and r.stance is not None and (r.confidence or 0.0) > 0.05
    ]
    total = sum(c for _, c, _ in views)
    if not views or total <= 0:
        return {"label": "no_view", "score": None, "confidence": 0.0, "agreement": None, "views": 0}
    score = sum(s * c for s, c, _ in views) / total
    direction = 1 if score >= 0 else -1
    agreement = sum(c for s, c, _ in views if s * direction > 0.05) / total
    strength = sum(c for _, c, _ in views) / len(views)
    confidence = min(0.7, strength * agreement * min(1.0, len(views) / 5))
    if abs(score) < 0.15 or agreement < 0.6:
        label = "mixed"
    else:
        label = "leans_up" if score > 0 else "leans_down"
    return {
        "label": label, "score": round(score, 3), "confidence": round(confidence, 3), "agreement": round(agreement, 3),
        "views": len(views),
    }  # fmt: skip


def proof_of(results: list[AgentResult]) -> dict[str, list[str]]:
    """The tests of whether anything predicts the next move, and the ones that found support for it."""
    tested, supported = [], []
    for r in results:
        if r.status is not AgentStatus.OK:
            continue
        if r.agent_id in _PROOF:
            found = bool(r.data.get(_PROOF[r.agent_id]))
        elif r.data.get("evidence") in ("some", "weak", "none"):
            found = r.data["evidence"] == "some"
        else:
            continue
        tested.append(r.title)
        if found:
            supported.append(r.title)
    return {"tested": tested, "supported": supported}


def proof_sentence(proof: dict[str, list[str]]) -> str:
    count, found = len(proof["tested"]), proof["supported"]
    if not count:
        return " Nothing was tested that could predict the next move, so this is not a forecast."
    if not found:
        none = "the one test found nothing" if count == 1 else f"none of the {count} tests found anything"
        return f" This describes the past and is not a forecast: {none} that predicts the next move better than chance."
    names = ", ".join(found)
    return f" {len(found)} of {counted(count, 'test')} found some support for predicting the next move: {names}."


def contradictions(results: list[AgentResult]) -> list[str]:
    strong = [r for r in results if r.stance is not None and (r.confidence or 0) >= 0.25]
    up = [r.title for r in strong if (r.stance or 0) >= 0.4]
    down = [r.title for r in strong if (r.stance or 0) <= -0.4]
    if up and down:
        return [f"{', '.join(up[:3])} point up while {', '.join(down[:3])} point down."]
    return []


def arguments_against(results: list[AgentResult], view: dict[str, Any]) -> list[str]:
    direction = 1 if (view["score"] or 0) >= 0 else -1
    opposed = sorted(
        (r for r in results if r.stance is not None and r.stance * direction < -0.1),
        key=lambda r: -(r.confidence or 0),
    )
    return [f"{r.title}: {r.summary}" for r in opposed[:3]]


def real_data(results: list[AgentResult], simulated: bool) -> bool | None:
    """Whether every price behind the answer was real. ``None`` when no price was used at all."""
    if simulated:
        return False
    flags = [r.is_real_data for r in results if r.is_real_data is not None]
    return all(flags) if flags else None


def price_sources(results: list[AgentResult]) -> list[dict[str, Any]]:
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for r in results:
        for s in r.sources:
            key = (str(s.get("symbol")), str(s.get("source")))
            found.setdefault(key, {k: s.get(k) for k in _ORIGIN})
    return list(found.values())[:30]


LEAN = {"leans_up": "leans up", "leans_down": "leans down", "mixed": "is mixed", "no_view": "gives no direction"}
