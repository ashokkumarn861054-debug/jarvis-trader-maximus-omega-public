"""The official sources of news, what each publisher allows, and what kind of item each headline is.

Every publisher here offers the feed on its own website for feed readers, without a key. The terms were read on the day
given with each source. Where they allow personal use only, or ask for permission before others are shown the material,
the feed is read only while this installation has a single account.

A headline is stored as it was published, with its address, publisher, and times. A summary is kept only where the
terms put the text in the public domain.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from zoneinfo import ZoneInfo

from services.markets.names import instruments_in

READ_ON = date(2026, 12, 30)


class Nature(StrEnum):
    RELEASE = "release"
    DATA = "data"
    RULE = "rule"
    SPEECH = "speech"
    MEDIA = "media"
    COMPANY = "company_action"


class Confidence(StrEnum):
    """How far a report can be trusted, by who says it. It is not a probability."""

    OFFICIAL = "official"
    VIEW = "official_view"
    REPORTED = "reported"
    ENTERED = "entered_by_you"


@dataclass(frozen=True)
class Kind:
    nature: Nature
    impact: str

    @property
    def confidence(self) -> Confidence:
        if self.nature is Nature.MEDIA:
            return Confidence.REPORTED
        return Confidence.VIEW if self.nature is Nature.SPEECH else Confidence.OFFICIAL


@dataclass(frozen=True)
class Rule:
    """The first rule that fits decides. ``where`` is the title, the link, or the publisher's own category."""

    where: str
    pattern: str
    nature: Nature
    impact: str


@dataclass(frozen=True)
class Source:
    key: str
    title: str
    publisher: str
    country: str
    url: str
    hosts: frozenset[str]
    currency: str
    zone: ZoneInfo
    terms: str
    terms_url: str
    otherwise: Kind
    rules: tuple[Rule, ...] = ()
    #: The terms allow use by one person, or ask for permission before others are shown the material.
    personal_only: bool = False
    #: The text is in the public domain, so its first sentences may be kept.
    keeps_summary: bool = False
    every_minutes: int = 30
    #: Headlines that are left out: they concern private persons and carry their tax numbers.
    leaves_out: str = ""
    read_on: date = field(default=READ_ON)

    def wanted(self, title: str) -> bool:
        return not (self.leaves_out and re.search(self.leaves_out, title, re.IGNORECASE))

    def kind(self, title: str, link: str, category: str) -> Kind:
        text = {"title": title, "link": link, "category": category}
        for rule in self.rules:
            if re.search(rule.pattern, text[rule.where], re.IGNORECASE):
                return Kind(rule.nature, rule.impact)
        return self.otherwise

    def affects(self, title: str) -> list[str]:
        """The currency of the publisher's country, and the listed Indian companies that an Indian headline names."""
        tags = [self.currency]
        if self.country == "India":
            text = _BODIES.sub(" ", title)
            tags += [symbol for symbol in instruments_in(text) if symbol.endswith(".NS")][:5]
        return tags


#: Names of authorities that contain the name of a listed company, such as the Reserve Bank of India.
_BODIES = re.compile(r"reserve bank of india|securities and exchange board of india|national stock exchange", re.I)
_LOW, _MEDIUM, _HIGH = "low", "medium", "high"
_NEW_YORK, _KOLKATA = ZoneInfo("America/New_York"), ZoneInfo("Asia/Kolkata")
_PUBLIC = "In the public domain. The publisher asks to be named as the source."

