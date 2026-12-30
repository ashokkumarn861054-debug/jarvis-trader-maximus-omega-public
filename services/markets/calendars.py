"""Exchange trading calendars, session state, and bars-per-year.

Holiday tables
--------------
* NSE and BSE: official circulars for calendar 2026 (NSE/FAOP/71777 plus the 15 January 2026 closure,
  NSE/CMTR/72260) and 2027 (NSE/CMTR/78111). Islamic and other lunar holidays are announced each year and
  cannot be computed, so other years are marked as not covered.
* NYSE: computed from the exchange's published rules. The unit tests compare the result with the calendar
  the exchange published for 2027, 2028, and 2029.
* London, Tokyo, Hong Kong, and Xetra: session hours only. Their holidays are not loaded and the calendar
  says so.

NSE and BSE close
-----------------
Continuous trading ends at 15:30 IST, followed since 7 December 2026 by a closing auction that runs to
15:40 IST. Between 3 August and 4 December 2026, stocks with derivatives stopped continuous trading at
15:15. Bars up to 15:40 are therefore valid, and the official close comes from the auction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from core.contracts.market import Timeframe
from core.exceptions import InvalidRequestError

_IST = "Asia/Kolkata"
_NY = "America/New_York"

_NSE_HOLIDAYS: dict[date, str] = {
    date(2026, 1, 15): "Maharashtra municipal elections",
    date(2026, 1, 26): "Republic Day",
    date(2026, 3, 3): "Holi",
    date(2026, 3, 26): "Shri Ram Navami",
    date(2026, 3, 31): "Shri Mahavir Jayanti",
    date(2026, 4, 3): "Good Friday",
    date(2026, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2026, 5, 1): "Maharashtra Day",
    date(2026, 5, 28): "Bakri Id",
    date(2026, 6, 26): "Muharram",
    date(2026, 9, 14): "Ganesh Chaturthi",
    date(2026, 10, 2): "Mahatma Gandhi Jayanti",
    date(2026, 10, 20): "Dussehra",
    date(2026, 11, 10): "Diwali-Balipratipada",
    date(2026, 11, 24): "Prakash Gurpurb Sri Guru Nanak Dev",
    date(2026, 12, 25): "Christmas",
    date(2027, 1, 26): "Republic Day",
    date(2027, 3, 10): "Id-Ul-Fitr (Ramadan Eid)",
    date(2027, 3, 22): "Holi",
    date(2027, 3, 26): "Good Friday",
    date(2027, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2027, 4, 15): "Shri Ram Navami",
    date(2027, 4, 19): "Shri Mahavir Jayanti",
    date(2027, 5, 17): "Bakri Id",
    date(2027, 6, 16): "Muharram",
    date(2027, 10, 29): "Diwali Laxmi Pujan (Muhurat session timings announced separately)",
}


@dataclass(frozen=True)
class Session:
    """One continuous trading session, in UTC."""

    day: date
    open: datetime
    close: datetime
    early_close: bool = False


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def easter_sunday(year: int) -> date:
    """Gregorian Easter (Meeus/Jones/Butcher algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month = (h + m - 7 * n + 114) // 31
    day = (h + m - 7 * n + 114) % 31 + 1
    return date(year, month, day)


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


#: One-off full-day closures that no rule produces.
_NYSE_SPECIAL_CLOSURES: dict[date, str] = {
    date(2012, 10, 29): "Hurricane Sandy",
    date(2012, 10, 30): "Hurricane Sandy",
    date(2018, 12, 5): "National Day of Mourning (George H. W. Bush)",
    date(2025, 1, 9): "National Day of Mourning (Jimmy Carter)",
}


@lru_cache(maxsize=256)
def nyse_holidays(year: int) -> dict[date, str]:
    """Full-day NYSE closures for ``year``, from the exchange's standing rules."""
    out: dict[date, str] = {}
    new_year = date(year, 1, 1)
    # A Saturday 1 January is not observed on the preceding Friday, which is the last day of the old year.
    if new_year.weekday() == 6:
        out[new_year + timedelta(days=1)] = "New Year's Day"
    elif new_year.weekday() != 5:
        out[new_year] = "New Year's Day"
    out[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King, Jr. Day"
    out[_nth_weekday(year, 2, 0, 3)] = "Washington's Birthday"
    out[easter_sunday(year) - timedelta(days=2)] = "Good Friday"
    out[_last_weekday(year, 5, 0)] = "Memorial Day"
    if year >= 2022:
        out[_observed(date(year, 6, 19))] = "Juneteenth"
    out[_observed(date(year, 7, 4))] = "Independence Day"
    out[_nth_weekday(year, 9, 0, 1)] = "Labor Day"
    out[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
    out[_observed(date(year, 12, 25))] = "Christmas Day"
    out.update({d: name for d, name in _NYSE_SPECIAL_CLOSURES.items() if d.year == year})
    return out


@lru_cache(maxsize=256)
def nyse_early_closes(year: int) -> dict[date, time]:
    """Days the NYSE closes at 13:00 New York time."""
    holidays = nyse_holidays(year)
    candidates = [
        date(year, 7, 3),
        _nth_weekday(year, 11, 3, 4) + timedelta(days=1),
        date(year, 12, 24),
    ]
    return {d: time(13, 0) for d in candidates if d.weekday() < 5 and d not in holidays}


@lru_cache(maxsize=256)
def target_holidays(year: int) -> dict[date, str]:
    """Days on which the European Central Bank publishes no exchange rates, although currencies are traded."""
    easter = easter_sunday(year)
    return {
        date(year, 1, 1): "New Year's Day",
        easter - timedelta(days=2): "Good Friday",
        easter + timedelta(days=1): "Easter Monday",
        date(year, 5, 1): "Labour Day",
        date(year, 12, 25): "Christmas Day",
        date(year, 12, 26): "Boxing Day",
    }


@dataclass(frozen=True)
class TradingCalendar:
    """Weekly session pattern plus holidays for one venue."""

    id: str
    name: str
    timezone: str
    open_time: time = time(0, 0)
    close_time: time = time(0, 0)
    weekdays: frozenset[int] = frozenset(range(5))
    kind: str = "session"  # session | continuous | fx | futures
    holiday_source: str = "none"
    covered_years: tuple[int, int] | None = None
    typical_days_per_year: float = 252.0
    closing_auction_minutes: int = 0
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def holiday_name(self, day: date) -> str | None:
        if self.holiday_source == "nse":
            return _NSE_HOLIDAYS.get(day)
        if self.holiday_source == "nyse":
            return nyse_holidays(day.year).get(day)
        return None

    def holidays_known(self, day: date) -> bool:
        """False when the platform has no holiday table for that date."""
        if self.kind == "continuous":
            return True
        if self.covered_years is None:
            return False
        return self.covered_years[0] <= day.year <= self.covered_years[1]

    def session(self, day: date) -> Session | None:
        """The session that belongs to local calendar date ``day``; ``None`` when closed."""
        if self.kind == "continuous":
            start = datetime.combine(day, time(0, 0), tzinfo=UTC)
            return Session(day, start, start + timedelta(days=1))
        if self.kind in ("fx", "futures"):
            return self._rolling_session(day)
        if day.weekday() not in self.weekdays or self.holiday_name(day) is not None:
            return None
        close = self.close_time
        early = False
        if self.holiday_source == "nyse" and day in nyse_early_closes(day.year):
            close, early = nyse_early_closes(day.year)[day], True
        return Session(
            day,
            datetime.combine(day, self.open_time, tzinfo=self.tz).astimezone(UTC),
            datetime.combine(day, close, tzinfo=self.tz).astimezone(UTC),
            early,
        )

    def _rolling_session(self, day: date) -> Session | None:
        # The trading day named ``day`` runs from the previous evening to ``day``'s close.
        if day.weekday() >= 5:
            return None
        start = datetime.combine(day - timedelta(days=1), self.open_time, tzinfo=self.tz).astimezone(UTC)
        end = datetime.combine(day, self.close_time, tzinfo=self.tz).astimezone(UTC)
        return Session(day, start, end)

    def _candidate_days(self, at: datetime, back: int, forward: int) -> list[date]:
        local = at.astimezone(self.tz).date()
        return [local + timedelta(days=offset) for offset in range(-back, forward + 1)]

    def is_open(self, at: datetime) -> bool:
        if self.kind == "continuous":
            return True
        for day in self._candidate_days(at, 1, 1):
            sess = self.session(day)
            if sess is not None and sess.open <= at < sess.close:
                return True
        return False

    def last_completed_session(self, at: datetime) -> Session | None:
        """Most recent session that had closed by ``at``."""
        for day in reversed(self._candidate_days(at, 14, 1)):
            sess = self.session(day)
            if sess is not None and sess.close <= at:
                return sess
        return None

    def current_session(self, at: datetime) -> Session | None:
        for day in self._candidate_days(at, 1, 1):
            sess = self.session(day)
            if sess is not None and sess.open <= at < sess.close:
                return sess
        return None

    def next_open(self, at: datetime) -> datetime | None:
        if self.kind == "continuous":
            return at
        for day in self._candidate_days(at, 1, 20):
            sess = self.session(day)
            if sess is not None and sess.open > at:
                return sess.open
        return None

    def sessions_between(self, start: date, end: date) -> list[Session]:
        out: list[Session] = []
        day = start
        while day <= end:
            sess = self.session(day)
            if sess is not None:
                out.append(sess)
            day += timedelta(days=1)
        return out

    def session_seconds(self) -> float:
        """Length of a regular session."""
        if self.kind == "continuous":
            return 86_400.0
        ref = date(2026, 6, 10)  # An ordinary Wednesday everywhere.
        sess = self.session(ref)
        if sess is None:  # pragma: no cover - the reference day is open on every calendar
            raise InvalidRequestError(f"Calendar {self.id} has no regular session.")
        return (sess.close - sess.open).total_seconds()

    def periods_per_year(self, timeframe: Timeframe | str) -> float:
        """Bars in a year, used to annualise volatility and Sharpe ratios.

        Hourly NSE bars and hourly crypto bars annualise very differently (about 1,550 against 8,760), so
        this must come from the venue's own trading hours.
        """
        tf = Timeframe.parse(timeframe)
        days = 365.0 if self.kind == "continuous" else self.typical_days_per_year
        if tf is Timeframe.D1:
            return days
        if tf is Timeframe.W1:
            return 365.25 / 7.0
        if tf is Timeframe.MN1:
            return 12.0
        return days * max(1.0, self.session_seconds() / tf.seconds)

    def describe(self, at: datetime | None = None) -> dict[str, object]:
        now = at or datetime.now(UTC)
        local_day = now.astimezone(self.tz).date()
        never_closes = self.kind == "continuous"
        upcoming = None if never_closes else self.next_open(now)
        return {
            "calendar": self.id,
            "name": self.name,
            "timezone": self.timezone,
            "is_open": self.is_open(now),
            "never_closes": never_closes,
            "next_open": upcoming.isoformat() if upcoming else None,
            "holiday_today": self.holiday_name(local_day),
            "holiday_table_covers_today": self.holidays_known(local_day),
            "notes": list(self.notes),
        }


CALENDARS: dict[str, TradingCalendar] = {
    "24X7": TradingCalendar("24X7", "Continuous (crypto)", "UTC", kind="continuous", typical_days_per_year=365.0),
    "FX": TradingCalendar(
        "FX",
        "Spot foreign exchange",
        _NY,
        open_time=time(17, 0),
        close_time=time(17, 0),
        kind="fx",
        typical_days_per_year=260.0,
        notes=("Trades from Sunday 17:00 to Friday 17:00 New York time.", "Thin holiday sessions are not modelled."),
    ),
    "XNSE": TradingCalendar(
        "XNSE",
        "National Stock Exchange of India",
        _IST,
        open_time=time(9, 15),
        close_time=time(15, 30),
        holiday_source="nse",
        covered_years=(2026, 2027),
        typical_days_per_year=247.0,
        closing_auction_minutes=10,
        notes=(
            "A closing auction runs from 15:30 to 15:40 IST.",
            "Muhurat and other special sessions are not modelled.",
        ),
    ),
    "XBOM": TradingCalendar(
        "XBOM",
        "BSE",
        _IST,
        open_time=time(9, 15),
        close_time=time(15, 30),
        holiday_source="nse",
        covered_years=(2026, 2027),
        typical_days_per_year=247.0,
        closing_auction_minutes=10,
        notes=("BSE follows the same 2026 and 2027 equity holiday dates as NSE.",),
    ),
    "XNYS": TradingCalendar(
        "XNYS",
        "New York Stock Exchange and Nasdaq",
        _NY,
        open_time=time(9, 30),
        close_time=time(16, 0),
        holiday_source="nyse",
        covered_years=(2003, 2099),
        typical_days_per_year=252.0,
    ),
    "CMES": TradingCalendar(
        "CMES",
        "CME Globex futures",
        _NY,
        open_time=time(18, 0),
        close_time=time(17, 0),
        kind="futures",
        typical_days_per_year=258.0,
        notes=("Exchange holidays and shortened sessions are not loaded.",),
    ),
    "XMCX": TradingCalendar(
        "XMCX",
        "Multi Commodity Exchange of India",
        _IST,
        open_time=time(9, 0),
        close_time=time(23, 30),
        typical_days_per_year=252.0,
        notes=("The evening close moves with US daylight saving time.", "Exchange holidays are not loaded."),
    ),
    "XNCD": TradingCalendar(
        "XNCD",
        "Currency futures on NSE",
        _IST,
        open_time=time(9, 0),
        close_time=time(17, 0),
        typical_days_per_year=242.0,
        notes=("Exchange holidays are not loaded.", "Pairs without the rupee trade until 19:30."),
    ),
    "XLON": TradingCalendar(
        "XLON",
        "London Stock Exchange",
        "Europe/London",
        open_time=time(8, 0),
        close_time=time(16, 30),
        typical_days_per_year=253.0,
        notes=("Exchange holidays are not loaded.",),
    ),
    "XETR": TradingCalendar(
        "XETR",
        "Deutsche Boerse Xetra",
        "Europe/Berlin",
        open_time=time(9, 0),
        close_time=time(17, 30),
        typical_days_per_year=254.0,
        notes=("Exchange holidays are not loaded.",),
    ),
    "XTKS": TradingCalendar(
        "XTKS",
        "Tokyo Stock Exchange",
        "Asia/Tokyo",
        open_time=time(9, 0),
        close_time=time(15, 30),
        typical_days_per_year=245.0,
        notes=("The lunch break and exchange holidays are not modelled.",),
    ),
    "XHKG": TradingCalendar(
        "XHKG",
        "Hong Kong Stock Exchange",
        "Asia/Hong_Kong",
        open_time=time(9, 30),
        close_time=time(16, 0),
        typical_days_per_year=246.0,
        notes=("The lunch break and exchange holidays are not modelled.",),
    ),
}


def get_calendar(calendar_id: str) -> TradingCalendar:
    try:
        return CALENDARS[calendar_id]
    except KeyError as exc:
        raise InvalidRequestError(f"Unknown trading calendar '{calendar_id}'.") from exc


def active_fx_sessions(now: datetime | None = None) -> list[str]:
    """Named FX dealing sessions open at ``now``, honouring each city's daylight saving time."""
    ref = now or datetime.now(UTC)
    if not CALENDARS["FX"].is_open(ref):
        return ["Closed"]
    windows = (
        ("Sydney", "Australia/Sydney", time(7, 0), time(16, 0)),
        ("Tokyo", "Asia/Tokyo", time(9, 0), time(18, 0)),
        ("London", "Europe/London", time(8, 0), time(17, 0)),
        ("New York", _NY, time(8, 0), time(17, 0)),
    )
    open_now = [name for name, tz, start, end in windows if start <= ref.astimezone(ZoneInfo(tz)).time() < end]
    return open_now or ["Off-Peak"]
