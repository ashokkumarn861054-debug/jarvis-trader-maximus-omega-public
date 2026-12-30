"""Reads the official sources on a schedule, keeps their headlines, and marks what is repeated, changed, or doubtful.

Every story keeps its address, publisher, time of publication, time of reading, and how far it can be trusted. The
same story from two publishers counts once. When two publishers report one thing with different numbers or directions,
both are marked, and the official one stands.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from core.configuration.settings import APP_VERSION
from core.exceptions import ConflictError, NotFoundError
from core.observability import TRACE, get_logger
from infrastructure.database.models import NewsSourceRecord, NewsStoryRecord, UserRecord
from infrastructure.database.session import DatabaseManager
from services.news.compare import Gist, compare, gist, plain_key
from services.news.reading import MOST_BYTES, FeedError, plain, publisher_link, read_items, read_time
from services.news.sources import BY_KEY, SOURCES, Confidence, Nature, Source
from services.news.tone import tone

log = get_logger(__name__)

#: Items older than this are not taken in, and stored ones are removed after ``KEEP``.
NEWEST_FOR = timedelta(days=30)
KEEP = timedelta(days=60)
#: A second report of the same thing within this time is the same story. A later one repeats old news.
TOGETHER = timedelta(days=3)
_LONGEST_WAIT = timedelta(hours=6)
#: A publisher's clock may be a little ahead of ours.
_CLOCKS_DIFFER = timedelta(minutes=15)
_ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8"


@dataclass(frozen=True)
class Story:
    """One item as it was read, before it is stored."""

    source: str
    publisher: str
    title: str
    url: str | None
    nature: Nature
    confidence: Confidence
    impact: str
    affects: Sequence[str]
    published_at: datetime
    time_known: bool = True
    summary: str | None = None
    doubt: str | None = None
    tone: float | None = None
    kind: str = "news"
    #: What makes the item unique at its source. The address, where nothing else is given.
    mark: str = ""

    def digest(self, user_id: str | None) -> str:
        return hashlib.sha256("|".join([self.source, user_id or "", self.mark or self.url or ""]).encode()).hexdigest()


@dataclass
class _Known:
    """A story that a new one is compared with."""

    id: str
    publisher: str
    title_key: str
    published_at: datetime
    official: bool
    record: NewsStoryRecord
    gist: Gist = field(init=False)

    def __post_init__(self) -> None:
        self.gist = gist(self.record.title)


def stories_from(source: Source, raw: bytes, now: datetime) -> tuple[list[Story], int]:
    """The usable items of a feed, and how many were refused because their address or date was not usable."""
    stories: list[Story] = []
    refused = 0
    for item in read_items(raw):
        title, cut = plain(item.get("title", ""), 500)
        if not source.wanted(title):
            continue
        link = publisher_link(item.get("link", ""), source.hosts)
        moment = read_time(item.get("time") or item.get("changed", ""), source.zone)
        if len(title) < 3 or link is None or moment is None:
            refused += 1
            continue
        at, time_known = moment
        doubts = ["Wording that tries to instruct an AI model was cut out of this headline."] if cut else []
        if at > now + _CLOCKS_DIFFER:
            doubts.append("The publisher gave a time in the future. The time of reading is shown instead.")
            at, time_known = now, False
        if at < now - NEWEST_FOR:
            continue
        kind = source.kind(title, link, plain(item.get("category", ""), 200)[0])
        affects = source.affects(title)
        summary = plain(item.get("summary", ""), 600)[0] if source.keeps_summary else ""
        # An authority's text has no tone for a whole currency. It can have one for a company it names.
        feeling = tone(title) if any("." in tag for tag in affects) else None
        stories.append(
            Story(
                source.key, source.publisher, title, link, kind.nature, kind.confidence, kind.impact,
                affects, at, time_known, summary or None, " ".join(doubts) or None, feeling,
            )
        )  # fmt: skip
    return stories, refused


def store(db: Session, stories: Iterable[Story], now: datetime, user_id: str | None = None) -> int:
    """Write new stories, note changed headlines, and compare new ones with the others. Returns how many are new."""
    stories = list(stories)
    digests = {s.digest(user_id): s for s in stories}
    present = {
        r.digest: r
        for r in db.execute(select(NewsStoryRecord).where(NewsStoryRecord.digest.in_(list(digests)))).scalars()
    }
    recent = [
        _Known(r.id, r.publisher, plain_key(r.title), r.published_at, r.confidence == Confidence.OFFICIAL, r)
        for r in db.execute(
            select(NewsStoryRecord).where(
                NewsStoryRecord.kind == "news",
                NewsStoryRecord.published_at >= now - NEWEST_FOR,
                or_(NewsStoryRecord.user_id.is_(None), NewsStoryRecord.user_id == user_id),
            )
        ).scalars()
    ]
    added = 0
    for digest, story in sorted(digests.items(), key=lambda pair: pair[1].published_at):
        old = present.get(digest)
        if old is not None:
            _note_change(old, story, now)
            continue
        record = NewsStoryRecord(
            id=f"story_{uuid.uuid4().hex[:20]}", source=story.source, user_id=user_id, kind=story.kind,
            publisher=story.publisher[:120], title=story.title, summary=story.summary, url=story.url,
            nature=story.nature.value, confidence=story.confidence.value, impact=story.impact,
            affects_json=list(story.affects), tone=story.tone, published_at=story.published_at,
            time_known=story.time_known, retrieved_at=now, doubt=story.doubt, digest=digest,
        )  # fmt: skip
        if story.kind == "news":
            known = _Known(
                record.id, record.publisher, plain_key(record.title), record.published_at,
                story.confidence is Confidence.OFFICIAL, record,
            )  # fmt: skip
            _relate(known, recent)
            recent.append(known)
        db.add(record)
        added += 1
    return added


def _note_change(old: NewsStoryRecord, story: Story, now: datetime) -> None:
    if plain_key(old.title) == plain_key(story.title):
        return
    old.earlier_title, old.title, old.revised_at, old.tone = old.title, story.title, now, story.tone
    if story.kind == "event":
        old.published_at, old.time_known = story.published_at, story.time_known


def _relate(new: _Known, others: list[_Known]) -> None:
    """Find the first report of the same thing, and a report that says something else about it."""
    for other in others:
        apart = abs(new.published_at - other.published_at)
        if other.record.same_as is not None:
            continue
        if other.publisher == new.publisher:
            # One publisher's headlines are often alike and still about different things, such as daily auctions or
            # two opening remarks. Only the same words on the same day are one story with two addresses.
            alike = other.title_key == new.title_key and apart <= timedelta(days=1)
            if alike and new.record.nature != Nature.SPEECH:
                new.record.same_as = other.id
                return
            continue
        found = compare(new.gist, other.gist) if other.title_key != new.title_key else "same"
        if found is None:
            continue
        if apart > TOGETHER:
            if found == "same" and not new.official and new.published_at > other.published_at:
                day = f"{other.published_at.day} {other.published_at:%B}"
                new.record.doubt = f"Repeats a report of {day} from {other.publisher}. It is old news."
            continue
        if found == "conflict":
            _mark_conflict(new, other)
            return
        new.record.same_as = other.id
        return


def _mark_conflict(new: _Known, other: _Known) -> None:
    for one, two in ((new, other), (other, new)):
        if one.official and not two.official:
            continue  # what the authority itself published stands
        one.record.conflict_with = two.id
        stands = "The official release stands." if two.official else "Neither is official."
        one.record.doubt = f"{two.publisher} reports different numbers or the opposite direction. {stands}"


class NewsDesk:
    """The official sources: when each is read next, how it went, and whether it is switched on."""

    def __init__(
        self,
        db: DatabaseManager,
        clock: Callable[[], datetime],
        *,
        allowed: bool = True,
        client: httpx.Client | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._db, self._clock = db, clock
        #: The installation's setting. Without it nothing is ever requested.
        self.allowed = allowed
        self._client = client
        self._timeout = timeout_seconds

    # Which sources may be read ---------------------------------------------------------------------------

    @staticmethod
    def _people(db: Session) -> int:
        return db.execute(select(func.count(UserRecord.id))).scalar_one()

    def _shown(self, source: Source, state: NewsSourceRecord | None, people: int) -> tuple[bool, str]:
        """Whether a source is in use, and the reason when it is not."""
        if not self.allowed:
            return False, "News sources are switched off in the settings (APEX_NEWS_SOURCES)."
        if state is not None and not state.is_on:
            return False, "Switched off by an administrator."
        if source.personal_only and people > 1:
            return False, f"Its terms allow use by one person. This installation has {people} accounts."
        return True, ""

    def in_use(self, db: Session) -> list[str]:
        """Keys of the sources whose stories may be shown now."""
        people = self._people(db)
        states = {r.key: r for r in db.execute(select(NewsSourceRecord)).scalars()}
        return [s.key for s in SOURCES if self._shown(s, states.get(s.key), people)[0]]

    @staticmethod
    def _due(source: Source, state: NewsSourceRecord | None) -> datetime | None:
        """When it is read next. ``None`` means now."""
        if state is None or state.tried_at is None:
            return None
        wait = timedelta(minutes=source.every_minutes) * 2 ** min(state.failures, 6)
        return state.tried_at + min(wait, _LONGEST_WAIT)

    # Reading ---------------------------------------------------------------------------------------------

    def refresh_if_due(self) -> str:
        """Read every source whose turn it is."""
        if not self.allowed:
            return "switched off"
        now = self._clock()
        with self._db.read_session() as db:
            people = self._people(db)
            states = {r.key: r for r in db.execute(select(NewsSourceRecord)).scalars()}
            turn = [
                s for s in SOURCES
                if self._shown(s, states.get(s.key), people)[0]
                and ((due := self._due(s, states.get(s.key))) is None or due <= now)
            ]  # fmt: skip
        if not turn:
            return "nothing due"
        results = [self._read(source) for source in turn]
        failed = [r["key"] for r in results if r["error"]]
        told = f"{len(turn)} sources read, {sum(r['added'] for r in results)} new headlines"
        return told + (f", failed: {', '.join(failed)}" if failed else "")

    def refresh(self, key: str) -> dict[str, Any]:
        """Read one source now, whatever its turn."""
        source = self._source(key)
        with self._db.read_session() as db:
            shown, reason = self._shown(source, db.get(NewsSourceRecord, key), self._people(db))
        if not shown:
            raise ConflictError(reason)
        return self._read(source)

    @staticmethod
    def _source(key: str) -> Source:
        source = BY_KEY.get(key)
        if source is None:
            raise NotFoundError("There is no such news source.")
        return source

    def _read(self, source: Source) -> dict[str, Any]:
        now = self._clock()
        with self._db.read_session() as db:
            state = db.get(NewsSourceRecord, source.key)
            etag, modified = (state.etag, state.modified) if state is not None else (None, None)
        stories: list[Story] = []
        refused, error = 0, None
        try:
            raw, etag, modified = self._fetch(source, etag, modified)
            if raw is not None:
                stories, refused = stories_from(source, raw, now)
        except FeedError as exc:
            error = str(exc)
            log.warning("news_source_failed", extra={"source": source.key, "reason": error})
        with self._db.session() as db:
            added = store(db, stories, now)
            state = db.get(NewsSourceRecord, source.key)
            if state is None:
                state = NewsSourceRecord(key=source.key, is_on=True, failures=0)
                db.add(state)
            state.tried_at, state.error = now, error
            if error is None:
                state.read_at, state.failures, state.etag, state.modified = now, 0, etag, modified
            else:
                state.failures += 1
        TRACE.add("news", source.key, "failed" if error else "ok", is_problem=error is not None, detail=error)
        return {"key": source.key, "added": added, "refused": refused, "error": error}

    def _fetch(
        self, source: Source, etag: str | None, modified: str | None
    ) -> tuple[bytes | None, str | None, str | None]:
        """The feed, or nothing when it has not changed since the last reading."""
        headers = {"User-Agent": f"APEX-QUANTUM/{APP_VERSION} (feed reader)", "Accept": _ACCEPT}
        headers |= {"If-None-Match": etag} if etag else {}
        headers |= {"If-Modified-Since": modified} if modified else {}
        client = self._client or httpx.Client(timeout=self._timeout, follow_redirects=False)
        try:
            with client.stream("GET", source.url, headers=headers) as answer:
                if answer.status_code == 304:
                    return None, etag, modified
                if answer.status_code != 200:
                    raise FeedError(f"The publisher answered with status {answer.status_code}.")
                body = bytearray()
                for chunk in answer.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MOST_BYTES:
                        raise FeedError("The feed is larger than allowed.")
                tag, changed = answer.headers.get("etag", ""), answer.headers.get("last-modified", "")
        except httpx.HTTPError as exc:
            raise FeedError(f"The publisher could not be reached ({type(exc).__name__}).") from exc
        finally:
            if self._client is None:
                client.close()
        return bytes(body), tag[:200] or None, changed[:100] or None

    # State -----------------------------------------------------------------------------------------------

    def switch(self, key: str, is_on: bool, actor: str) -> dict[str, Any]:
        source = self._source(key)
        now = self._clock()
        with self._db.session() as db:
            state = db.get(NewsSourceRecord, key)
            if state is None:
                state = NewsSourceRecord(key=key, failures=0)
                db.add(state)
            state.is_on, state.changed_by, state.changed_at = is_on, actor, now
            event = "NEWS_SOURCE_ON" if is_on else "NEWS_SOURCE_OFF"
            self._db.append_audit_event(db, event, actor, {"source": source.key})
        return next(row for row in self.states() if row["key"] == key)

    def states(self) -> list[dict[str, Any]]:
        """Every source with its terms, whether it is in use, and how the last reading went."""
        now = self._clock()
        with self._db.read_session() as db:
            people = self._people(db)
            states = {r.key: r for r in db.execute(select(NewsSourceRecord)).scalars()}
            week = select(NewsStoryRecord.source, func.count(NewsStoryRecord.id)).where(
                NewsStoryRecord.published_at >= now - timedelta(days=7)
            )
            counts = {row[0]: row[1] for row in db.execute(week.group_by(NewsStoryRecord.source))}
            rows = []
            for source in SOURCES:
                state = states.get(source.key)
                shown, reason = self._shown(source, state, people)
                late = timedelta(minutes=source.every_minutes) * 4 + timedelta(hours=1)
                read_at = state.read_at if state is not None else None
                rows.append(
                    {
                        "key": source.key, "title": source.title, "publisher": source.publisher,
                        "country": source.country, "url": source.url, "terms": source.terms,
                        "terms_url": source.terms_url, "terms_read_on": source.read_on.isoformat(),
                        "personal_only": source.personal_only, "every_minutes": source.every_minutes,
                        "is_on": state.is_on if state is not None else True, "in_use": shown, "reason": reason,
                        "read_at": read_at.isoformat() if read_at else None,
                        "tried_at": state.tried_at.isoformat() if state is not None and state.tried_at else None,
                        "failures": state.failures if state is not None else 0,
                        "error": state.error if state is not None else None,
                        "is_late": shown and read_at is not None and now - read_at > late,
                        "headlines": counts.get(source.key, 0),
                    }
                )  # fmt: skip
        return rows


def remove_old(db: Session, now: datetime, keep: timedelta = KEEP) -> None:
    db.execute(delete(NewsStoryRecord).where(NewsStoryRecord.published_at < now - keep))
