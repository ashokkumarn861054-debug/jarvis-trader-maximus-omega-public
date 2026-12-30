"""Turns what the application answers into the few lines that fit into the panel."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from apps.companion.moods import NAMES

_STATE = {
    "holds": "checked", "contested": "another member disagrees", "reported": "from a web page, not checked here",
    "opinion": "an opinion", "dropped": "left out, because its numbers were not in the material",
}  # fmt: skip


@dataclass(frozen=True)
class Answer:
    text: str
    #: What must be known to judge the text, such as that prices are simulated.
    note: str = ""
    #: Where all of it can be read.
    page: str = ""
    instrument: str | None = None


def from_jarvis(found: dict[str, Any]) -> Answer:
    real = (found.get("data") or {}).get("real")
    notes = ["The prices are simulated. This says nothing about a real market."] if real is False else []
    if found.get("proposal"):
        notes.append("An order can be prepared from this in the workstation. Nothing was ordered.")
    session = found.get("session_id")
    return Answer(
        found.get("answer") or "There is no answer.",
        " ".join(notes),
        f"assistant/{session}" if session else "",
        found.get("instrument"),
    )


def from_council(found: dict[str, Any], member: str) -> Answer:
    """What one member of the council said, each sentence with the result of its check."""
    page, name = f"council/{found['id']}", NAMES[member]
    part = next((m for m in found.get("members", []) if m["member"] == member), None)
    if found["state"] != "done" and found.get("problem"):
        return Answer(found["problem"], page=page, instrument=found.get("instrument"))
    if part is None or part["state"] != "answered":
        why = (part or {}).get("detail") or "It was not asked."
        return Answer(f"{name} did not answer. {why}", page=page, instrument=found.get("instrument"))
    mine = [c for c in found.get("claims", []) if c["member"] == member]
    lines = [f"• {c['text']} ({_STATE.get(c['state'], c['state'])})" for c in mine]
    text = "\n".join(lines) or f"{name} found nothing to say about this."
    summary = (found.get("summary") or {}).get("text")
    if summary:
        text += f"\n\nThe check by this application's own agents: {summary}"
    model = f"Answered by {part['model']}. " if part.get("model") else ""
    return Answer(text, f"{model}This is not advice, and nothing was ordered.", page, found.get("instrument"))
