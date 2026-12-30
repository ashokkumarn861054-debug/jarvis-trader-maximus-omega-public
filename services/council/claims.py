"""Claims: the only form in which a member of the council can say something, and how each one is checked.

A claim is one sentence with its kind, its direction, how sure the member is, and the evidence it rests on. The checks
are made by fixed rules and not by another model. They can show that a claim does not follow from its evidence. They
cannot show that a claim will come true.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from core.security.guards import sanitize_untrusted_text
from services.agents.framework import AGENTS
from services.ai_gateway.contracts import AISource
from services.ai_gateway.verification import problems_in, unsupported_numbers
from services.council.evidence import Evidence

Kind = Literal["fact", "reading", "opinion"]
Direction = Literal["up", "down", "flat", "none"]
Certainty = Literal["low", "medium", "high"]
MAX_CLAIMS = 6
#: Dates in words. Pages and models write them in many ways, so they are left out when numbers are compared.
_DATES = re.compile(
    r"\b(?:\d{1,2}(?:st|nd|rd|th)?\s+)?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    r"(?:\s+\d{1,2}(?:st|nd|rd|th)?\b)?(?:,?\s+20\d\d)?|\b20\d\d\b",
    re.IGNORECASE,
)


class ClaimOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="One sentence, at most 45 words")
    kind: Kind = Field(description="fact: stated by the evidence. reading: follows from it. opinion: your judgement")
    direction: Direction = Field(description="Which way it points for the price, or none")
    certainty: Certainty
    evidence: list[str] = Field(description="Ids of the evidence it rests on, such as E3")
    rationale: str = Field(description="Why it follows from that evidence, in one sentence")


class MemberOut(BaseModel):
    """What a member that works from the evidence sends back."""

    model_config = ConfigDict(extra="forbid")

    claims: list[ClaimOut] = Field(description="Two to six separate claims")
    missing: list[str] = Field(description="What you would need to know and do not have, at most four")
    would_change_my_mind: str = Field(description="What would make you say the opposite")


class WebClaimOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="One sentence, at most 45 words, about something a page reports")
    kind: Literal["report", "event"] = Field(description="report: something that happened. event: a date ahead")
    direction: Direction = Field(description="Which way it points for the price, or none")
    certainty: Certainty
    results: list[int] = Field(description="Numbers of the search results that say so")


class WebOut(BaseModel):
    """What the member that searches the web sends back."""

    model_config = ConfigDict(extra="forbid")

    claims: list[WebClaimOut] = Field(description="At most six")
    missing: list[str] = Field(description="What you looked for and did not find, at most four")


@dataclass(frozen=True)
class Claim:
    id: str
    member: str
    text: str
    kind: str
    direction: str
    certainty: str
    evidence: tuple[str, ...] = ()
    rationale: str = ""
    sources: tuple[AISource, ...] = ()
    #: "holds", "reported", "opinion", "contested", or "dropped".
    state: str = "unchecked"
    why: str = ""

    @property
    def counts(self) -> bool:
        return self.state in ("holds", "contested")

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "member": self.member, "text": self.text, "kind": self.kind, "direction": self.direction,
            "certainty": self.certainty, "evidence": list(self.evidence), "rationale": self.rationale,
            "sources": [s.as_dict() for s in self.sources], "state": self.state, "why": self.why,
        }  # fmt: skip


@dataclass
class Answer:
    """One member's part in a session."""

    member: str
    state: str
    detail: str = ""
    model: str | None = None
    latency_ms: float | None = None
    cost_usd: float = 0.0
    details_removed: int = 0
    claims: list[Claim] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    would_change: str = ""
    sources: tuple[AISource, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "member": self.member, "state": self.state, "detail": self.detail, "model": self.model,
            "latency_ms": None if self.latency_ms is None else round(self.latency_ms, 1),
            "cost_usd": round(self.cost_usd, 6), "details_removed": self.details_removed,
            "claims": [c.id for c in self.claims], "missing": self.missing, "would_change": self.would_change,
            "sources": [s.as_dict() for s in self.sources],
        }  # fmt: skip


