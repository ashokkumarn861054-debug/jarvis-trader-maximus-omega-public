"""Checks a model's text against the evidence it was given, before anyone sees it."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

from core.money import plain

_NUMBER = re.compile(r"(?<![\w.])[-+−]?\d[\d,]*(?:\.\d+)?(?![\w])")
#: Promises that no analysis can keep.
_PROMISES = re.compile(
    r"\b(guarantee[ds]?|risk[- ]free|sure[- ]?shot|can(?:no|')t lose|certain(?:ly)? (?:rise|fall|profit)|"
    r"will (?:definitely|certainly|surely)|zero[- ](?:loss|risk)|100% (?:sure|certain|profit|accurate))\b",
    re.IGNORECASE,
)
#: Small whole numbers count things ("three signals", "2 of 5") and are not measurements.
_TRIVIAL = 12


def evidence_numbers(evidence: Any) -> list[float]:
    """Every number in nested evidence, including the ones inside its texts."""
    found: list[float] = []

    def visit(node: Any) -> None:
        if isinstance(node, bool) or node is None:
            return
        if isinstance(node, int | float):
            if math.isfinite(node):
                found.append(float(node))
        elif isinstance(node, str):
            found.extend(value for value, _ in _numbers(node))
        elif isinstance(node, Mapping):
            for key, value in node.items():
                visit(key)
                visit(value)
        elif isinstance(node, Iterable):
            for value in node:
                visit(value)

    visit(evidence)
    return found


def _numbers(text: str) -> list[tuple[float, int]]:
    """Numbers in a text with how many decimals each one shows. Dates and times are left out."""
    plain = re.sub(r"\d{4}-\d{2}-\d{2}(?:T[\d:.+Z-]+)?|\b\d{1,2}:\d{2}\b", " ", text)
    out = []
    for match in _NUMBER.finditer(plain):
        raw = match.group().replace(",", "").replace("−", "-")
        out.append((float(raw), len(raw.split(".")[1]) if "." in raw else 0))
    return out


def unsupported_numbers(text: str, evidence: Any) -> list[float]:
    """Numbers in the text that the evidence does not contain, allowing for rounding and percentages."""
    known = evidence_numbers(evidence)
    missing = []
    for value, decimals in _numbers(text):
        if value == int(value) and abs(value) <= _TRIVIAL and decimals == 0:
            continue
        slack = 0.5 * 10.0**-decimals + 1e-9
        if not any(
            abs(abs(value) - abs(k) * scale) <= max(slack, 1e-6 * abs(k) * scale)
            for k in known
            for scale in (1.0, 100.0)
        ):
            missing.append(value)
    return missing


def problems_in(text: str, evidence: Any) -> list[str]:
    """Why a text must not be shown. An empty list means that it passed."""
    found = []
    missing = unsupported_numbers(text, evidence)
    if missing:
        shown = ", ".join(plain(v) for v in missing[:4])
        found.append(f"It contains numbers that are not in the evidence ({shown}).")
    promise = _PROMISES.search(text)
    if promise:
        found.append(f"It promises an outcome (“{promise.group()}”).")
    return found
