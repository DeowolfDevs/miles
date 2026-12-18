"""Each person's own Google Calendar, read from its secret iCal address.

Google Calendar → Settings → (your calendar) → Integrate calendar → "Secret address in iCal format".
Miles fetches it every half hour (read-only) so the family calendar, briefings and the family page
include both parents' own appointments. Miles can't add to Google Calendar this way; events Miles
keeps reach phones through his own calendar feed.
"""

import json
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import clock, config, db, family, net

log = logging.getLogger("miles.gcal")
DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}

SCHEMA = """CREATE TABLE IF NOT EXISTS ext_events (
    owner INTEGER NOT NULL, uid TEXT NOT NULL, title TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL DEFAULT '',
    place TEXT NOT NULL DEFAULT '', rrule TEXT NOT NULL DEFAULT '', exdates TEXT NOT NULL DEFAULT '[]')"""


class CalError(Exception):
    pass


def _table():
    db.execute(SCHEMA)


def feeds():
    try:
        return json.loads(config.secret("cal_feeds") or "{}")
    except ValueError:
        return {}


def connect(uid, url):
    url = (url or "").strip()
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if not url.startswith("https://") or ".ics" not in url:
        raise CalError("Paste the “Secret address in iCal format” (it starts with https:// and ends in .ics).")
    if "/public/" in url:
        raise CalError("That's the public address. Use the *secret* address just below it.")
    events = parse(_fetch(url))
    f = feeds()
    f[str(uid)] = url
    config.set_secret("cal_feeds", json.dumps(f))
    _store(uid, events)
    return len(events)


def disconnect(uid):
    f = feeds()
    f.pop(str(uid), None)
    config.set_secret("cal_feeds", json.dumps(f))
    _table()
    db.execute("DELETE FROM ext_events WHERE owner = ?", (int(uid),))


def _fetch(url):
    try:
        content, _ = net.request("GET", url, raw=True, timeout=45)
    except net.HttpError as e:
        if e.status in (401, 403, 404):
            raise CalError("Google didn't accept that calendar address. Copy the secret address again "
                           "(if you pressed Reset, the old one stopped working).") from None
        raise CalError(f"Couldn't read the calendar (HTTP {e.status}).") from None
    except OSError as e:
        raise CalError(f"Couldn't reach Google Calendar ({e}).") from None
    text = content.decode("utf-8", errors="replace")
    if "BEGIN:VCALENDAR" not in text[:500]:
        raise CalError("That address didn't return a calendar.")
    return text


def refresh(uid):
    url = feeds().get(str(uid))
    if not url:
        return 0
    events = parse(_fetch(url))
    _store(uid, events)
    db.put(f"cal_checked:{uid}", time.time())
    return len(events)


def _store(uid, events):
    _table()
    with db._lock:
        c = db.conn()
        c.execute("DELETE FROM ext_events WHERE owner = ?", (int(uid),))
        c.executemany("INSERT INTO ext_events (owner, uid, title, start, end, place, rrule, exdates) VALUES (?,?,?,?,?,?,?,?)",
                      [(int(uid), e["uid"], e["title"], e["start"], e["end"], e["place"], e["rrule"],
                        json.dumps(e["exdates"])) for e in events])
        c.commit()


# --- parsing iCal ------------------------------------------------------------------------

def _unfold(text):
    return re.sub(r"\r?\n[ \t]", "", text).replace("\r\n", "\n").split("\n")


def _unesc(v):
    return v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def _when(params, value):
    """-> 'YYYY-MM-DD' (all day) or local 'YYYY-MM-DDTHH:MM' in the family's time zone."""
    value = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    dt = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        try:
            dt = dt.replace(tzinfo=ZoneInfo(params.get("TZID", "")) if params.get("TZID") else clock.tz())
        except (ZoneInfoNotFoundError, ValueError):
            dt = dt.replace(tzinfo=clock.tz())
    return dt.astimezone(clock.tz()).strftime("%Y-%m-%dT%H:%M")


def parse(text):
    events, cur, overrides = [], None, []
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {"uid": "", "title": "", "start": "", "end": "", "place": "", "rrule": "", "exdates": [],
                   "status": "", "recurrence_id": ""}
            continue
        if line == "END:VEVENT":
            if cur and cur["start"] and cur["status"] != "CANCELLED":
                (overrides if cur["recurrence_id"] else events).append(cur)
            elif cur and cur["recurrence_id"]:
                overrides.append(cur)      # a cancelled single instance: still remove it from the series
            cur = None
            continue
        if cur is None or ":" not in line:
            continue
        head, _, value = line.partition(":")
        name, *rest = head.split(";")
        params = dict(p.split("=", 1) for p in rest if "=" in p)
        try:
            if name == "UID":
                cur["uid"] = value
            elif name == "SUMMARY":
                cur["title"] = _unesc(value)[:120]
            elif name == "LOCATION":
                cur["place"] = _unesc(value)[:120]
            elif name == "DTSTART":
                cur["start"] = _when(params, value)
            elif name == "DTEND":
                cur["end"] = _when(params, value)
            elif name == "RRULE":
                cur["rrule"] = value
            elif name == "EXDATE":
                cur["exdates"] += [_when(params, v)[:10] for v in value.split(",") if v]
            elif name == "STATUS":
                cur["status"] = value.upper()
            elif name == "RECURRENCE-ID":
                cur["recurrence_id"] = _when(params, value)[:10]
        except ValueError:
            continue
    # a moved/cancelled instance of a repeating event replaces that day of the series
    by_uid = {e["uid"]: e for e in events if e["rrule"]}
    for o in overrides:
        master = by_uid.get(o["uid"])
        if master:
            master["exdates"].append(o["recurrence_id"])
        if o["start"] and o["status"] != "CANCELLED":
            o = dict(o, rrule="")
            events.append(o)
    for e in events:
        if not e["title"]:
            e["title"] = "(busy)"
        if len(e["start"]) == 10 and e["end"] and len(e["end"]) == 10:
            # iCal all-day ends are exclusive; keep the last day
            e["end"] = (date.fromisoformat(e["end"]) - timedelta(days=1)).isoformat()
    return events


