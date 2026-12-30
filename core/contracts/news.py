"""News and company dates as a source delivers them, before they are checked and stored."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal


@dataclass(frozen=True)
class MediaReport:
    """A report of a news website about one instrument."""

    title: str
    url: str
    published_at: datetime
    publisher: str
    #: The source's own score of the tone for this instrument, from -1 to 1.
    tone: float | None = None


@dataclass(frozen=True)
class CompanyDate:
    """A dividend, bonus issue, split, or rights issue, with the first day a share trades without the right to it."""

    name: str
    day: date
    amount: Decimal | None = None
    ratio: str | None = None
    details: str = ""
