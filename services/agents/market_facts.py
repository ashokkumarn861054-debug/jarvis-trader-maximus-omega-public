"""When an exchange is open, which holidays come next, and when a future ends: from the calendars and contract lists."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from services.markets.calendars import TradingCalendar, get_calendar
from services.markets.instruments import Instrument, front_contract, get_instrument

_INDIA = ZoneInfo("Asia/Kolkata")
#: Which exchange a question means. The last one stands for every other question.
_EXCHANGES = (
    (re.compile(r"\bmcx\b|\bcommodit\w+"), "XMCX", "The commodity exchange MCX"),
    (re.compile(r"\bu\.?s\.?a?\b|\bnyse\b|\bnasdaq\b|\bamerican?\b|\bwall street\b"), "XNYS", "The US share market"),
    (re.compile(r""), "XNSE", "The Indian share market"),
)
_HOLIDAY = re.compile(r"\bholidays?\b")
_HOURS = re.compile(
    r"\bholidays?\b|\b(?:markets?|trading|exchange|nse|bse|mcx|nyse|nasdaq) (?:timings?|hours|times?)\b"
    r"|\b(?:when|what time|until when|how long)\b.*\b(?:markets?|exchanges?|nse|bse|mcx|nyse|nasdaq|trading)\b.*"
    r"\b(?:opens?|close[sd]?|starts?|ends?|begins?)\b"
    r"|\b(?:is|are|was|will)\b.*\b(?:markets?|exchanges?|nse|bse|mcx|nyse|nasdaq)\b.*\b(?:open|closed|shut)\b"
)
_CONTRACT = re.compile(r"\bexpir\w+|\blot sizes?\b|\bcontract sizes?\b|\bsize of (?:one|a|1) (?:lot|contract)\b")
#: The metal or fuel that a future on an Indian exchange follows.
ROOTS = {
    "XAUUSD": "GOLD", "GC": "GOLD", "XAGUSD": "SILVER", "CL": "CRUDEOIL", "BZ": "CRUDEOIL",
    "CRUDEOIL.MCX": "CRUDEOIL", "NG": "NATURALGAS", "HG": "COPPER",
}  # fmt: skip


def day_name(day: date) -> str:
    return f"{day.day} {day:%B}"


def clock_time(at: datetime, zone: ZoneInfo) -> str:
    return at.astimezone(zone).strftime("%I:%M %p").lstrip("0")


def _at(at: datetime, calendar: TradingCalendar) -> str:
    """A time at the exchange, and in India too when that is somewhere else."""
    if calendar.tz == _INDIA:
        return f"{clock_time(at, _INDIA)} India time"
    place = calendar.timezone.rsplit("/", 1)[-1].replace("_", " ")
    return f"{clock_time(at, calendar.tz)} {place} time ({clock_time(at, _INDIA)} in India)"


def asks_hours(question: str) -> bool:
    return _HOURS.search(question.lower()) is not None


def _exchange(question: str) -> tuple[TradingCalendar, str]:
    return next((get_calendar(key), name) for form, key, name in _EXCHANGES if form.search(question.lower()))


def session_line(now: datetime, question: str = "") -> str:
    """Whether the exchange is open, and when that changes."""
    calendar, name = _exchange(question)
    session = calendar.current_session(now)
    if session is not None:
        return f"{name} is open until {_at(session.close, calendar)}."
    opens = calendar.next_open(now)
    if opens is None:
        return f"{name} is closed."
    local, today = opens.astimezone(calendar.tz), now.astimezone(calendar.tz).date()
    day = {today: "today", today + timedelta(days=1): "tomorrow"}.get(
        local.date(), f"on {local:%A}, {day_name(local.date())}"
    )
    reason = calendar.holiday_name(today)
    return f"{name} is closed{f' today ({reason})' if reason else ''}. It opens {day} at {_at(opens, calendar)}."


def _next_holidays(calendar: TradingCalendar, today: date, most: int) -> str:
    """The holidays that fall on a weekday. An exchange whose list is not here says so."""
    if not calendar.holidays_known(today):
        return f"The list of holidays of {calendar.name} is not in this application. See the exchange's own page."
    days = (today + timedelta(days=n) for n in range(1, 400))
    found = [d for d in days if d.weekday() in calendar.weekdays and calendar.holiday_name(d)][:most]
    text = "; ".join(f"{d:%A}, {day_name(d)}{f' {d.year}' if d.year != today.year else ''} "
                     f"({calendar.holiday_name(d)})" for d in found)  # fmt: skip
    last = calendar.covered_years[1] if calendar.covered_years else today.year
    if not found:
        return f"No later holiday is known: the list in this application ends with {last}."
    return f"The next {'holiday' if len(found) == 1 else 'holidays'} on a weekday: {text}."


def hours_lines(now: datetime, question: str) -> list[str]:
    """Open or closed now, the usual hours, and the next holidays."""
    calendar, name = _exchange(question)
    today = now.astimezone(calendar.tz).date()
    usual = next(s for s in (calendar.session(today + timedelta(days=n)) for n in range(1, 15)) if s is not None)
    lines = [
        session_line(now, question),
        f"On a usual day it is open from {clock_time(usual.open, calendar.tz)} to {_at(usual.close, calendar)}, "
        "Monday to Friday.",
        _next_holidays(calendar, today, 3 if _HOLIDAY.search(question.lower()) else 1),
    ]
    if calendar.id == "XMCX":
        lines[1] += " The evening end moves with the clock change in the US."
    if calendar.id == "XNSE":
        lines.append("Coins such as Bitcoin trade day and night, on every day of the year.")
    return lines


def asks_contract(question: str) -> bool:
    return _CONTRACT.search(question.lower()) is not None


def contract_lines(symbol: str, now: datetime) -> list[str]:
    """When the future on an instrument ends and how much one contract is."""
    item, today = get_instrument(symbol), now.astimezone(_INDIA).date()
    future: Instrument | None = item
    if item.expiry is None:
        future = front_contract(item.symbol, today) or front_contract(ROOTS.get(item.symbol, ""), today)
    if future is None or future.expiry is None:
        return [
            f"No list of futures on {item.symbol} is here, so I cannot tell an expiry date or a lot size. The exchange "
            "publishes both."
        ]
    left = (future.expiry - today).days
    when = "today" if left == 0 else "tomorrow" if left == 1 else f"in {left} days" if left > 0 else "over already"
    first = "" if future is item else f"The next future on {item.name} to end is {future.symbol}. "
    size = future.notes[0] if future.notes else f"One contract is {future.contract_size:g} times the price."
    return [
        f"{first or f'{future.symbol}: '}It ends on {future.expiry:%A}, {day_name(future.expiry)} {future.expiry.year} "
        f"({when}). {size}",
        "Options are not in this application, and their dates can differ.",
    ]
