"""The family calendar: events, what's coming up, and calendar files (.ics) for phones.

Events are kept in the family's local time:
    start "2026-12-20T15:00" (timed) or "2026-12-20" (all day)
Repeating events (piano every Tuesday) have repeat = daily | weekly | monthly | yearly and an
optional `until` date.

Phones get the calendar two ways:
- a live feed (feed()) they subscribe to over Tailscale, which also shows bills and birthdays;
- a small file per event (event_file()) sent in Telegram, tapped once to add.
"""

import calendar as _calendar
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from . import clock, db

REPEATS = ("none", "daily", "weekly", "monthly", "yearly")
DEFAULT_LENGTH = timedelta(hours=1)


# --- parsing ----------------------------------------------------------------

def parse(text):
    """'2026-12-20T15:00' -> (aware datetime, False); '2026-12-20' -> (date, True)."""
    t = (text or "").strip().replace(" ", "T")
    if len(t) == 10:
        return date.fromisoformat(t), True
    return clock.parse_local(t), False


def _norm(text):
    value, all_day = parse(text)
    return value.isoformat() if all_day else value.strftime("%Y-%m-%dT%H:%M")


# --- changes ----------------------------------------------------------------

def add(title, start, end="", who="", place="", notes="", repeat="none", until="", icon=""):
    start = _norm(start)
    end = _norm(end) if end else ""
    if end and end < start:
        raise ValueError("The event ends before it starts.")
    if until:
        until = date.fromisoformat(until.strip()[:10]).isoformat()
    repeat = repeat if repeat in REPEATS else "none"
    now = time.time()
    cur = db.execute(
        "INSERT INTO events (uid, title, start, end, who, place, notes, repeat, until, created, updated, icon) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (f"{uuid.uuid4()}@miles", title.strip(), start, end, who.strip(), place.strip(), notes.strip(),
         repeat, until, now, now, (icon or "").strip()[:30]))
    return get(cur.lastrowid)


def get(event_id):
    rows = db.query("SELECT * FROM events WHERE id = ?", (int(event_id),))
    return rows[0] if rows else None


def update(event_id, **changes):
    ev = get(event_id)
    if not ev or ev["cancelled"]:
        return None
    fields = {}
    for k in ("title", "who", "place", "notes", "icon"):
        if changes.get(k) is not None:
            fields[k] = str(changes[k]).strip()
    for k in ("start", "end"):
        if changes.get(k):
            fields[k] = _norm(changes[k])
    if changes.get("repeat") in REPEATS:
        fields["repeat"] = changes["repeat"]
    if changes.get("until") is not None:
        fields["until"] = date.fromisoformat(changes["until"][:10]).isoformat() if changes["until"] else ""
    if not fields:
        return ev
    sets = ", ".join(f"{k} = ?" for k in fields)
    db.execute(f"UPDATE events SET {sets}, seq = seq + 1, updated = ? WHERE id = ?",
               (*fields.values(), time.time(), int(event_id)))
    return get(event_id)


def cancel(event_id):
    cur = db.execute("UPDATE events SET cancelled = 1, seq = seq + 1, updated = ? WHERE id = ? AND cancelled = 0",
                     (time.time(), int(event_id)))
    return cur.rowcount > 0


# --- reading ------------------------------------------------------------------

