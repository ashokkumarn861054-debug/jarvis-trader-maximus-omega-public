"""The tone of a headline by counting words. It is a rough hint: a word list misses irony and context."""

from __future__ import annotations

import re

_POSITIVE = frozenset(
    "beat beats surge surges surged rally rallies rallied strong stronger growth grows grew upgrade upgraded upgrades "
    "record profit profits gain gains gained jump jumps jumped soar soars soared rise rises rose expansion approval "
    "approved bullish hawkish outperform buyback dividend wins won raises raised boost boosts".split()
)
_NEGATIVE = frozenset(
    "miss misses missed plunge plunges plunged crash crashes weak weaker recession downgrade downgraded downgrades "
    "loss losses fall falls fell drop drops dropped slump slumps slumped decline declines declined fraud probe raid "
    "default defaults bearish dovish underperform cut cuts lawsuit penalty fine fined resigns halt halted "
    "contraction warning warns".split()
)
_NEGATORS = frozenset("not no never without fails failed cannot hardly".split())
#: Phrases whose words have another meaning, such as the cut-off yield of an auction.
_NEUTRAL = re.compile(r"cut-?\s?offs?\b|short[- ]?cuts?\b|fine[- ]tun\w*|loss of (certificate|share)s?")


def tone(text: str) -> float | None:
    """From -1 to 1, or ``None`` when no word has a tone. A word after "not" or "fails to" counts the other way."""
    words = re.findall(r"[a-z']+", _NEUTRAL.sub(" ", text.lower()))
    total = found = 0
    for position, word in enumerate(words):
        value = 1 if word in _POSITIVE else -1 if word in _NEGATIVE else 0
        if not value:
            continue
        if any(w in _NEGATORS or w.endswith("n't") for w in words[max(0, position - 3) : position]):
            value = -value
        total += value
        found += 1
    return round(total / found, 3) if found else None


def sentiment(text: str) -> float:
    """The tone as a number, with 0 where there is none."""
    return tone(text) or 0.0
