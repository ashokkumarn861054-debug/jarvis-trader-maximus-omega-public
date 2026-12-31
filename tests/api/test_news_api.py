"""The News page's routes: what is shown, who may switch a source, and what an agent makes of it."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from tests.data.test_news_sources import NOW, newsroom
from tests.support.server import running_server


def test_the_sources_are_listed_with_their_terms_and_state(tmp_path: Path) -> None:
    with newsroom(tmp_path) as (server, publishers):
        publishers.publish("rbi", "RBI releases the Financial Stability Report, December 2026")
        server.container.news_desk.refresh_if_due()
        person = server.person()
        found = person.get("/news/sources").json()
        rbi = next(s for s in found["official"] if s["key"] == "rbi")
        assert rbi["in_use"] and rbi["headlines"] == 1 and rbi["terms_url"].startswith("https://www.rbi.org.in/")
        assert [s["connected"] for s in found["own"]] == [False, False]
        assert found["not_read"] and found["undated"] and found["calendar"]
        (story,) = [r for r in person.get("/news").json() if r["nature"] == "release"]
        assert story["source"] == "Reserve Bank of India" and story["retrieved_at"]


def test_only_an_administrator_switches_or_reads_a_source(tmp_path: Path) -> None:
    with newsroom(tmp_path) as (server, publishers):
        owner, guest = server.person("owner"), server.person("guest", role="trader")
        assert guest.post("/news/sources/rbi", {"is_on": False}).status_code == 403
        assert guest.post("/news/sources/rbi/read").status_code == 403
        assert owner.post("/news/sources/rbi/read").json() == {"key": "rbi", "added": 0, "refused": 0, "error": None}
        assert owner.post("/news/sources/rbi", {"is_on": False}).json()["in_use"] is False
        assert owner.post("/news/sources/rbi/read").status_code == 409
        assert owner.post("/news/sources/nobody", {"is_on": True}).status_code == 404
        assert owner.post("/news/sources/rbi", {"is_on": True, "url": "https://evil.example"}).status_code == 422
        assert publishers.asked("rbi") == 1


def test_the_calendar_covers_the_days_asked_for(tmp_path: Path) -> None:
    with newsroom(tmp_path) as (server, _):
        person = server.person()
        short, long = person.get("/news/calendar?days=10").json(), person.get("/news/calendar?days=90").json()
        assert [r["title"] for r in short] == ["India: economic growth (GDP)", "US foreign trade", "US jobs report"]
        assert len(long) > len(short) and all(r["url"].startswith("https://") for r in long)
        assert person.get("/news/calendar?days=5000").status_code == 422


def test_the_news_agent_quotes_official_headlines_and_warns_before_a_date(tmp_path: Path) -> None:
    with newsroom(tmp_path) as (server, publishers):
        publishers.publish(
            "rbi", "RBI releases the Financial Stability Report, December 2026", NOW - timedelta(hours=1)
        )
        server.container.news_desk.refresh_if_due()
        person = server.person()
        made = person.post("/agents/news_and_events/run", {"instrument": "RELIANCE.NS"})
        assert made.status_code == 200, made.text
        outcome = made.json()
        assert outcome["data"]["official"] == 1 and "1 of them official" in outcome["summary"]
        assert outcome["data"]["headlines"] == [
            'Reserve Bank of India: "RBI releases the Financial Stability Report, December 2026"'
        ]


def test_with_sources_off_the_page_says_so_and_the_calendar_still_works(tmp_path: Path) -> None:
    with running_server(tmp_path, now=NOW) as server:
        person = server.person()
        found = person.get("/news/sources").json()
        assert not any(s["in_use"] for s in found["official"])
        assert "APEX_NEWS_SOURCES" in found["official"][0]["reason"]
        assert {r["nature"] for r in person.get("/news").json()} == {"date"}