SOURCES: tuple[Source, ...] = (
    Source(
        "rbi", "RBI press releases", "Reserve Bank of India", "India", "https://rbi.org.in/pressreleases_rss.xml",
        frozenset({"www.rbi.org.in", "rbi.org.in", "rbidocs.rbi.org.in"}), "INR", _KOLKATA,
        "May be reproduced accurately and without changes, with the RBI named as the source.",
        "https://www.rbi.org.in/Scripts/Disclaimer.aspx", Kind(Nature.RELEASE, _LOW),
        (
            Rule("title", r"minutes of the monetary policy committee", Nature.RELEASE, _MEDIUM),
            Rule("title", r"resolution of the monetary policy|monetary policy statement|governor.{0,3} statement",
                 Nature.RELEASE, _HIGH),
            Rule("title", r"financial stability report|developmental and regulatory policies", Nature.RELEASE, _MEDIUM),
            Rule("title", r"monetary penalty|directions under section|supersed|cancel", Nature.RULE, _LOW),
            Rule("title", r"auction|money market operations|t-?bill|treasury bill|reserve money|statistical|survey|"
                 r"lending and deposit rates|money supply|sectoral|balance of payments|external debt|index",
                 Nature.DATA, _LOW),
        ),
    ),
    Source(
        "rbi_rules", "RBI notifications", "Reserve Bank of India", "India", "https://rbi.org.in/notifications_rss.xml",
        frozenset({"www.rbi.org.in", "rbi.org.in", "rbidocs.rbi.org.in"}), "INR", _KOLKATA,
        "May be reproduced accurately and without changes, with the RBI named as the source.",
        "https://www.rbi.org.in/Scripts/Disclaimer.aspx", Kind(Nature.RULE, _LOW), every_minutes=60,
    ),
    Source(
        "sebi", "SEBI: releases, circulars, and orders", "Securities and Exchange Board of India", "India",
        "https://www.sebi.gov.in/sebirss.xml", frozenset({"www.sebi.gov.in", "sebi.gov.in"}), "INR", _KOLKATA,
        "The feed is offered for feed readers. Showing the material to others needs SEBI's permission by e-mail.",
        "https://www.sebi.gov.in/website-policy.html", Kind(Nature.RULE, _LOW),
        (
            Rule("link", r"/press-releases/", Nature.RELEASE, _MEDIUM),
            Rule("link", r"/circulars/", Nature.RULE, _MEDIUM),
            Rule("link", r"/filings/|/reports", Nature.RELEASE, _LOW),
        ),
        personal_only=True, every_minutes=60,
        leaves_out=r"\bPAN\b|remittance advice|recovery (certificate|proceeding)|notice of (demand|attachment)",
    ),
    Source(
        "fed", "US Federal Reserve: releases", "Federal Reserve Board", "United States",
        "https://www.federalreserve.gov/feeds/press_all.xml", frozenset({"www.federalreserve.gov"}), "USD", _NEW_YORK,
        _PUBLIC, "https://www.federalreserve.gov/disclaimer.htm", Kind(Nature.RELEASE, _LOW),
        (
            Rule("title", r"issues FOMC statement|economic projections from", Nature.RELEASE, _HIGH),
            Rule("title", r"^minutes of the federal open market committee", Nature.RELEASE, _MEDIUM),
            Rule("category", r"enforcement|orders on banking|banking and consumer", Nature.RULE, _LOW),
        ),
        every_minutes=15,
    ),
    Source(
        "fed_speeches", "US Federal Reserve: speeches", "Federal Reserve Board", "United States",
        "https://www.federalreserve.gov/feeds/speeches_and_testimony.xml", frozenset({"www.federalreserve.gov"}),
        "USD", _NEW_YORK, _PUBLIC, "https://www.federalreserve.gov/disclaimer.htm", Kind(Nature.SPEECH, _LOW),
        (Rule("title", r"monetary policy|economic outlook|outlook for", Nature.SPEECH, _MEDIUM),), every_minutes=60,
    ),
    Source(
        "bea", "US economic figures", "US Bureau of Economic Analysis", "United States",
        "https://apps.bea.gov/rss/rss.xml", frozenset({"www.bea.gov", "apps.bea.gov"}), "USD", _NEW_YORK,
        _PUBLIC, "https://www.bea.gov/help/faq/147", Kind(Nature.DATA, _LOW),
        (
            Rule("title", r"\bby (state|county|industry)|county|puerto rico", Nature.DATA, _LOW),
            Rule("title", r"^(gdp\b|gross domestic product\b|personal income and outlays)", Nature.DATA, _HIGH),
            Rule("title", r"^u\.?s\.? international trade in goods", Nature.DATA, _MEDIUM),
        ),
        keeps_summary=True,
    ),
    Source(
        "ecb", "European Central Bank", "European Central Bank", "Euro area", "https://www.ecb.europa.eu/rss/press.html",
        frozenset({"www.ecb.europa.eu"}), "EUR", ZoneInfo("Europe/Berlin"),
        "Free use of the information, when it appears accurately and the ECB is named as the source.",
        "https://www.ecb.europa.eu/services/using-our-site/disclaimer/html/index.en.html", Kind(Nature.RELEASE, _LOW),
        (
            Rule("title", r"^monetary policy decisions|monetary policy statement", Nature.RELEASE, _HIGH),
            Rule("link", r"/press/(key|inter|blog|tvservices|conferences)/", Nature.SPEECH, _LOW),
            Rule("link", r"/press/accounts/", Nature.RELEASE, _MEDIUM),
            Rule("link", r"/stats/", Nature.DATA, _LOW),
        ),
        every_minutes=15,
    ),
    Source(
        "boe", "Bank of England", "Bank of England", "United Kingdom", "https://www.bankofengland.co.uk/rss/news",
        frozenset({"www.bankofengland.co.uk"}), "GBP", ZoneInfo("Europe/London"),
        "Personal use, or use inside one organization that is not commercial.",
        "https://www.bankofengland.co.uk/legal", Kind(Nature.RELEASE, _LOW),
        (
            Rule("title", r"^bank rate |monetary policy summary", Nature.RELEASE, _HIGH),
            Rule("title", r"monetary policy report|financial stability report", Nature.RELEASE, _MEDIUM),
            Rule("link", r"/speech/|/speeches/", Nature.SPEECH, _LOW),
            Rule("title", r"interview|speech by|remarks by", Nature.SPEECH, _LOW),
        ),
        personal_only=True, every_minutes=60,
    ),
)  # fmt: skip

BY_KEY = {source.key: source for source in SOURCES}

#: What the application was asked to cover and does not read by itself, with the reason.
NOT_READ: Sequence[tuple[str, str]] = (
    (
        "NSE and BSE announcements, results, and board meetings",
        "The exchanges do not allow automatic collection from their websites. Enter an important date by hand.",
    ),
    (
        "News agencies such as Reuters, Bloomberg, and PTI",
        "They need a paid license. Company news comes from your own Upstox account or Alpha Vantage key.",
    ),
    ("Social media", "No source was found that permits it for free, so no social sentiment is shown."),
)
