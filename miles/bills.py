"""Household bills: what's due, reminders before the due date, and a record of what was paid.

Miles never pays anything and never holds bank logins. Each bill can carry the link to the
company's payment page; reminders and the family page show it, and someone marks it paid.
"""

import calendar as _calendar
import time
from datetime import date, timedelta

from . import clock, db

REPEATS = ("none", "weekly", "monthly", "quarterly", "yearly")


def money(x):
    return "" if x is None else f"${x:,.2f}"


def _add_months(d, n, day):
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(day, _calendar.monthrange(y, m)[1]))


def next_due(due, repeat, day_of_month=None):
    d = date.fromisoformat(due)
    day = day_of_month or d.day
    if repeat == "weekly":
        return d + timedelta(weeks=1)
    if repeat == "monthly":
        return _add_months(d, 1, day)
    if repeat == "quarterly":
        return _add_months(d, 3, day)
    if repeat == "yearly":
        return _add_months(d, 12, day)
    return None


def _clean_url(url):
    url = (url or "").strip()
    if url and not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    return url


def add(name, due, amount=None, repeat="monthly", pay_url="", autopay=False, notes=""):
    d = date.fromisoformat(due.strip()[:10])
    repeat = repeat if repeat in REPEATS else "monthly"
    cur = db.execute("INSERT INTO bills (name, amount, due, repeat, pay_url, autopay, notes, created) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (name.strip(), None if amount in (None, "") else round(float(amount), 2), d.isoformat(),
                      repeat, _clean_url(pay_url), 1 if autopay else 0, notes.strip(), time.time()))
    return get(cur.lastrowid)


def get(bill_id):
    rows = db.query("SELECT * FROM bills WHERE id = ?", (int(bill_id),))
    return rows[0] if rows else None


def find(name_or_id):
    """A bill by number or (part of) its name."""
    s = str(name_or_id).strip().lstrip("#")
    if s.isdigit():
        return get(int(s))
    rows = db.query("SELECT * FROM bills WHERE active = 1 AND lower(name) LIKE ? ORDER BY due",
                    (f"%{s.lower()}%",))
    return rows[0] if len(rows) == 1 else (rows if rows else None)


def active():
    return db.query("SELECT * FROM bills WHERE active = 1 ORDER BY due, name")


def update(bill_id, **changes):
    fields = {}
    if changes.get("name"):
        fields["name"] = changes["name"].strip()
    if changes.get("amount") not in (None, ""):
        fields["amount"] = round(float(changes["amount"]), 2)
    if changes.get("due"):
        fields["due"] = date.fromisoformat(changes["due"][:10]).isoformat()
    if changes.get("repeat") in REPEATS:
        fields["repeat"] = changes["repeat"]
    if changes.get("pay_url") is not None:
        fields["pay_url"] = _clean_url(changes["pay_url"])
    if changes.get("autopay") is not None:
        fields["autopay"] = 1 if changes["autopay"] else 0
    if changes.get("notes") is not None:
        fields["notes"] = changes["notes"].strip()
    if fields:
        db.execute(f"UPDATE bills SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?",
                   (*fields.values(), int(bill_id)))
    return get(bill_id)


def remove(bill_id):
    return db.execute("UPDATE bills SET active = 0 WHERE id = ?", (int(bill_id),)).rowcount > 0


def mark_paid(bill_id, amount=None, who="", paid_on=None):
    """Record a payment and move a repeating bill to its next due date. Returns (bill, next_due or None)."""
    b = get(bill_id)
    if not b or not b["active"]:
        return None, None
    paid_on = paid_on or clock.now().date().isoformat()
    amt = b["amount"] if amount in (None, "") else round(float(amount), 2)
    first_day = date.fromisoformat(b["due"]).day
    original = db.query("SELECT due FROM payments WHERE bill_id = ? ORDER BY id LIMIT 1", (b["id"],))
    if original:
        first_day = max(first_day, date.fromisoformat(original[0]["due"]).day)
    nxt = next_due(b["due"], b["repeat"], first_day)
    with db._lock:
        c = db.conn()
        c.execute("INSERT INTO payments (bill_id, name, amount, due, paid_on, who, ts) VALUES (?,?,?,?,?,?,?)",
                  (b["id"], b["name"], amt, b["due"], paid_on, who, time.time()))
        if nxt:
            c.execute("UPDATE bills SET due = ? WHERE id = ?", (nxt.isoformat(), b["id"]))
        else:
            c.execute("UPDATE bills SET active = 0 WHERE id = ?", (b["id"],))
        c.commit()
    return b, nxt


def paid_between(d0, d1):
    return db.query("SELECT * FROM payments WHERE paid_on BETWEEN ? AND ? ORDER BY paid_on DESC",
                    (d0.isoformat(), d1.isoformat()))


def status(b, today):
    days = (date.fromisoformat(b["due"]) - today).days
    if days < 0:
        return "overdue", f"{-days} day{'s' if days != -1 else ''} overdue"
    if days == 0:
        return "today", "due today"
    if days == 1:
        return "soon", "due tomorrow"
    if days <= 3:
        return "soon", f"due in {days} days"
    return "later", f"due in {days} days"


def describe(b, today, with_link=True):
    d = date.fromisoformat(b["due"])
    _, label = status(b, today)
    amount = f" {money(b['amount'])}" if b["amount"] else ""
    line = f"#{b['id']} {b['name']}{amount} — {label} ({d.strftime('%a %b')} {d.day})"
    if b["autopay"]:
        line += " · autopay"
    elif with_link and b["pay_url"]:
        line += f"\n   Pay: {b['pay_url']}"
    return line


def summary(today, days=31):
    rows = [b for b in active() if (date.fromisoformat(b["due"]) - today).days <= days]
    if not rows:
        return f"No bills due in the next {days} days."
    total = sum(b["amount"] or 0 for b in rows if not b["autopay"])
    out = [describe(b, today) for b in rows]
    if total:
        out.append(f"\nTo pay by hand: {money(total)}" + (" (plus autopay)" if any(b["autopay"] for b in rows) else ""))
    return "\n".join(out)


def due_notices(today, lead_days):
    """(key, bill, kind) for reminders that should go out today. kind: ahead | today | overdue."""
    out = []
    for b in active():
        days = (date.fromisoformat(b["due"]) - today).days
        if b["autopay"]:
            if days == 1:   # autopay: one heads-up so the money is in the account
                out.append((f"bill:{b['id']}:{b['due']}:auto", b, "autopay"))
            continue
        if days in lead_days:
            out.append((f"bill:{b['id']}:{b['due']}:{days}", b, "today" if days == 0 else "ahead"))
        elif days in (-1, -3, -7):
            out.append((f"bill:{b['id']}:{b['due']}:{days}", b, "overdue"))
    return out
