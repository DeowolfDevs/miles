"""SQLite storage: chat history, reminders, the family's calendar, bills, lists and expenses,
plus sent-notice bookkeeping and the outbox."""

import sqlite3
import threading
import time

from . import paths

_lock = threading.RLock()
_conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    who INTEGER,                 -- Telegram id of the family member this conversation is with
    role TEXT NOT NULL,          -- user | assistant
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    due REAL NOT NULL,           -- unix time of the next run
    text TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT 'remind',   -- remind: send text | run: do the task, send result
    repeat TEXT NOT NULL DEFAULT 'none',     -- none daily weekdays weekly monthly yearly
    local_time TEXT NOT NULL,    -- the wall-clock time asked for, ISO, in the family's timezone
    who INTEGER NOT NULL DEFAULT 0,          -- member's Telegram id, or 0 for everyone
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sent (
    key TEXT PRIMARY KEY,
    day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    chat INTEGER,                -- where it goes
    text TEXT NOT NULL,          -- the message, or the file's contents when filename is set
    filename TEXT,               -- set: send text as a file with this name
    caption TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_try REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL,
    title TEXT NOT NULL,
    start TEXT NOT NULL,         -- local 2026-12-20T15:00, or 2026-12-20 for all-day
    end TEXT,                    -- same form; empty = one hour (or the one day)
    who TEXT NOT NULL DEFAULT '',            -- whose event: 'Maya', 'Dad', 'Family'
    place TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    repeat TEXT NOT NULL DEFAULT 'none',     -- none daily weekly monthly yearly
    until TEXT NOT NULL DEFAULT '',          -- last date a repeating event happens, or empty
    seq INTEGER NOT NULL DEFAULT 0,          -- bumped on every change (calendar apps need it)
    created REAL NOT NULL,
    updated REAL NOT NULL,
    cancelled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS bills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    amount REAL,                 -- usual amount; empty when it changes every time
    due TEXT NOT NULL,           -- next due date, 2026-12-20
    repeat TEXT NOT NULL DEFAULT 'monthly',  -- none weekly monthly quarterly yearly
    pay_url TEXT NOT NULL DEFAULT '',
    autopay INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    amount REAL,
    due TEXT NOT NULL,
    paid_on TEXT NOT NULL,
    who TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS list_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    list TEXT NOT NULL,
    text TEXT NOT NULL,
    added_by TEXT NOT NULL DEFAULT '',
    added REAL NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    done_by TEXT NOT NULL DEFAULT '',
    done_at REAL
);
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,           -- 2026-12-18
    category TEXT NOT NULL,
    amount REAL NOT NULL,
    vendor TEXT NOT NULL DEFAULT '',
    place TEXT NOT NULL DEFAULT '',
    gallons REAL,
    notes TEXT NOT NULL DEFAULT '',
    who TEXT NOT NULL DEFAULT '',
    receipt TEXT NOT NULL DEFAULT '',        -- file name under receipts/
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner INTEGER NOT NULL,      -- Telegram id of the family member playing it
    title TEXT NOT NULL,
    premise TEXT NOT NULL,
    sheet TEXT NOT NULL DEFAULT '',          -- characters, stats, items, quests: kept current by the narrator
    summary TEXT NOT NULL DEFAULT '',        -- the story so far, older turns folded in
    summarized_upto INTEGER NOT NULL DEFAULT 0,   -- last story_turns id that's in the summary
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS story_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    story INTEGER NOT NULL,
    ts REAL NOT NULL,
    role TEXT NOT NULL,          -- user | assistant
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS story_turns_story ON story_turns (story, id);
CREATE TABLE IF NOT EXISTS per_diem (
    day TEXT NOT NULL,
    who TEXT NOT NULL,
    kind TEXT NOT NULL,          -- full | partial
    PRIMARY KEY (day, who)
);
"""

# Columns added after a table first shipped: (table, column, definition)
MIGRATIONS = [
    ("messages", "who", "INTEGER"),
    ("reminders", "who", "INTEGER NOT NULL DEFAULT 0"),
    ("outbox", "chat", "INTEGER"),
    ("outbox", "filename", "TEXT"),
    ("outbox", "caption", "TEXT"),
    ("events", "icon", "TEXT NOT NULL DEFAULT ''"),
    ("outbox", "path", "TEXT"),
]


def _migrate(c):
    for table, col, definition in MIGRATIONS:
        cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")


def conn():
    global _conn
    with _lock:
        if _conn is None:
            _conn = sqlite3.connect(str(paths.db_file()), check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.executescript(SCHEMA)
            _migrate(_conn)
            _conn.commit()
        return _conn


def reset_for_tests():
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn = None


def execute(sql, args=()):
    with _lock:
        c = conn()
        cur = c.execute(sql, args)
        c.commit()
        return cur


def query(sql, args=()):
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


# --- chat history (one conversation per family member) -----------------------

def add_message(role, text, who=None):
    execute("INSERT INTO messages (ts, who, role, text) VALUES (?, ?, ?, ?)", (time.time(), who, role, text))


def recent_messages(limit=20, who=None):
    rows = query("SELECT role, text FROM messages WHERE who IS ? ORDER BY id DESC LIMIT ?", (who, limit))
    return list(reversed(rows))


def clear_messages(who=None):
    execute("DELETE FROM messages WHERE who IS ?", (who,))


# --- key/value ------------------------------------------------------------

def get(key, default=None):
    rows = query("SELECT value FROM kv WHERE key = ?", (key,))
    return rows[0]["value"] if rows else default


def put(key, value):
    execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, None if value is None else str(value)))


# --- once-only notices ----------------------------------------------------

def already_sent(key):
    return bool(query("SELECT 1 FROM sent WHERE key = ?", (key,)))


def mark_sent(key, day):
    execute("INSERT OR IGNORE INTO sent (key, day) VALUES (?, ?)", (key, day))
    execute("DELETE FROM sent WHERE day < date(?, '-60 days')", (day,))


# --- outbox: messages Miles sends on his own, retried until delivered --------
#
# `to` says who gets a message:
#   None / 0 / "all"  every family member, each in their own chat
#   "family"          the family group chat if there is one, otherwise everyone
#   an int            that one chat

def targets(to):
    from . import family
    if to in (None, 0, "all"):
        return [m["id"] for m in family.members()]
    if to == "family":
        group = family.group_chat()
        return [group] if group else [m["id"] for m in family.members()]
    return [int(to)]


def _enqueue(c, text, to=None, filename=None, caption=None, path=None):
    now = time.time()
    for chat in targets(to):
        c.execute("INSERT INTO outbox (created, chat, text, filename, caption, path) VALUES (?, ?, ?, ?, ?, ?)",
                  (now, chat, text, filename, caption, path))


def enqueue(text, to=None, filename=None, caption=None, path=None):
    """path: send that file from disk (e.g. a document from Paperless) instead of text."""
    with _lock:
        c = conn()
        _enqueue(c, text, to, filename, caption, path)
        c.commit()


def outbox_due(now):
    return query("SELECT * FROM outbox WHERE next_try <= ? ORDER BY id", (now,))


def outbox_retry(msg_id, next_try):
    execute("UPDATE outbox SET attempts = attempts + 1, next_try = ? WHERE id = ?", (next_try, msg_id))


def outbox_done(msg_id):
    execute("DELETE FROM outbox WHERE id = ?", (msg_id,))


def fire_reminder(rem_id, active, due, text, to=None):
    """Queue a reminder's message and advance the reminder, as one step."""
    with _lock:
        c = conn()
        if text:
            _enqueue(c, text, to)
        c.execute("UPDATE reminders SET active = ?, due = ? WHERE id = ?", (active, due, rem_id))
        c.commit()


def mark_and_enqueue(keys, day, text, to=None):
    """Record once-only notices as sent and queue their message, as one step."""
    keys = [keys] if isinstance(keys, str) else keys
    with _lock:
        c = conn()
        for k in keys:
            c.execute("INSERT OR IGNORE INTO sent (key, day) VALUES (?, ?)", (k, day))
        if text:
            _enqueue(c, text, to)
        c.commit()
