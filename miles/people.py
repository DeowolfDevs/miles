"""Birthdays, anniversaries and gift ideas, read from notes/People/*.md.

    ## Dates
    - Birthday: 1974-03-14            (year optional: 03-14, March 14, 3/14)
    - Wedding anniversary: 2001-06-02 — with Dana

    ## Gift ideas
    - Vinyl of Rumours (mentioned 2026-10-19)
"""

import re
from datetime import date

from . import notes, paths

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(text):
    """Return (year or None, month, day) or None."""
    t = text.strip().lower().replace(",", " ").replace("*", "")
    if m := re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})\b", t):
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
    elif m := re.match(r"^(?:--)?(\d{1,2})-(\d{1,2})\b", t):
        y, mo, d = None, int(m[1]), int(m[2])
    elif m := re.match(r"^(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b", t):
        y, mo, d = (int(m[3]) if m[3] else None), int(m[1]), int(m[2])
    elif m := re.match(r"^([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+(\d{4}))?\b", t):
        if m[1] not in MONTHS:
            return None
        y, mo, d = (int(m[3]) if m[3] else None), MONTHS[m[1]], int(m[2])
    else:
        return None
    try:
        date(2000, mo, d)  # a leap year, so Feb 29 passes
    except ValueError:
        return None
    return y, mo, d


def _sections(text):
    out, cur = {}, None
    for line in text.splitlines():
        if h := re.match(r"^##\s+(.+?)\s*$", line):
            cur = h[1].strip().lower()
            out.setdefault(cur, [])
        elif line.startswith("#"):
            cur = None
        elif cur is not None and (b := re.match(r"^\s*[-*]\s+(.+)$", line)):
            out[cur].append(b[1].strip())
    return out


def load():
    people, problems = [], []
    folder = paths.notes_dir() / "People"
    for p in sorted(folder.glob("*.md")):
        text = p.read_text(encoding="utf-8", errors="replace")
        title = re.search(r"^#\s+(.+)$", text, re.M)
        name = title[1].strip() if title else p.stem.replace("-", " ")
        secs = _sections(text)
        dates = []
        for item in secs.get("dates", []):
            label, sep, rest = item.partition(":")
            parsed = parse_date(rest) if sep else None
            if not parsed:
                problems.append(f"{p.name}: {item}")
                continue
            parts = re.split(r"\s+[—–-]\s+", rest.strip(), maxsplit=1)
            dates.append({"label": label.strip().strip("*"), "ymd": parsed,
                          "note": parts[1].strip() if len(parts) > 1 else ""})
        people.append({"name": name, "file": p.name, "dates": dates, "gifts": secs.get("gift ideas", [])})
    return people, problems


def next_occurrence(mo, d, today):
    for y in (today.year, today.year + 1):
        try:
            when = date(y, mo, d)
        except ValueError:  # Feb 29 outside a leap year
            when = date(y, 2, 28)
        if when >= today:
            return when
    return None


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _icon(label):
    l = label.lower()
    return "🎂" if "birth" in l else "💍" if ("anniv" in l or "wedding" in l) else "📅"


def upcoming(today, days):
    people, _ = load()
    rows = []
    for p in people:
        for e in p["dates"]:
            y, mo, d = e["ymd"]
            when = next_occurrence(mo, d, today)
            if when and (when - today).days <= days:
                rows.append({"person": p, "entry": e, "when": when, "in": (when - today).days,
                             "years": (when.year - y) if y else None})
    rows.sort(key=lambda r: (r["when"], r["person"]["name"]))
    return rows


def describe(r, with_gifts=False):
    p, e = r["person"], r["entry"]
    label = e["label"]
    if p["name"].split()[0].lower() in label.lower() or "'s" in label or len(label.split()) > 2:
        what = label[0].upper() + label[1:]
    else:
        what = f"{p['name']}'s {label.lower()}"
    if r["years"]:
        what += f" (turns {r['years']})" if "birth" in label.lower() else f" ({_ordinal(r['years'])})"
    when = "TODAY" if r["in"] == 0 else "tomorrow" if r["in"] == 1 else f"in {r['in']} days"
    line = f"{_icon(label)} {what} — {when}, {r['when'].strftime('%a %b')} {r['when'].day}"
    if e["note"]:
        line += f"\n   {e['note']}"
    if with_gifts and p["gifts"]:
        line += "\n   Gift ideas: " + "; ".join(p["gifts"][:5])
    return line


def add_date(name, label, date_text):
    if not parse_date(date_text):
        raise ValueError(f"I couldn't read '{date_text}' as a date. Use 1974-03-14, 03-14 or March 14.")
    p = notes.person_path(name)
    notes.add_to_section(p, "Dates", f"{label.strip().capitalize()}: {date_text.strip()}")
    return p


def add_gift_idea(name, idea, today):
    p = notes.person_path(name)
    notes.add_to_section(p, "Gift ideas", f"{idea.strip()} (noted {today.isoformat()})")
    return p
