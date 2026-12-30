"""Tells whether two headlines report the same thing, and whether they contradict each other.

Only words and numbers are compared. That finds the same story from two publishers and two reports of one decision
with different figures. It does not understand a text, so what it finds is shown as a hint and never as a verdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

_SMALL = frozenset(
    "a an and are as at be been by for from has have in into is it its of on or over says said say the that their to "
    "under was were will with after amid against today new per cent percent bps basis points point rs inr usd".split()
)
_WAYS = {
    "up": "raise raises raised hike hikes hiked increase increases increased rises rose lifts lifted higher",
    "down": "cut cuts lower lowers lowered reduce reduces reduced falls fell slashes slashed decrease decreases",
    "same": "hold holds held keep keeps kept maintain maintains maintained unchanged pause pauses paused steady",
}
_WAY = {word: way for way, words in _WAYS.items() for word in words.split()}
_NUMBER = re.compile(
    r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(%|percent|per\s+cent|bps|basis\s+points?|crores?|lakhs?|million|billion|trillion)?",
    re.IGNORECASE,
)
_SCALE = {"crore": 1e7, "lakh": 1e5, "million": 1e6, "billion": 1e9, "trillion": 1e12}
#: At least this many words in common, and this share of all words.
_COMMON, _ALIKE = 3, 0.6


@dataclass(frozen=True)
class Gist:
    """What is left of a headline: its telling words, the direction it reports, and its numbers."""

    words: frozenset[str]
    ways: frozenset[str]
    rates: frozenset[float]
    amounts: frozenset[float]


def gist(title: str) -> Gist:
    rates: set[float] = set()
    amounts: set[float] = set()
    for match in _NUMBER.finditer(title):
        value, unit = float(match[1].replace(",", "")), " ".join((match[2] or "").lower().split())
        if unit in ("%", "percent", "per cent"):
            rates.add(round(value, 4))
        elif unit.startswith(("bps", "basis")):
            rates.add(round(value / 100, 4))
        elif unit:
            amounts.add(value * _SCALE[unit.rstrip("s")])
        elif not (1900 <= value <= 2100 and "." not in match[1]):  # a year says nothing about the content
            amounts.add(value)
    words = re.findall(r"[a-z][a-z'&\-]*", _NUMBER.sub(" ", title.lower()))
    return Gist(
        frozenset(w.strip("'-") for w in words if w not in _SMALL and w not in _WAY and len(w) > 1),
        frozenset(_WAY[w] for w in words if w in _WAY),
        frozenset(rates),
        frozenset(amounts),
    )


def compare(first: Gist, second: Gist) -> Literal["same", "conflict"] | None:
    """``None`` when the headlines are about different things."""
    common = first.words & second.words
    if len(common) < _COMMON or len(common) / len(first.words | second.words) < _ALIKE:
        return None
    for ours, theirs in ((first.ways, second.ways), (first.rates, second.rates), (first.amounts, second.amounts)):
        if ours and theirs and not ours & theirs:
            return "conflict"
    return "same"


def plain_key(title: str) -> str:
    """The same headline always gives the same key, whatever its spacing, case, and punctuation."""
    return " ".join(re.findall(r"\w+", title.lower()))
