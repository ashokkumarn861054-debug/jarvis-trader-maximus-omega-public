"""News and scheduled events that a person enters, scored by a word list and weighed for one instrument.

No news source is connected, so nothing here is marked as confirmed. Every item says who entered it and where
they say it came from, and old items stop counting.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from core.exceptions import NotFoundError
from infrastructure.database.models import NewsEventRecord
from infrastructure.database.session import DatabaseManager
from services.markets.instruments import Instrument

NEWS_LIFE = timedelta(days=7)
EVENT_AHEAD = timedelta(days=14)
EVENT_PAST = timedelta(days=1)
SOON = timedelta(hours=24)
ENTERED = "entered_by_you"
NOTE = "Entered by a person and not checked against any source. The score comes from a word list."
_WEIGHT = {"high": 3.0, "medium": 2.0, "low": 1.0}
_SYMBOL = re.compile(r"^[A-Z0-9.&^_-]{2,20}$")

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


def sentiment(text: str) -> float:
    """From -1 to 1 by counting words. A word after "not" or "fails to" counts the other way."""
    words = re.findall(r"[a-z']+", text.lower())
    total = found = 0
    for position, word in enumerate(words):
        value = 1 if word in _POSITIVE else -1 if word in _NEGATIVE else 0
        if not value:
            continue
        if any(w in _NEGATORS or w.endswith("n't") for w in words[max(0, position - 3) : position]):
            value = -value
        total += value
        found += 1
    return round(total / found, 3) if found else 0.0


def orientation(affects: Sequence[str], item: Instrument) -> int | None:
    """How news tagged with ``affects`` bears on an instrument.

    1: good news lifts it. -1: good news weighs on it (it names the currency the price is quoted in, in a pair).
    0: relevant, with no clear direction. ``None``: not about it.
    """
    tags = set(affects)
    if not tags:
        return None
    names = {item.symbol, item.symbol.split(".")[0]}
    if item.base_currency:
        names.add(item.base_currency)
    about = bool(tags & names)
    quoted = item.quote_currency in tags
    if item.base_currency:  # a pair: news on the quote currency pushes the price the other way
        if about and quoted:
            return 0
        if quoted:
            return -1
    if about:
        return 1
    return 0 if quoted else None


class NewsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["news", "event"] = "news"
    title: str = Field(min_length=3, max_length=500)
    source: str = Field(min_length=1, max_length=120)
    url: str | None = Field(default=None, max_length=1000, pattern=r"^https?://\S+$")
    published_at: datetime | None = None
    affects: list[str] = Field(default_factory=list, max_length=10)
    impact: Literal["high", "medium", "low"] = "medium"

    @field_validator("affects")
    @classmethod
    def _symbols(cls, values: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(v.strip().upper() for v in values if v.strip()))
        for value in cleaned:
            if not _SYMBOL.match(value):
                raise ValueError(f"{value!r} is not a symbol or currency code")
        return cleaned

    @field_validator("published_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value if value.tzinfo else value.replace(tzinfo=UTC)

    @model_validator(mode="after")
    def _events_have_a_time(self) -> NewsInput:
        if self.kind == "event" and self.published_at is None:
            raise ValueError("An event needs the time it happens (published_at).")
        return self


class NewsService:
    def __init__(self, db: DatabaseManager, clock: Callable[[], datetime]) -> None:
        self._db, self._clock = db, clock

    def add(self, user_id: str, items: Sequence[NewsInput]) -> dict[str, Any]:
        now = self._clock()
        added: list[str] = []
        duplicates = 0
        with self._db.session() as db:
            seen = set(
                db.execute(select(NewsEventRecord.dedupe_hash).where(NewsEventRecord.user_id == user_id)).scalars()
            )
            for item in items:
                at = item.published_at or now
                day = at.date().isoformat() if item.kind == "event" else ""
                key = "|".join([item.kind, item.source.lower(), " ".join(item.title.lower().split()), day])
                digest = hashlib.sha256(key.encode()).hexdigest()
                if digest in seen:
                    duplicates += 1
                    continue
                seen.add(digest)
                record = NewsEventRecord(
                    id=f"news_{uuid.uuid4().hex[:20]}", user_id=user_id, kind=item.kind, title=item.title,
                    source=item.source, url=item.url, classification=ENTERED, impact=item.impact,
                    affected_json=item.affects, sentiment=sentiment(item.title) if item.kind == "news" else 0.0,
                    dedupe_hash=digest, event_time=at, created_at=now,
                )  # fmt: skip
                db.add(record)
                added.append(record.id)
        return {"added": len(added), "duplicates": duplicates, "ids": added}

    def current(self, user_id: str, limit: int = 200) -> list[dict[str, Any]]:
        """News of the last week and events from yesterday to two weeks ahead, newest first."""
        now = self._clock()
        query = (
            select(NewsEventRecord)
            .where(
                NewsEventRecord.user_id == user_id,
                NewsEventRecord.event_time >= now - NEWS_LIFE,
                NewsEventRecord.event_time <= now + EVENT_AHEAD,
            )
            .order_by(NewsEventRecord.event_time.desc())
            .limit(limit)
        )
        with self._db.read_session() as db:
            rows: list[dict[str, Any]] = [
                {
                    "id": r.id, "kind": r.kind, "title": r.title, "source": r.source, "url": r.url,
                    "classification": r.classification, "impact": r.impact, "affects": list(r.affected_json),
                    "sentiment": r.sentiment, "time": r.event_time,
                }
                for r in db.execute(query).scalars()
            ]  # fmt: skip
        return [r for r in rows if r["kind"] == "news" or r["time"] >= now - EVENT_PAST]

    def for_instrument(self, user_id: str, item: Instrument) -> dict[str, Any]:
        now = self._clock()
        news: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        weighted = weights = 0.0
        soon = False
        for row in self.current(user_id):
            way = orientation(row["affects"], item)
            if way is None:
                continue
            entry = {**row, "time": row["time"].isoformat(), "direction": way * row["sentiment"]}
            near = -SOON <= row["time"] - now <= SOON
            soon = soon or (row["impact"] == "high" and near)
            if row["kind"] == "event":
                events.append(entry)
                continue
            if row["time"] > now:
                continue
            news.append(entry)
            if way:
                # Newer and weightier items count for more.
                age = (now - row["time"]) / NEWS_LIFE
                weight = _WEIGHT[row["impact"]] * max(0.1, 1.0 - age)
                weighted += weight * entry["direction"]
                weights += weight
        score = round(weighted / weights, 3) if weights else None
        label = "none" if score is None else "positive" if score > 0.2 else "negative" if score < -0.2 else "mixed"
        warnings = []
        if soon:
            warnings.append(f"A high-impact item for {item.symbol} is within a day. Prices can jump past a stop.")
        if not news and not events:
            warnings.append("No news or events are entered for this instrument. No news source is connected.")
        return {
            "instrument": item.symbol, "as_of": now.isoformat(), "news": news, "events": events, "score": score,
            "label": label, "high_impact_soon": soon, "warnings": warnings, "note": NOTE,
        }  # fmt: skip

    def remove(self, user_id: str, item_id: str) -> None:
        with self._db.session() as db:
            row = db.get(NewsEventRecord, item_id)
            if row is None or row.user_id != user_id:
                raise NotFoundError("There is no news item with that id.")
            db.delete(row)
