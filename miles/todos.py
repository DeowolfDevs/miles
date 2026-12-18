"""The household to-do list and kids' chores.

To-dos come from four places:
- typed on the family page or asked for in Telegram ("add renew Biscuit's tags to the to-do list")
- emails Miles reads ("Approve Maya's field trip slip"), source = email
- bills due in the next week (not stored: worked out from the bill list, ticking one marks it paid)
- chores: repeating to-dos for a kid (daily or weekly) that reset each day/week

`who` is a family member's or kid's name, or empty for "anyone".
"""

import time
from datetime import date, timedelta

from . import bills, clock, db

SCHEMA = """CREATE TABLE IF NOT EXISTS todos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    who TEXT NOT NULL DEFAULT '',
    due TEXT NOT NULL DEFAULT '',            -- 2026-12-20, or empty
    repeat TEXT NOT NULL DEFAULT 'none',     -- none | daily | weekly (chores)
    source TEXT NOT NULL DEFAULT 'manual',   -- manual | email
    done INTEGER NOT NULL DEFAULT 0,         -- one-off to-dos
    done_on TEXT NOT NULL DEFAULT '',        -- chores: the day last done
    done_by TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    removed INTEGER NOT NULL DEFAULT 0
)"""

REPEATS = ("none", "daily", "weekly")


def _table():
    db.execute(SCHEMA)


def add(text, who="", due="", repeat="none", source="manual"):
    _table()
    text = text.strip()[:200]
    if not text:
        raise ValueError("A to-do needs some words.")
    if due:
        due = date.fromisoformat(due.strip()[:10]).isoformat()
    repeat = repeat if repeat in REPEATS else "none"
    have = db.query("SELECT id FROM todos WHERE lower(text) = ? AND done = 0 AND removed = 0", (text.lower(),))
    if have:
        return get(have[0]["id"])
    cur = db.execute("INSERT INTO todos (text, who, due, repeat, source, created) VALUES (?,?,?,?,?,?)",
                     (text, who.strip()[:40], due, repeat, source, time.time()))
    return get(cur.lastrowid)


def get(todo_id):
    _table()
    rows = db.query("SELECT * FROM todos WHERE id = ?", (int(todo_id),))
    return rows[0] if rows else None


def _period_start(repeat, today):
    return today if repeat == "daily" else today - timedelta(days=today.weekday())


def is_done(t, today=None):
    today = today or clock.now().date()
    if t["repeat"] == "none":
        return bool(t["done"])
    return bool(t["done_on"]) and date.fromisoformat(t["done_on"]) >= _period_start(t["repeat"], today)


def set_done(todo_id, done=True, who=""):
    t = get(todo_id)
    if not t:
        return None
    today = clock.now().date().isoformat()
    if t["repeat"] == "none":
        db.execute("UPDATE todos SET done = ?, done_by = ? WHERE id = ?", (1 if done else 0, who if done else "", t["id"]))
    else:
        db.execute("UPDATE todos SET done_on = ?, done_by = ? WHERE id = ?", (today if done else "", who if done else "", t["id"]))
    return get(todo_id)


def remove(todo_id):
    _table()
    return db.execute("UPDATE todos SET removed = 1 WHERE id = ?", (int(todo_id),)).rowcount > 0


def find(text):
    _table()
    s = str(text).strip().lstrip("#")
    if s.isdigit():
        return get(int(s))
    rows = db.query("SELECT * FROM todos WHERE removed = 0 AND lower(text) LIKE ? ORDER BY done, id",
                    (f"%{s.lower()}%",))
    return rows[0] if rows else None


def current(today=None, include_bills=True):
    """Everything on the list now: open to-dos, chores, to-dos done in the last two days, and bills due soon."""
    _table()
    today = today or clock.now().date()
    out = []
    for t in db.query("SELECT * FROM todos WHERE removed = 0 ORDER BY id"):
        if t["repeat"] == "none" and t["done"] and not _recent_done(t["id"]):
            continue      # ticked one-offs stay visible for two days, then drop off
        out.append(dict(t, done=is_done(t, today), kind="chore" if t["repeat"] != "none" else "todo"))
    if include_bills:
        for b in bills.active():
            days = (date.fromisoformat(b["due"]) - today).days
            if days <= 7 and not b["autopay"]:
                amount = f" ({bills.money(b['amount'])})" if b["amount"] else ""
                out.append({"id": f"bill-{b['id']}", "bill_id": b["id"], "text": f"Pay {b['name']}{amount}",
                            "who": "", "due": b["due"], "repeat": "none", "source": "bill", "done": False,
                            "kind": "bill", "pay_url": b["pay_url"]})
    out.sort(key=lambda t: (t["done"], t["due"] or "9999", t["kind"] != "bill", str(t["id"])))
    return out


def _recent_done(todo_id):
    key = f"todo_done:{todo_id}"
    ts = db.get(key)
    return bool(ts) and time.time() - float(ts) < 2 * 86400


def mark(todo_id, done, who=""):
    """Tick or untick (remembers when, so ticked items stay visible for a couple of days)."""
    t = set_done(todo_id, done, who)
    if t and done:
        db.put(f"todo_done:{todo_id}", time.time())
    return t


def describe(t, today=None):
    today = today or clock.now().date()
    box = "☑" if t["done"] else "☐"
    who = f" — {t['who']}" if t.get("who") else ""
    due = ""
    if t.get("due"):
        d = date.fromisoformat(t["due"])
        n = (d - today).days
        due = " (overdue)" if n < 0 and not t["done"] else " (today)" if n == 0 else " (tomorrow)" if n == 1 \
            else f" ({d.strftime('%a %b')} {d.day})"
    rep = f" · every {'day' if t['repeat'] == 'daily' else 'week'}" if t.get("repeat") not in (None, "none") else ""
    num = f"#{t['id']} " if isinstance(t["id"], int) else ""
    return f"{box} {num}{t['text']}{who}{due}{rep}"
