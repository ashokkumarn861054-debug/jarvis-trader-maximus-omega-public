"""When each market is open."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from services.markets.calendars import get_calendar


def at(day: int, hour: int, minute: int = 0, month: int = 6) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("calendar", "moment", "open_"),
    [
        ("FX", at(10, 3), True),  # Wednesday, before London
        ("FX", at(12, 20, 59), True),  # Friday, a minute before the close in New York
        ("FX", at(12, 21), False),  # Friday 17:00 New York (summer time)
        ("FX", at(13, 12), False),  # Saturday
        ("FX", at(14, 20, 59), False),
        ("FX", at(14, 21), True),  # Sunday 17:00 New York
        ("FX", at(9, 21, 30, month=1), True),  # a winter Friday: New York closes at 22:00 UTC
        ("FX", at(11, 21, 30, month=1), False),  # a winter Sunday, before 22:00 UTC
        ("XNSE", at(10, 3, 44), False),
        ("XNSE", at(10, 3, 45), True),  # 09:15 in Mumbai
        ("XNSE", at(10, 9, 59), True),
        ("XNSE", at(10, 10, 0), False),  # 15:30
        ("XNSE", at(13, 5), False),  # Saturday
        ("XNSE", datetime(2026, 1, 26, 5, tzinfo=UTC), False),  # Republic Day
        ("24X7", at(13, 3), True),
    ],
)
def test_opening_hours(calendar: str, moment: datetime, open_: bool) -> None:
    assert get_calendar(calendar).is_open(moment) is open_


def test_the_holiday_table_says_which_years_it_covers() -> None:
    nse = get_calendar("XNSE")
    assert nse.holidays_known(date(2026, 1, 26)) and not nse.holidays_known(date(2035, 1, 1))
    assert get_calendar("24X7").holidays_known(date(2035, 1, 1))


def test_a_market_that_never_closes_has_no_next_opening() -> None:
    coins = get_calendar("24X7").describe(at(6, 12))
    assert (coins["is_open"], coins["never_closes"], coins["next_open"]) == (True, True, None)
    shares = get_calendar("XNSE").describe(at(6, 12))
    assert shares["never_closes"] is False
    assert shares["next_open"] is not None
