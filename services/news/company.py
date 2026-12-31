"""News and dates of one company or coin through the person's own connections.

Two connections offer this, and both are for the person's own use: their Upstox account for Indian shares, and their
Alpha Vantage key for US shares, coins, and currencies. The Indian shares on a watchlist are read by themselves,
everything else when somebody looks at it. What they report is what the media say, so it is marked as reported and
never as confirmed.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from core.contracts.broker import Capability, Environment
from core.contracts.news import CompanyDate, MediaReport
from core.exceptions import ApexError
from core.observability import get_logger
from infrastructure.database.models import BrokerAccountRecord, UserRecord
from infrastructure.database.session import DatabaseManager
from services.brokers.accounts import CONNECTED, BrokerAccounts
from services.market_data.providers.keyed import AlphaVantageProvider
from services.market_data.service import MarketDataService
from services.markets.instruments import Instrument
from services.news.desk import NEWEST_FOR, Story, store
from services.news.reading import plain, publisher_link
from services.news.sources import Confidence, Nature
from services.news.tone import tone

log = get_logger(__name__)

UPSTOX, ALPHA_VANTAGE = "upstox", "alpha_vantage"
#: A free Alpha Vantage key has 25 requests a day, which prices need too.
_AGAIN = {UPSTOX: timedelta(minutes=15), ALPHA_VANTAGE: timedelta(hours=6)}
_UPSTOX_HOSTS = frozenset({"upstox.com", "www.upstox.com"})
_IST = ZoneInfo("Asia/Kolkata")
_DATES_AHEAD = timedelta(days=60)
_NEWS_OF = {
    UPSTOX: "News of Indian companies comes through your own Upstox account.",
    ALPHA_VANTAGE: "News about US shares, coins, and currencies comes with your own Alpha Vantage key.",
}
#: These change what one share is, so its price moves by the ratio on that day.
_NEW_SCALE = ("split", "bonus", "rights", "consolidation", "demerger")


@dataclass(frozen=True)
class _Reading:
    stories: list[Story]
    problem: str | None = None


class CompanyNews:
    def __init__(
        self,
        db: DatabaseManager,
        clock: Callable[[], datetime],
        accounts: BrokerAccounts,
        market_data: MarketDataService,
    ) -> None:
        self._db, self._clock, self._accounts, self._market_data = db, clock, accounts, market_data
        self._read: dict[tuple[str, str, str], datetime] = {}
        self._problems: dict[tuple[str, str, str], str] = {}
        self._lock = threading.Lock()

    # What is connected ------------------------------------------------------------------------------------

    def _upstox(self, user_id: str) -> BrokerAccountRecord | None:
        """The person's own real Upstox account with a working sign-in. The practice system has no news."""
        with self._db.read_session() as db:
            return next(
                (
                    row for row in self._accounts.rows(db, user_id)
                    if row.broker == UPSTOX and row.environment == Environment.LIVE and row.status == CONNECTED
                    and (row.token_expires_at is None or row.token_expires_at > self._clock())
                ),
                None,
            )  # fmt: skip

    def _alpha_vantage(self) -> AlphaVantageProvider | None:
        """The installation's key. Its terms are personal, so it stays unused once there is a second account."""
        found = self._market_data.source(ALPHA_VANTAGE)
        if not isinstance(found, AlphaVantageProvider):
            return None
        with self._db.read_session() as db:
            people = db.execute(select(func.count(UserRecord.id))).scalar_one()
        return found if people <= 1 else None

    def connections(self, user_id: str) -> list[dict[str, Any]]:
        """What the News page says about each connection."""
        upstox, key = self._upstox(user_id) is not None, self._alpha_vantage() is not None
        return [
            {
                "key": UPSTOX, "title": "Your Upstox account", "connected": upstox,
                "covers": "News, dividends, bonus issues, splits, and rights issues of Indian companies",
                "detail": "The shares on your watchlist are read about every 15 minutes, any other when you look at it."
                if upstox
                else "Connect a real Upstox account on the Brokers page and sign in each day.",
            },
            {
                "key": ALPHA_VANTAGE, "title": "Your Alpha Vantage key", "connected": key,
                "covers": "News about US shares, coins, and currencies",
                "detail": "Read when you look at one of them, at most every six hours." if key
                else "Set APEX_ALPHA_VANTAGE_API_KEY. The key is free for personal use on one account.",
            },
        ]  # fmt: skip

    def missing(self, user_id: str, item: Instrument) -> str | None:
        """What to connect for reports about this one instrument, when nothing that has them is connected."""
        source = UPSTOX if self._is_indian(item) else ALPHA_VANTAGE if AlphaVantageProvider.news_name(item) else None
        row = next((c for c in self.connections(user_id) if c["key"] == source and not c["connected"]), None)
        return None if row is None else f"{_NEWS_OF[row['key']]} {row['detail']}"

    # Reading ---------------------------------------------------------------------------------------------

    def follow_watchlists(self, watchlist: Callable[[str], list[str]]) -> str:
        """Read what is new about the watched Indian shares, for everyone whose Upstox account is signed in."""
        account = BrokerAccountRecord
        with self._db.read_session() as db:
            people = db.execute(select(account.user_id).where(account.broker == UPSTOX).distinct()).scalars().all()
        looked = 0
        for user_id in people:
            if self._upstox(user_id) is None:
                continue
            for symbol in watchlist(user_id):
                try:
                    item = self._market_data.resolve(symbol)
                except ApexError:  # it left the exchange's list
                    continue
                if self._is_indian(item):
                    self.update(user_id, item)
                    looked += 1
        return f"{looked} watched shares looked at" if looked else "nothing to read"

    @staticmethod
    def _is_indian(item: Instrument) -> bool:
        return item.exchange in ("XNSE", "XBOM") and bool(item.isin)

    def update(self, user_id: str, item: Instrument) -> list[str]:
        """Read what is due about an instrument and store it. Returns what could not be read, for the person."""
        problems = []
        for source, read in ((UPSTOX, self._from_upstox), (ALPHA_VANTAGE, self._from_alpha_vantage)):
            key, now = (user_id, source, item.symbol), self._clock()
            with self._lock:
                last = self._read.get(key)
                due = last is None or now - last >= _AGAIN[source]
                if due:
                    self._read[key] = now
            if due:
                found = read(user_id, item)
                if found is None:  # not connected, so the next question tries again
                    with self._lock:
                        self._read.pop(key, None)
                        self._problems.pop(key, None)
                    continue
                if found.stories:
                    with self._db.session() as db:
                        store(db, found.stories, now, user_id=user_id)
                with self._lock:
                    self._problems.pop(key, None)
                    if found.problem:
                        self._problems[key] = found.problem
            if problem := self._problems.get(key):
                problems.append(problem)
        return problems

    def _from_upstox(self, user_id: str, item: Instrument) -> _Reading | None:
        if not self._is_indian(item):
            return None
        row = self._upstox(user_id)
        if row is None:
            return None
        stories: list[Story] = []
        try:
            with self._accounts.using(row) as adapter:
                if adapter.can(Capability.NEWS):
                    stories += self._reports(UPSTOX, adapter.news(item), item, _UPSTOX_HOSTS)
                if adapter.can(Capability.COMPANY_DATES):
                    stories += self._dates(adapter.company_dates(item), item)
        except ApexError as exc:
            log.warning("company_news_failed", extra={"source": UPSTOX, "symbol": item.symbol, "code": exc.code})
            return _Reading(stories, f"Upstox's news could not be read: {exc.message}")
        return _Reading(stories)

    def _from_alpha_vantage(self, _user_id: str, item: Instrument) -> _Reading | None:
        if AlphaVantageProvider.news_name(item) is None:
            return None
        provider = self._alpha_vantage()
        if provider is None:
            return None
        try:
            return _Reading(self._reports(ALPHA_VANTAGE, provider.news(item), item, None))
        except ApexError as exc:
            log.warning("company_news_failed", extra={"source": ALPHA_VANTAGE, "symbol": item.symbol, "code": exc.code})
            return _Reading([], f"Alpha Vantage's news could not be read: {exc.message}")

    def _reports(
        self, source: str, reports: list[MediaReport], item: Instrument, hosts: frozenset[str] | None
    ) -> list[Story]:
        now = self._clock()
        tag = item.base_currency or item.symbol
        stories = []
        for report in reports:
            title, cut = plain(report.title, 500)
            link = publisher_link(report.url, hosts)
            if (
                len(title) < 3
                or link is None
                or not now - NEWEST_FOR <= report.published_at <= now + timedelta(hours=1)
            ):
                continue
            stories.append(
                Story(
                    source, plain(report.publisher, 120)[0] or "Unnamed", title, link, Nature.MEDIA,
                    Confidence.REPORTED, "medium", [tag], min(report.published_at, now),
                    doubt="Wording that tries to instruct an AI model was cut out of this headline." if cut else None,
                    tone=report.tone if report.tone is not None else tone(title), mark=f"{tag}|{link}",
                )
            )  # fmt: skip
        return stories

    def _dates(self, dates: list[CompanyDate], item: Instrument) -> list[Story]:
        today = self._clock().astimezone(_IST).date()
        stories = []
        for entry in dates:
            if not today - timedelta(days=1) <= entry.day <= today + _DATES_AHEAD:
                continue
            name = plain(entry.name, 40)[0] or "Company date"
            size = f" {entry.ratio}" if entry.ratio else ""
            if entry.amount is not None and not entry.ratio:
                size = f" of {entry.amount.normalize():f} rupees a share"
            stories.append(
                Story(
                    UPSTOX, "Upstox", f"{name}{size}: first day without the right to it", None, Nature.COMPANY,
                    Confidence.REPORTED, "high" if any(w in name.lower() for w in _NEW_SCALE) else "medium",
                    [item.symbol], datetime.combine(entry.day, time(9, 15), tzinfo=_IST).astimezone(UTC),
                    time_known=False, summary=plain(entry.details, 300)[0] or None, kind="event",
                    mark=f"{item.symbol}|{name}|{entry.day.isoformat()}|{size}",
                )
            )  # fmt: skip
        return stories
