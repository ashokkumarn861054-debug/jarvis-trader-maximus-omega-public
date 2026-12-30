"""Takes personal details and keys out of a text before it goes to a model on somebody else's computer.

Two strengths. Everything that is sent loses what has a clear shape: addresses, keys, tokens, tax numbers, and this
application's own record numbers. What a person typed loses phone and account numbers too. Those are only long rows of
digits, so removing them from calculated evidence would remove trading volumes as well.
"""

from __future__ import annotations

import re

_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email address", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("token", re.compile(r"eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*")),
    ("token", re.compile(r"(?i)\bbearer\s+[\w.~+/=-]{12,}")),
    ("key", re.compile(r"\b(?:sk-|pplx-|AIza|jrv_|gh[pousr]_|github_pat_)[\w-]{12,}")),
    ("key", re.compile(r"\b(?:PK|AK)(?=[A-Z0-9]*\d)[A-Z0-9]{16,20}\b")),
    ("tax number", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("record number", re.compile(r"\b(?:usr|user|brk|ord|run|ask|cnl|acc)_[0-9a-f]{8,}\b")),
)
_TYPED: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("secret", re.compile(r"(?i)\b(?:password|passcode|pin|otp|secret|api key)\b\s*(?:is|=|:)\s*\S+")),
    ("identity number", re.compile(r"(?<![\d.,])\d{4}[ -]\d{4}[ -]\d{4}(?:[ -]\d{4})?(?![\d.,])")),
    ("phone number", re.compile(r"(?<![\w.,])\+\d[\d ()-]{7,16}\d(?![\d.,])")),
    ("account or phone number", re.compile(r"(?<![\w.,])\d{10,18}(?![\w,]|\.\d)")),
)


def redact(text: str, *, typed: bool = False) -> tuple[str, int]:
    """The text without the details, and how many were taken out. ``typed`` is for words that a person wrote."""
    removed = 0
    for label, pattern in (*_SHAPES, *(_TYPED if typed else ())):
        text, count = pattern.subn(f"[{label} removed]", text)
        removed += count
    return text, removed