# --- repeating events --------------------------------------------------------------------

def _rule(rrule):
    return dict(p.split("=", 1) for p in rrule.split(";") if "=" in p)


def _add_months(d, n):
    import calendar
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    if d.day > calendar.monthrange(y, m)[1]:
        return None          # e.g. the 31st in a 30-day month: iCal skips it
    return d.replace(year=y, month=m)


def occurrences(ev, d0, d1):
    first = date.fromisoformat(ev["start"][:10])
    if not ev["rrule"]:
        last = date.fromisoformat(ev["end"][:10]) if ev["end"] and len(ev["end"]) == 10 else first
        return [first] if first <= d1 and last >= d0 else []
    r = _rule(ev["rrule"])
    freq, interval = r.get("FREQ", ""), max(int(r.get("INTERVAL", "1") or 1), 1)
    until = None
    if r.get("UNTIL"):
        try:
            until = date.fromisoformat(_when({}, r["UNTIL"])[:10]) if "T" in r["UNTIL"] else \
                date(int(r["UNTIL"][:4]), int(r["UNTIL"][4:6]), int(r["UNTIL"][6:8]))
        except ValueError:
            until = None
    count = int(r["COUNT"]) if r.get("COUNT", "").isdigit() else None
    skip = set(json.loads(ev["exdates"]) if isinstance(ev["exdates"], str) else ev["exdates"])
    out, n = [], 0

    def take(d):
        nonlocal n
        n += 1
        if d0 <= d <= d1 and d.isoformat() not in skip:
            out.append(d)

    def done(d):
        return (until and d > until) or (count and n >= count) or d > d1

    if freq == "WEEKLY":
        byday = [DAYS[x[-2:]] for x in r.get("BYDAY", "").split(",") if x[-2:] in DAYS] or [first.weekday()]
        week = first - timedelta(days=first.weekday())
        for _ in range(3000):
            for wd in sorted(byday):
                d = week + timedelta(days=wd)
                if d < first:
                    continue
                if done(d):
                    return out
                take(d)
            week += timedelta(weeks=interval)
        return out
    for i in range(3000):
        if freq == "DAILY":
            d = first + timedelta(days=i * interval)
        elif freq == "MONTHLY":
            if r.get("BYDAY") and re.fullmatch(r"-?\d[A-Z]{2}", r["BYDAY"]):
                d = _nth_weekday(_add_months(first.replace(day=1), i * interval), r["BYDAY"])
            else:
                d = _add_months(first, i * interval)
        elif freq == "YEARLY":
            try:
                d = first.replace(year=first.year + i * interval)
            except ValueError:
                d = None
        else:
            return [first] if d0 <= first <= d1 else []
        if d is None:
            continue
        if done(d):
            break
        take(d)
    return out


def _nth_weekday(month_start, spec):
    import calendar
    n, wd = int(spec[:-2]), DAYS[spec[-2:]]
    days = [month_start.replace(day=k) for k in range(1, calendar.monthrange(month_start.year, month_start.month)[1] + 1)
            if month_start.replace(day=k).weekday() == wd]
    try:
        return days[n - 1] if n > 0 else days[n]
    except IndexError:
        return None


def between(d0, d1, exclude_owner=None):
    """Occurrences of everyone's Google events as (date, event-like dict) for the family calendar."""
    _table()
    rows = db.query("SELECT * FROM ext_events" + (" WHERE owner != ?" if exclude_owner else ""),
                    (exclude_owner,) if exclude_owner else ())
    out = []
    for ev in rows:
        m = family.member(ev["owner"])
        if not m:
            continue
        for d in occurrences(ev, d0, d1):
            out.append((d, {"id": None, "uid": ev["uid"], "title": ev["title"], "start": ev["start"], "end": ev["end"],
                            "who": m["name"], "place": ev["place"], "notes": "", "repeat": "none", "until": "",
                            "source": "google", "owner": ev["owner"], "seq": 0, "cancelled": 0,
                            "updated": time.time()}))
    return out
