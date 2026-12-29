"""When the exchanges of the world are open, for the clocks and the day band on the pages."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from services.markets.calendars import CALENDARS, active_fx_sessions

#: From east to west, with the city whose clock the venue follows.
VENUES: tuple[tuple[str, str], ...] = (
    ("XTKS", "Tokyo"),
    ("XHKG", "Hong Kong"),
    ("XNSE", "Mumbai"),
    ("XETR", "Frankfurt"),
    ("XLON", "London"),
    ("XNYS", "New York"),
    ("FX", "Currencies"),
    ("24X7", "Crypto"),
)


def world_sessions(now: datetime) -> dict[str, Any]:
    venues = []
    for calendar_id, city in VENUES:
        calendar = CALENDARS[calendar_id]
        local_day = now.astimezone(calendar.tz).date()
        nearby = calendar.sessions_between(local_day - timedelta(days=1), local_day + timedelta(days=2))
        current = None if calendar.kind == "continuous" else calendar.current_session(now)
        about = calendar.describe(now)
        venues.append(
            {
                "calendar": calendar_id,
                "city": city,
                "name": calendar.name,
                "timezone": calendar.timezone,
                "is_open": about["is_open"],
                "never_closes": about["never_closes"],
                "closes_at": current.close.isoformat() if current else None,
                "next_open": about["next_open"],
                "holiday_today": about["holiday_today"],
                "holidays_known": about["holiday_table_covers_today"],
                "sessions": [
                    {"open": s.open.isoformat(), "close": s.close.isoformat(), "early_close": s.early_close}
                    for s in nearby
                ],
            }
        )
    return {"now": now.isoformat(), "venues": venues, "currency_centres": active_fx_sessions(now)}
