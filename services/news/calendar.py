"""Official dates that move prices: interest rate decisions and the main economic figures, with where each was read.

The dates were taken from the publishers' own calendars on the day given with each series. Publishers do move dates, so
each event links to the page where the date can be checked. No date is guessed: a series ends where its publisher's
calendar ended, and ``coverage`` says so. A time of day is given only when the publisher states it, or, marked as
usual, when its last release came at that time.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

READ_ON = date(2026, 12, 30)
_NEW_YORK, _KOLKATA = ZoneInfo("America/New_York"), ZoneInfo("Asia/Kolkata")
_FED = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
_MOSPI = "https://www.mospi.gov.in/release-calendar"
#: Marks a date that every market watches, whatever its currency.
WORLD = "WORLD"
#: A series that ends within this time is reported, so that somebody looks up the next dates.
ENDS_SOON = timedelta(days=30)


@dataclass(frozen=True)
class Series:
    key: str
    title: str
    publisher: str
    url: str
    currency: str
    impact: str
    zone: ZoneInfo
    #: Month and day of 2027, in order.
    days: str
    at: time | None = None
    #: The time is that of the last release and not one the publisher promises.
    usual: bool = False
    note: str = ""
    worldwide: bool = False
    year: int = 2027

    def dates(self) -> Iterator[date]:
        for text in self.days.split():
            yield date.fromisoformat(f"{self.year}-{text}")

    @property
    def last(self) -> date:
        return max(self.dates())


SERIES: tuple[Series, ...] = (
    Series(
        "rbi_rates", "RBI interest rate decision", "Reserve Bank of India",
        "https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=62422", "INR", "high", _KOLKATA, "02-05",
        note="The meeting is from 3 to 5 February. The RBI had not yet published its dates from April 2027.",
    ),
    Series(
        "in_inflation", "India: consumer prices (CPI)", "Ministry of Statistics, India", _MOSPI, "INR", "high",
        _KOLKATA, "01-12 02-12 03-12",
    ),
    Series(
        "in_growth", "India: economic growth (GDP)", "Ministry of Statistics, India", _MOSPI, "INR", "high", _KOLKATA,
        "01-07 02-26", note="January: first advance estimate of the year. February: October to December quarter.",
    ),
    Series(
        "in_output", "India: industrial production", "Ministry of Statistics, India", _MOSPI, "INR", "medium", _KOLKATA,
        # The calendar says the 28th, or the next working day. In February and March the 28th is a Sunday.
        "01-28 03-01 03-29",
    ),
    Series(
        "fed_rates", "US interest rate decision (Federal Reserve)", "Federal Reserve Board", _FED, "USD", "high",
        _NEW_YORK, "01-27 03-17 04-28 06-09 07-28 09-15 10-27 11-17", time(14, 0), usual=True,
        note="Each date is tentative until the meeting before it confirms it.", worldwide=True,
    ),
    Series(
        "us_inflation", "US consumer prices (CPI)", "US Bureau of Labor Statistics",
        "https://www.bls.gov/schedule/news_release/cpi.htm", "USD", "high", _NEW_YORK,
        "01-13 02-11 03-10 04-13 05-12 06-10 07-14 08-11 09-14 10-14 11-10 12-10", time(8, 30),
    ),
    Series(
        "us_jobs", "US jobs report", "US Bureau of Labor Statistics",
        "https://www.bls.gov/schedule/news_release/empsit.htm", "USD", "high", _NEW_YORK,
        "01-08 02-05 03-05 04-02 05-07 06-04 07-02 08-06 09-03 10-08 11-05 12-03", time(8, 30),
    ),
    Series(
        "us_growth", "US economic growth, income, and spending", "US Bureau of Economic Analysis",
        "https://www.bea.gov/news/schedule", "USD", "high", _NEW_YORK,
        "01-28 02-25 03-31 04-29 05-27 06-25 07-29 08-25 09-30 10-28 11-24 12-22", time(8, 30),
    ),
    Series(
        "us_trade", "US foreign trade", "US Bureau of Economic Analysis", "https://www.bea.gov/news/schedule", "USD",
        "medium", _NEW_YORK, "01-07 02-04 03-09 04-06 05-05 06-09 07-07 08-05 09-08 10-06 11-04 12-07", time(8, 30),
    ),
    Series(
        "ecb_rates", "Euro area interest rate decision (ECB)", "European Central Bank",
        "https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html", "EUR", "high", ZoneInfo("Europe/Berlin"),
        "02-04 03-18 04-29 06-10 07-22 09-09 10-28 12-16", time(14, 15), usual=True,
    ),
    Series(
        "boe_rates", "UK interest rate decision (Bank of England)", "Bank of England",
        "https://www.bankofengland.co.uk/monetary-policy/upcoming-mpc-dates", "GBP", "high", ZoneInfo("Europe/London"),
        "02-04 03-18 04-29 06-17 07-29 09-16 11-04 12-16", time(12, 0), usual=True,
    ),
    Series(
        "boj_rates", "Japan interest rate decision (Bank of Japan)", "Bank of Japan",
        "https://www.boj.or.jp/en/mopo/mpmsche_minu/index.htm", "JPY", "high", ZoneInfo("Asia/Tokyo"),
        "01-22 03-18 04-28 06-11 07-22 09-22 10-29 12-17",
    ),
)  # fmt: skip


#: Large events that are not in the list, because no official date was published when it was made.
UNDATED: tuple[tuple[str, str], ...] = (
    (
        "Union Budget of India",
        "The government had not announced the day. By custom it is 1 February. Enter it by hand once it is official.",
    ),
)


def _row(series: Series, day: date) -> dict[str, Any]:
    at = datetime.combine(day, series.at or time(), tzinfo=series.zone).astimezone(UTC)
    return {
        "id": f"official:{series.key}:{day.isoformat()}", "kind": "event", "title": series.title,
        "source": series.publisher, "url": series.url, "classification": "official", "impact": series.impact,
        "affects": [series.currency, *([WORLD] if series.worldwide else [])], "sentiment": 0.0, "time": at,
        "day": day.isoformat(),
        "time_known": series.at is not None, "time_is_usual": series.usual, "note": series.note,
        "read_on": READ_ON.isoformat(),
    }  # fmt: skip


def official_events(start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Official dates from ``start`` to ``end``, the earliest first."""
    rows = [_row(series, day) for series in SERIES for day in series.dates()]
    return sorted((r for r in rows if start <= r["time"] <= end), key=lambda r: (r["time"], r["title"]))


def coverage(now: datetime) -> list[dict[str, Any]]:
    """How far each series is known, and which ones need new dates."""
    today = now.date()
    return [
        {
            "key": s.key, "title": s.title, "publisher": s.publisher, "url": s.url, "currency": s.currency,
            "known_until": s.last.isoformat(), "read_on": READ_ON.isoformat(),
            "ends_soon": s.last - today < ENDS_SOON,
        }
        for s in SERIES
    ]  # fmt: skip
