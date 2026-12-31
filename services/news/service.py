"""What a person sees as news: official releases, official dates, company news, and what they entered themselves.

Every item says who published it, when, when it was read, and how far it can be trusted. A story that two publishers
report counts once. Reports that repeat old news or contradict another do not count towards the tone.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import and_, or_, select

from core.exceptions import NotFoundError
from infrastructure.database.models import NewsEventRecord, NewsStoryRecord
from infrastructure.database.session import DatabaseManager
from services.markets.instruments import Instrument
from services.news.calendar import WORLD, official_events
from services.news.company import ALPHA_VANTAGE, UPSTOX, CompanyNews
from services.news.desk import NewsDesk
from services.news.sources import BY_KEY
from services.news.tone import sentiment

NEWS_LIFE = timedelta(days=7)
EVENT_AHEAD = timedelta(days=14)
EVENT_PAST = timedelta(days=1)
SOON = timedelta(hours=24)
_IST = ZoneInfo("Asia/Kolkata")
ENTERED = "entered_by_you"
NOTE = (
    "The tone counts words, or is Alpha Vantage's own score for its reports. It is a hint about the headlines, not a "
    "forecast. An official text about a whole currency gets no tone."
)
#: Coins that stand for a dollar. News about the dollar matters to a price in them.
_DOLLARS = frozenset({"USDT", "USDC", "FDUSD", "TUSD", "DAI"})
_WEIGHT = {"high": 3.0, "medium": 2.0, "low": 1.0}
_SYMBOL = re.compile(r"^[A-Z0-9.&^_-]{2,20}$")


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
    about, quoted = bool(tags & names), item.quote_currency in tags
    if about:
        return 0 if quoted and item.base_currency else 1
    if quoted:  # in a pair, news on the quote currency pushes the price the other way
        return -1 if item.base_currency else 0
    # It matters, but it is about neither side of the price.
    nearby = WORLD in tags or (item.quote_currency in _DOLLARS and "USD" in tags)
    return 0 if nearby else None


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
    def __init__(
        self,
        db: DatabaseManager,
        clock: Callable[[], datetime],
        desk: NewsDesk | None = None,
        company: CompanyNews | None = None,
    ) -> None:
        self._db, self._clock = db, clock
        #: Without a desk there are no official sources, only the calendar and what the person entered.
        self._desk, self._company = desk, company

    # Entered by the person --------------------------------------------------------------------------------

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

    def remove(self, user_id: str, item_id: str) -> None:
        with self._db.session() as db:
            row = db.get(NewsEventRecord, item_id)
            if row is None or row.user_id != user_id:
                raise NotFoundError("There is no news item with that id.")
            db.delete(row)

    # Everything together ----------------------------------------------------------------------------------

    def current(self, user_id: str, limit: int = 300, ahead: timedelta = EVENT_AHEAD) -> list[dict[str, Any]]:
        """News of the last week and events from yesterday to ``ahead``, newest first."""
        now = self._clock()
        rows = [*self._entered(user_id, now, ahead, limit), *self._stories(user_id, now, ahead, limit)]
        rows += [
            {**_PLAIN, **row, "nature": "date", "summary": row["note"] or None}
            for row in official_events(now - EVENT_PAST, now + ahead)
        ]  # fmt: skip
        return sorted(rows, key=lambda r: r["time"], reverse=True)[:limit]

    def _entered(self, user_id: str, now: datetime, ahead: timedelta, limit: int) -> list[dict[str, Any]]:
        query = (
            select(NewsEventRecord)
            .where(
                NewsEventRecord.user_id == user_id,
                NewsEventRecord.event_time <= now + ahead,
                or_(
                    and_(NewsEventRecord.kind == "news", NewsEventRecord.event_time >= now - NEWS_LIFE),
                    NewsEventRecord.event_time >= now - EVENT_PAST,
                ),
            )
            .order_by(NewsEventRecord.event_time.desc())
            .limit(limit)
        )
        with self._db.read_session() as db:
            return [
                {
                    **_PLAIN, "id": r.id, "kind": r.kind, "title": r.title, "source": r.source, "url": r.url,
                    "classification": r.classification, "nature": "entered", "impact": r.impact,
                    "affects": list(r.affected_json), "sentiment": r.sentiment, "has_tone": r.kind == "news",
                    "time": r.event_time, "retrieved_at": r.created_at.isoformat(),
                }
                for r in db.execute(query).scalars()
            ]  # fmt: skip

    def _stories(self, user_id: str, now: datetime, ahead: timedelta, limit: int) -> list[dict[str, Any]]:
        """What was read from the sources in use. A story that was reported twice appears once, with both names."""
        story = NewsStoryRecord
        with self._db.read_session() as db:
            shown = self._desk.in_use(db) if self._desk is not None else []
            query = (
                select(story)
                .where(
                    or_(
                        and_(story.user_id.is_(None), story.source.in_(shown)),
                        and_(story.user_id == user_id, story.source.in_((UPSTOX, ALPHA_VANTAGE))),
                    ),
                    story.published_at <= now + ahead,
                    or_(
                        and_(story.kind == "news", story.published_at >= now - NEWS_LIFE),
                        story.published_at >= now - EVENT_PAST,
                    ),
                )
                .order_by(story.published_at.desc())
                .limit(2 * limit)
            )
            records = list(db.execute(query).scalars())
        known = {r.id: r for r in records}
        rows: dict[str, dict[str, Any]] = {}
        for r in records:
            if r.same_as in known:
                continue
            official = BY_KEY.get(r.source)
            via = official.title if official else _VIA.get(r.source, r.source)
            zone = official.zone if official else _IST
            rows[r.id] = {
                **_PLAIN, "id": r.id, "kind": r.kind, "title": r.title, "summary": r.summary, "source": r.publisher,
                "via": via, "url": r.url, "classification": r.confidence, "nature": r.nature, "impact": r.impact,
                "affects": list(r.affects_json), "sentiment": r.tone or 0.0, "has_tone": r.tone is not None,
                "time": r.published_at, "time_known": r.time_known, "retrieved_at": r.retrieved_at.isoformat(),
                "earlier_title": r.earlier_title, "doubt": r.doubt,
                # Without a time of day, the publisher's own date says more than a moment.
                "day": None if r.time_known else r.published_at.astimezone(zone).date().isoformat(),
                "revised_at": r.revised_at.isoformat() if r.revised_at else None,
            }  # fmt: skip
        for r in records:
            if r.same_as in rows and r.publisher not in (rows[r.same_as]["source"], *rows[r.same_as]["also"]):
                rows[r.same_as]["also"] = [*rows[r.same_as]["also"], r.publisher]
        return list(rows.values())

    # For one instrument -----------------------------------------------------------------------------------

    def missing_connection(self, user_id: str, item: Instrument) -> str | None:
        """What the person could connect to get reports about this one instrument."""
        return self._company.missing(user_id, item) if self._company is not None else None

    def for_instrument(self, user_id: str, item: Instrument) -> dict[str, Any]:
        now = self._clock()
        problems = self._company.update(user_id, item) if self._company is not None else []
        news: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        weighted = weights = 0.0
        soon: list[str] = []
        disputed = routine = 0
        for row in self.current(user_id):
            way = orientation(row["affects"], item)
            if way is None:
                continue
            entry = {**row, "time": row["time"].isoformat(), "direction": way * row["sentiment"]}
            if row["impact"] == "high" and -SOON <= row["time"] - now <= SOON:
                soon.append(row["title"])
            if row["kind"] == "event":
                events.append(entry)
                continue
            if row["time"] > now:
                continue
            if way == 0 and row["impact"] == "low" and row["nature"] != "entered":
                routine += 1
                continue
            news.append(entry)
            disputed += row["doubt"] is not None
            if way and row["has_tone"] and row["doubt"] is None:
                # Newer and weightier items count for more.
                age = (now - row["time"]) / NEWS_LIFE
                weight = _WEIGHT[row["impact"]] * max(0.1, 1.0 - age)
                weighted += weight * entry["direction"]
                weights += weight
        score = round(weighted / weights, 3) if weights else None
        label = "none" if score is None else "positive" if score > 0.2 else "negative" if score < -0.2 else "mixed"
        warnings = []
        if soon:
            named = "; ".join(dict.fromkeys(soon[:3]))
            warnings.append(
                f"A high-impact item for {item.symbol} is within a day: {named}. Prices can jump past a stop."
            )
        if disputed:
            warnings.append(f"{disputed} report(s) are doubtful or contradict another and do not count in the tone.")
        warnings += problems + self._late(item)
        if not news and not events:
            warnings.append("There is no news and no event for this instrument in the sources that are in use.")
        return {
            "instrument": item.symbol, "as_of": now.isoformat(), "news": news, "events": events[::-1], "score": score,
            "label": label, "high_impact_soon": bool(soon), "warnings": warnings, "note": NOTE,
            #: Everyday notices of the authorities, such as auction results. They are on the News page.
            "routine_notices": routine,
        }  # fmt: skip

    def _late(self, item: Instrument) -> list[str]:
        """Sources about the instrument's currencies that could not be read for a while."""
        if self._desk is None:
            return []
        concerned = {item.quote_currency, item.base_currency}
        late = [s["title"] for s in self._desk.states() if s["is_late"] and BY_KEY[s["key"]].currency in concerned]
        return [f"Not read for a while, so newer items may be missing: {', '.join(late)}."] if late else []


_VIA = {UPSTOX: "your Upstox account", ALPHA_VANTAGE: "Alpha Vantage"}
#: What every row has, whatever it comes from.
_PLAIN: dict[str, Any] = {
    "summary": None, "via": None, "has_tone": False, "time_known": True, "time_is_usual": False, "also": [],
    "retrieved_at": None, "earlier_title": None, "revised_at": None, "doubt": None, "day": None,
}  # fmt: skip
