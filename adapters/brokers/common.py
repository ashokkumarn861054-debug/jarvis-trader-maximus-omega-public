"""Small things that more than one broker needs."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

_NANOSECONDS = re.compile(r"(\.\d{6})\d+")
_SHARE = re.compile(r"^[A-Z0-9&\-]{1,20}$")
_SUFFIX = {"NSE": ".NS", "BSE": ".BO"}


def india_symbol(exchange: str, name: str) -> tuple[str, bool]:
    """This application's symbol for an Indian share, and whether it is one it can price and check.

    Futures, options, and anything unusual keep the broker's name and are marked as not recognized.
    """
    share = name.strip().upper().removesuffix("-EQ")
    if exchange in _SUFFIX and _SHARE.match(share):
        return share + _SUFFIX[exchange], True
    return (name.strip() or "unknown")[:32], False


def exact_time(raw: Any) -> datetime | None:
    """An ISO time with a zone. Some brokers send nanoseconds, and Python keeps microseconds."""
    try:
        found = datetime.fromisoformat(_NANOSECONDS.sub(r"\1", str(raw or "")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found.astimezone(UTC) if found.tzinfo else None