def _step(d, repeat, first):
    if repeat == "daily":
        return d + timedelta(days=1)
    if repeat == "weekly":
        return d + timedelta(weeks=1)
    if repeat == "monthly":
        y, m = (d.year + d.month // 12, d.month % 12 + 1)
        return d.replace(year=y, month=m, day=min(first.day, _calendar.monthrange(y, m)[1]))
    if repeat == "yearly":
        y = d.year + 1
        return d.replace(year=y, day=min(first.day, _calendar.monthrange(y, first.month)[1]))
    return None


def occurrences(ev, d0, d1):
    """Dates (date objects) on which the event happens between d0 and d1, inclusive."""
    first = date.fromisoformat(ev["start"][:10])
    last = date.fromisoformat(ev["until"]) if ev.get("until") else None
    out, d = [], first
    for _ in range(2000):
        if d is None or d > d1 or (last and d > last):
            break
        if d >= d0:
            out.append(d)
        if ev["repeat"] == "none":
            break
        d = _step(d, ev["repeat"], first)
    return out


def between(d0, d1, google=True, exclude_owner=None):
    """Every occurrence from d0 to d1 as (date, event), in time order. With google=True this includes
    each family member's own Google Calendar (see gcal.py)."""
    rows = db.query("SELECT * FROM events WHERE cancelled = 0")
    out = []
    for ev in rows:
        for d in occurrences(ev, d0, d1):
            out.append((d, ev))
    if google:
        from . import gcal
        out += gcal.between(d0, d1, exclude_owner)
    out.sort(key=lambda x: (x[0], "" if len(x[1]["start"]) == 10 else x[1]["start"][11:], x[1]["id"] or 0))
    return out


def _time_label(ev):
    if len(ev["start"]) == 10:
        return "all day"
    t = datetime.fromisoformat(ev["start"]).strftime("%I:%M %p").lstrip("0")
    if ev["end"] and len(ev["end"]) > 10:
        t += "–" + datetime.fromisoformat(ev["end"]).strftime("%I:%M %p").lstrip("0")
    return t


def describe(ev, d=None, with_id=True):
    when = _time_label(ev)
    who = f" ({ev['who']})" if ev["who"] else ""
    where = f" @ {ev['place']}" if ev["place"] else ""
    rep = f" · every {_unit(ev['repeat'])}" if ev["repeat"] != "none" else ""
    num = f"#{ev['id']} " if with_id and ev.get("id") else ""
    if ev.get("source") == "google":
        rep = " · Google Calendar"
    day = f"{d.strftime('%a %b')} {d.day} " if d else ""
    return f"{num}{day}{when} — {ev['title']}{who}{where}{rep}"


def _unit(repeat):
    return {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}.get(repeat, repeat)


def agenda(d0, days):
    d1 = d0 + timedelta(days=max(days, 1) - 1)
    rows = between(d0, d1)
    if not rows:
        return ""
    out, current = [], None
    for d, ev in rows:
        if d != current:
            current = d
            label = "Today" if d == clock.now().date() else "Tomorrow" if d == clock.now().date() + timedelta(1) \
                else d.strftime("%A %b ") + str(d.day)
            out.append(f"\n{label}:")
        out.append("• " + describe(ev))
    return "\n".join(out).strip()


# --- calendar files -----------------------------------------------------------

def _esc(text):
    return (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line):
    """Lines over 75 bytes are split, continuation lines start with a space (RFC 5545)."""
    out, raw = [], line.encode("utf-8")
    while len(raw) > 75:
        cut = 75 if not out else 74
        while (raw[cut] & 0xC0) == 0x80:   # don't split a UTF-8 character
            cut -= 1
        out.append(raw[:cut].decode("utf-8"))
        raw = raw[cut:]
    out.append(raw.decode("utf-8"))
    return "\r\n ".join(out)


def _utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def vevent(ev, reminder_minutes=None):
    start, all_day = parse(ev["start"])
    lines = ["BEGIN:VEVENT", f"UID:{ev['uid']}", f"SEQUENCE:{ev['seq']}",
             f"DTSTAMP:{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(ev['updated']))}"]
    if all_day:
        end = parse(ev["end"])[0] + timedelta(days=1) if ev["end"] else start + timedelta(days=1)
        lines += [f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{end.strftime('%Y%m%d')}"]
    else:
        end = parse(ev["end"])[0] if ev["end"] and len(ev["end"]) > 10 else start + DEFAULT_LENGTH
        lines += [f"DTSTART:{_utc(start)}", f"DTEND:{_utc(end)}"]
    if ev["repeat"] != "none":
        rule = f"RRULE:FREQ={ev['repeat'].upper()}"
        if ev["until"]:
            rule += f";UNTIL={ev['until'].replace('-', '')}T235959Z"
        lines.append(rule)
    summary = ev["title"] + (f" ({ev['who']})" if ev["who"] else "")
    lines.append(f"SUMMARY:{_esc(summary)}")
    if ev["place"]:
        lines.append(f"LOCATION:{_esc(ev['place'])}")
    if ev["notes"]:
        lines.append(f"DESCRIPTION:{_esc(ev['notes'])}")
    lines.append("STATUS:CANCELLED" if ev["cancelled"] else "STATUS:CONFIRMED")
    if reminder_minutes and not ev["cancelled"]:
        lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_esc(summary)}",
                  f"TRIGGER:-PT{int(reminder_minutes)}M", "END:VALARM"]
    lines.append("END:VEVENT")
    return lines


