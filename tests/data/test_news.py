"""News and events a person enters: how they are scored, turned to an instrument, deduplicated, and expired."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.exceptions import NotFoundError
from services.markets.instruments import get_instrument
from services.news.service import NewsInput, NewsService, orientation, sentiment
from tests.support.server import running_server

NOW = datetime(2026, 6, 10, 4, 0, tzinfo=UTC)


@pytest.fixture
def news(tmp_path: Path) -> Iterator[NewsService]:
    with running_server(tmp_path, now=NOW) as server:
        yield NewsService(server.container.db, server.clock)


def test_tone_reads_words_and_negation() -> None:
    assert sentiment("Shares surge on record profit") == 1.0
    assert sentiment("Company misses estimates and warns of losses") == -1.0
    assert sentiment("Growth is not strong") == 0.0  # "growth" counts for, "not strong" against
    assert sentiment("The board did not approve a dividend") == -1.0
    assert sentiment("Meeting on Tuesday") == 0.0


def test_news_is_turned_to_the_instrument_it_concerns() -> None:
    pair = get_instrument("EURUSD")
    assert orientation(["EUR"], pair) == 1
    assert orientation(["USD"], pair) == -1
    assert orientation(["EUR", "USD"], pair) == 0
    assert orientation(["GBP"], pair) is None
    share = get_instrument("RELIANCE.NS")
    assert orientation(["RELIANCE"], share) == 1
    assert orientation(["INR"], share) == 0
    assert orientation([], share) is None


def test_good_news_on_the_quote_currency_weighs_on_a_pair(news: NewsService) -> None:
    news.add("u1", [NewsInput(title="US growth beats forecasts", source="a paper", affects=["usd"], impact="high")])
    summary = news.for_instrument("u1", get_instrument("EURUSD"))
    assert summary["score"] == -1.0 and summary["label"] == "negative"
    assert summary["high_impact_soon"] is True
    assert summary["news"][0]["classification"] == "entered_by_you"


def test_old_news_stops_counting_and_repeats_are_dropped(news: NewsService) -> None:
    item = NewsInput(title="Record profit", source="a paper", affects=["RELIANCE"])
    assert news.add("u1", [item, item]) == {"added": 1, "duplicates": 1, "ids": news_ids(news, "u1")}
    assert news.add("u1", [item])["duplicates"] == 1
    news.add("u1", [NewsInput(title="Probe into accounts", source="b", affects=["RELIANCE"],
                              published_at=NOW - timedelta(days=8))])  # fmt: skip
    summary = news.for_instrument("u1", get_instrument("RELIANCE.NS"))
    assert [n["title"] for n in summary["news"]] == ["Record profit"]
    assert summary["score"] == 1.0


def news_ids(news: NewsService, user: str) -> list[str]:
    return [r["id"] for r in news.current(user)]


def test_events_show_ahead_of_time_and_need_a_time(news: NewsService) -> None:
    with pytest.raises(ValidationError):
        NewsInput(kind="event", title="Results", source="exchange")
    news.add("u1", [
        NewsInput(kind="event", title="Results", source="exchange", affects=["RELIANCE"], impact="high",
                  published_at="2026-06-20T10:00:00+05:30"),
        NewsInput(kind="event", title="Far results", source="exchange", affects=["RELIANCE"],
                  published_at=NOW + timedelta(days=30)),
    ])  # fmt: skip
    summary = news.for_instrument("u1", get_instrument("RELIANCE.NS"))
    assert [e["title"] for e in summary["events"]] == ["Results"]
    assert summary["high_impact_soon"] is False


def test_one_persons_news_is_private(news: NewsService) -> None:
    news.add("u1", [NewsInput(title="Record profit", source="x", affects=["RELIANCE"])])
    assert news.current("u2") == []
    with pytest.raises(NotFoundError):
        news.remove("u2", news_ids(news, "u1")[0])
    news.remove("u1", news_ids(news, "u1")[0])
    assert news.current("u1") == []


@pytest.mark.parametrize(
    "bad",
    [{"url": "javascript:alert(1)"}, {"affects": ["<script>"]}, {"title": "ab"}, {"impact": "huge"}, {"extra": 1}],
)
def test_bad_items_are_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        NewsInput(**{"title": "A title", "source": "x", **bad})  # type: ignore[arg-type]
