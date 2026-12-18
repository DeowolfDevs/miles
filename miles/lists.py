"""Shared lists (groceries, errands, Costco…). Anyone in the family can add or check things off."""

import time

from . import db

DEFAULT = "Groceries"


def _name(list_name):
    n = (list_name or DEFAULT).strip()
    for existing in names(include_empty=True):
        if existing.lower() == n.lower():
            return existing
    return n[:1].upper() + n[1:]


def names(include_empty=False):
    sql = "SELECT DISTINCT list FROM list_items" + ("" if include_empty else " WHERE done = 0") + " ORDER BY list"
    return [r["list"] for r in db.query(sql)]


def add(list_name, items, who=""):
    name = _name(list_name)
    have = {r["text"].lower() for r in items_on(name)}
    added = []
    for it in items:
        it = str(it).strip()
        if it and it.lower() not in have:
            db.execute("INSERT INTO list_items (list, text, added_by, added) VALUES (?,?,?,?)",
                       (name, it, who, time.time()))
            have.add(it.lower())
            added.append(it)
    return name, added


def items_on(list_name, done=False):
    return db.query("SELECT * FROM list_items WHERE list = ? AND done = ? ORDER BY id",
                    (_name(list_name), 1 if done else 0))


def check_off(list_name, items, who=""):
    """Tick items off by (part of) their text, or 'all'. Returns the texts ticked."""
    name = _name(list_name)
    open_items = items_on(name)
    done = []
    wanted = [str(i).strip().lower() for i in items if str(i).strip()]
    for row in open_items:
        t = row["text"].lower()
        if "all" in wanted or any(w == t or w in t for w in wanted):
            set_done(row["id"], True, who)
            done.append(row["text"])
    return name, done


def set_done(item_id, done=True, who=""):
    db.execute("UPDATE list_items SET done = ?, done_by = ?, done_at = ? WHERE id = ?",
               (1 if done else 0, who if done else "", time.time() if done else None, int(item_id)))


def remove(item_id):
    db.execute("DELETE FROM list_items WHERE id = ?", (int(item_id),))


def clear_done(list_name=None):
    if list_name:
        db.execute("DELETE FROM list_items WHERE done = 1 AND list = ?", (_name(list_name),))
    else:
        db.execute("DELETE FROM list_items WHERE done = 1")


def show(list_name=None):
    lists = [_name(list_name)] if list_name else names()
    if not lists:
        return "All lists are empty."
    out = []
    for name in lists:
        rows = items_on(name)
        out.append(f"🛒 {name}" + ("" if rows else " — empty"))
        out += [f"  ☐ {r['text']}" + (f"  ({r['added_by']})" if r["added_by"] else "") for r in rows]
    return "\n".join(out)