def _all_day(uid, day, summary, description="", yearly=False):
    lines = ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}",
             f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
             f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}",
             f"SUMMARY:{_esc(summary)}", "TRANSP:TRANSPARENT"]
    if yearly:
        lines.append("RRULE:FREQ=YEARLY")
    if description:
        lines.append(f"DESCRIPTION:{_esc(description)}")
    lines.append("END:VEVENT")
    return lines


def _wrap(name, body, method=None):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DeowolfDevs//MILES//EN", "CALSCALE:GREGORIAN"]
    if method:
        lines.append(f"METHOD:{method}")
    lines += [f"X-WR-CALNAME:{_esc(name)}", "REFRESH-INTERVAL;VALUE=DURATION:PT1H", "X-PUBLISHED-TTL:PT1H"]
    lines += body + ["END:VCALENDAR"]
    return "\r\n".join(_fold(ln) for ln in lines) + "\r\n"


def event_file(ev, reminder_minutes=30):
    """One event as a tap-to-add calendar file."""
    return _wrap("Family", vevent(ev, reminder_minutes), "PUBLISH")


def _instance(d, ev):
    """One day's copy of a (Google) event, for feeds that don't carry the original rule."""
    shift = d - date.fromisoformat(ev["start"][:10])

    def move(v):
        if not v:
            return v
        return (date.fromisoformat(v[:10]) + shift).isoformat() + v[10:]
    return dict(ev, uid=f"{ev['uid']}-{d.isoformat()}", start=move(ev["start"]), end=move(ev["end"]))


def feed(name="Family", for_member=None):
    """The whole family calendar: events, bills coming due and birthdays, plus the other parent's
    Google Calendar (a phone already shows its own Google events, so those are left out)."""
    from . import bills, people
    body = []
    for ev in db.query("SELECT * FROM events WHERE cancelled = 0 OR updated > ?", (time.time() - 30 * 86400,)):
        body += vevent(ev, 30)
    today = clock.now().date()
    from . import gcal
    for d, ev in gcal.between(today - timedelta(days=30), today + timedelta(days=180), exclude_owner=for_member):
        body += vevent(_instance(d, ev))
    for b in bills.active():
        amount = f" {bills.money(b['amount'])}" if b["amount"] else ""
        note = ("Autopay" if b["autopay"] else "Pay: " + b["pay_url"]) if (b["autopay"] or b["pay_url"]) else ""
        body += _all_day(f"bill-{b['id']}-{b['due']}@miles", date.fromisoformat(b["due"]),
                         f"💵 {b['name']} due{amount}", note)
    plist, _ = people.load()
    for p in plist:
        for e in p["dates"]:
            y, mo, d = e["ymd"]
            first = date(y or 2000, mo, min(d, 28) if (mo == 2 and d == 29) else d)
            icon = "🎂" if "birth" in e["label"].lower() else "📅"
            body += _all_day(f"date-{p['file']}-{e['label']}@miles".replace(" ", "_"), first,
                             f"{icon} {p['name']}: {e['label']}", e["note"], yearly=True)
    return _wrap(name, body)
