"""Time in the owner's timezone, and the next run of repeating reminders."""

import calendar
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config

REPEATS = ("none", "daily", "weekdays", "weekly", "monthly", "yearly")


def tz():
    try:
        return ZoneInfo(config.load().get("timezone") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def now():
    return datetime.now(tz())


def parse_local(text):
    """'2026-10-20T15:00' (owner's local time) -> aware datetime."""
    t = text.strip().replace(" ", "T")
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz())
    return dt.astimezone(tz())


def next_after(local_dt, repeat, after):
    """Next occurrence of a repeating time strictly after `after`."""
    dt = local_dt
    for _ in range(4000):
        if dt > after:
            return dt
        if repeat == "daily":
            dt = dt + timedelta(days=1)
        elif repeat == "weekdays":
            dt = dt + timedelta(days=1)
            while dt.weekday() >= 5:
                dt = dt + timedelta(days=1)
        elif repeat == "weekly":
            dt = dt + timedelta(weeks=1)
        elif repeat == "monthly":
            y, m = (dt.year + (dt.month // 12), dt.month % 12 + 1)
            day = min(local_dt.day, calendar.monthrange(y, m)[1])
            dt = dt.replace(year=y, month=m, day=day)
        elif repeat == "yearly":
            y = dt.year + 1
            day = min(local_dt.day, calendar.monthrange(y, local_dt.month)[1])
            dt = dt.replace(year=y, day=day)
        else:
            return None
        # keep the wall-clock time across daylight-saving changes
        dt = dt.replace(tzinfo=None).replace(tzinfo=tz())
    return None


def friendly(dt):
    n = now()
    day = "today" if dt.date() == n.date() else "tomorrow" if dt.date() == (n + timedelta(days=1)).date() \
        else dt.strftime("%a %b ") + str(dt.day)
    return f"{day} at {dt.strftime('%I:%M %p').lstrip('0')}"