def _plain(text: str, limit: int = 400) -> str:
    """A model's or a page's words as one line, without hidden characters or instructions to a reader."""
    return " ".join(sanitize_untrusted_text(text)[0].split())[:limit]


def _certainty(confidence: float | None) -> str:
    return "low" if (confidence or 0.0) < 0.2 else "medium" if (confidence or 0.0) < 0.45 else "high"


def from_desk(member: str, evidence: Sequence[Evidence]) -> list[Claim]:
    """What the local desks say is what their agents calculated, word for word."""
    return [
        Claim(
            "", member, e.says, "fact" if e.stance is None else "reading", e.direction, _certainty(e.confidence),
            (e.id,), AGENTS[e.agent].method,
        )
        for e in evidence
    ]  # fmt: skip


def from_model(member: str, found: MemberOut) -> list[Claim]:
    return [
        Claim(
            "", member, _plain(c.text), c.kind, c.direction, c.certainty,
            tuple(dict.fromkeys(e.strip().upper() for e in c.evidence))[:6], _plain(c.rationale),
        )
        for c in found.claims[:MAX_CLAIMS] if c.text.strip()
    ]  # fmt: skip


def from_web(member: str, found: WebOut, sources: Sequence[AISource]) -> list[Claim]:
    known = {s.number: s for s in sources}
    return [
        Claim(
            "", member, _plain(c.text), c.kind, c.direction, c.certainty,
            sources=tuple(known[n] for n in dict.fromkeys(c.results) if n in known)[:4],
        )
        for c in found.claims[:MAX_CLAIMS] if c.text.strip()
    ]  # fmt: skip


def numbered(answers: Sequence[Answer]) -> list[Claim]:
    """Gives every claim its number, once all members have answered."""
    everything: list[Claim] = []
    for answer in answers:
        answer.claims = [
            replace(c, id=f"C{len(everything) + n}") for n, c in enumerate(answer.claims, start=1)
        ]  # fmt: skip
        everything += answer.claims
    return everything


def check(claim: Claim, evidence: Mapping[str, Evidence], desks: frozenset[str]) -> Claim:
    """The claim with its result. The reasons are short enough to stand beside it."""

    def told(state: str, why: str) -> Claim:
        return replace(claim, state=state, why=why)

    if claim.member in desks:
        return told("holds", f"Calculated on this computer ({claim.evidence[0]}).")
    if claim.kind in ("report", "event"):
        if not claim.sources:
            return told("dropped", "It names no page that the search returned.")
        pages = [f"{s.title} {s.snippet} {s.published or ''}" for s in claim.sources]
        if unsupported_numbers(_DATES.sub(" ", claim.text), pages):
            return told("dropped", "It contains a number that the pages it names do not show.")
        if problems_in(claim.text, [claim.text]):
            return told("dropped", "It promises an outcome.")
        hosts = ", ".join(dict.fromkeys((urlsplit(s.url).hostname or "").removeprefix("www.") for s in claim.sources))
        return told("reported", f"Reported by {hosts}. Not checked any further, and not market data.")
    unknown = [e for e in claim.evidence if e not in evidence]
    if unknown:
        return told("dropped", f"It names evidence that does not exist ({', '.join(unknown[:3])}).")
    if problems_in(claim.text, [claim.text]):
        return told("dropped", "It promises an outcome.")
    named = [evidence[e] for e in claim.evidence]
    everything = [[e.says, e.values] for e in evidence.values()]
    if unsupported_numbers(claim.text, everything):
        return told("dropped", "It contains a number that is nowhere in the evidence.")
    if claim.kind == "opinion":
        return told("opinion", "A judgement. There is nothing to check it against.")
    if not named:
        return told("dropped", "It names no evidence.")
    if unsupported_numbers(claim.text, [[e.says, e.values] for e in named]):
        return told("contested", "Its number is in the evidence, but not in the part that it names.")
    leans = {e.direction for e in named} - {"none", "flat"}
    if claim.direction in ("up", "down") and leans and claim.direction not in leans:
        return told("contested", "The evidence that it names points the other way.")
    return told("holds", "Its numbers and its direction agree with the evidence that it names.")
