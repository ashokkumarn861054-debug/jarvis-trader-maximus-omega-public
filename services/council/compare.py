"""Finds repeated reasoning, shared sources, and disagreement. All of it by counting, none of it by a model.

Members that read the same prices are not independent witnesses. Counting their votes would make one observation look
like many, so claims that say the same thing are counted once, and the count is never turned into a probability.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from services.agents.tools import counted
from services.council.claims import Claim
from services.council.evidence import Evidence

_WORD = re.compile(r"[a-z]{4,}")
_COMMON = frozenset("that this with from have been than which while their there about would could price prices".split())
_ALIKE = 0.5
POINTS = ("up", "down", "flat", "none")


def _words(text: str) -> frozenset[str]:
    return frozenset(_WORD.findall(text.lower())) - _COMMON


def _same(a: Claim, b: Claim, evidence: Mapping[str, Evidence]) -> bool:
    if a.direction != b.direction:
        return False
    if a.evidence and set(a.evidence) == set(b.evidence):
        return True
    if a.direction in ("up", "down"):
        measured = [{evidence[e].about for e in c.evidence if e in evidence} for c in (a, b)]
        if measured[0] and measured[0] == measured[1]:
            return True
    one, two = _words(a.text), _words(b.text)
    return bool(one and two) and len(one & two) / len(one | two) >= _ALIKE


def groups(claims: Sequence[Claim], evidence: Mapping[str, Evidence]) -> list[list[Claim]]:
    """Claims that say the same thing, from whichever member, in one group.

    Four ways to measure a trend that all point down are one observation, and so are they together with a model that
    read them.
    """
    found: list[list[Claim]] = []
    for claim in claims:
        home = next((g for g in found if any(_same(claim, other, evidence) for other in g)), None)
        if home is None:
            found.append([claim])
        else:
            home.append(claim)
    return found


def overlap(
    claims: Sequence[Claim],
    evidence: Mapping[str, Evidence],
    makers: Mapping[str, str],
    answered: Sequence[str],
    symbol: str,
) -> dict[str, Any]:
    """What the members share. ``makers`` says who made the model behind each member that uses one."""
    together = groups(claims, evidence)
    used = {e for c in claims for e in c.evidence if e in evidence}
    prices = sorted({s for e in used for s in evidence[e].sources}, key=lambda s: (not s.startswith(f"{symbol} "), s))
    makers_used = {makers[m] for m in answered if m in makers}
    notes = []
    if prices:
        shown = ", ".join(prices[:3]) + (f", and {len(prices) - 3} more" if len(prices) > 3 else "")
        notes.append(f"All members read the same prices ({shown}), so agreement between them is weak support.")
    if len(makers_used) == 1:
        notes.append("Only one company's model took part, so no other company's model could correct its habits.")
    elif len(makers_used) > 1:
        notes.append(f"Models from {counted(len(makers_used), 'company', 'companies')} took part. They learned from "
                     "much of the same public text, so they can share the same mistakes.")  # fmt: skip
    else:
        notes.append("No AI model took part. Every claim is a calculation of this program.")
    return {
        "claims": len(claims), "separate": len(together),
        "repeated": [[c.id for c in g] for g in together if len(g) > 1],
        "makers": sorted(makers_used), "prices": prices, "notes": notes,
    }  # fmt: skip


def balance(claims: Sequence[Claim], evidence: Mapping[str, Evidence]) -> dict[str, Any]:
    """How many separate arguments point each way, among those that passed their checks."""
    kept = groups([c for c in claims if c.counts], evidence)
    ways: dict[str, list[list[str]]] = {way: [] for way in POINTS}
    for group in kept:
        ways[group[0].direction].append([c.id for c in group])
    up, down, flat = (len(ways[w]) for w in ("up", "down", "flat"))
    if up + down + flat == 0:
        text = "No argument points up or down."
    else:
        text = (f"After removing repeats, {counted(up, 'argument')} point up, {down} down, and {flat} sideways. This "
                "is a count of arguments, not a probability.")  # fmt: skip
        text = text.replace("1 argument point ", "1 argument points ")
    return {"ways": ways, "up": up, "down": down, "flat": flat, "text": text}


def _listed(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def disagreements(claims: Sequence[Claim], names: Mapping[str, str]) -> list[dict[str, Any]]:
    """Members who read the same evidence in opposite ways, and the two camps on the direction."""
    found: list[dict[str, Any]] = []
    pointed = [c for c in claims if c.direction in ("up", "down") and c.state != "dropped"]
    for item in sorted({e for c in pointed for e in c.evidence}, key=lambda e: (len(e), e)):
        read = [c for c in pointed if item in c.evidence]
        ways = {way: list(dict.fromkeys(names[c.member] for c in read if c.direction == way)) for way in ("up", "down")}
        # One member that names a figure on both sides weighs it. That is no disagreement with another.
        if any(one != other for one in ways["up"] for other in ways["down"]):
            found.append({
                "about": f"what {item} means", "claims": [c.id for c in read],
                "text": f"{_listed(ways['up'])} read it as pointing up, {_listed(ways['down'])} as pointing down.",
            })  # fmt: skip
    camps = {way: list(dict.fromkeys(names[c.member] for c in pointed if c.direction == way)) for way in ("up", "down")}
    if camps["up"] and camps["down"]:
        found.append({
            "about": "the direction", "claims": [c.id for c in pointed][:12],
            "text": f"Arguments for up came from {_listed(camps['up'])}, and arguments for down from "
                    f"{_listed(camps['down'])}.",
        })  # fmt: skip
    return found[:8]
