"""How Miles learns and grows with the family.

Day to day, when someone tells Miles something lasting (a preference, a routine, a correction), he writes it
into the right note with the `remember` or `correct_note` tools, and it's added to this week's "learned" list.

Once a week:
- Sunday afternoon, a review: Miles rereads the week's conversations and his own log, adds lasting facts he
  missed, fixes outdated ones and notices patterns ("Logan has practice every Tue/Thu").
- Sunday evening, the recap: a short "here's what I learned this week" message, so anyone can say "that's wrong".
  Things someone said were just for them go only to that person.
"""

import json
import time

from . import clock, db, family

KEY = "learned"
REVIEW_HOUR, RECAP_HOUR = "17:00", "18:00"


def _items():
    try:
        return json.loads(db.get(KEY) or "[]")
    except ValueError:
        return []


def note(text, where="", private_for=""):
    """Record one thing learned this week (shown in the Sunday recap)."""
    items = _items()
    items.append({"ts": time.time(), "who": family.speaker_name(), "text": text.strip()[:240], "where": where,
                  "private": private_for})
    db.put(KEY, json.dumps(items[-200:]))


def recap():
    """(shared text or '', {member name: private text}) and clears the list."""
    items = _items()
    db.put(KEY, "[]")
    shared = [i for i in items if not i.get("private")]
    private = {}
    for i in items:
        if i.get("private"):
            private.setdefault(i["private"], []).append(i)

    def lines(rows):
        return "\n".join(f"• {r['text']}" + (f"  ({r['who']})" if r.get("who") else "") for r in rows)
    shared_text = ("🧠 What I learned this week:\n" + lines(shared)
                   + "\n\nAnything wrong or out of date? Just tell me and I'll fix it.") if shared else ""
    private_texts = {who: "🔒 Just for you, I also noted:\n" + lines(rows) for who, rows in private.items()}
    return shared_text, private_texts


def pending():
    return _items()


REVIEW_PROMPT = """Weekly review (no one is waiting for a reply). Go over the past week below and improve your notes:
1. Lasting facts, preferences and routines that came up but aren't in your notes yet: save them with `remember`
   (in the right note and folder). Skip small talk and one-off plans.
2. Anything in your notes that the week shows is outdated or wrong: fix it with `correct_note`.
3. Patterns worth suggesting (a practice that's clearly weekly, a bill that keeps coming): record each as a
   `remember` with the text starting "Suggestion:" in the note "Suggestions". Don't create events or bills yourself.
Things someone said were just for them stay private (private=true). Only use the note tools. Reply with one line
saying how many notes you changed.

This week's conversations (family members' own words):
{messages}

What you did this week (your log):
{log}"""


def week_messages(days=7):
    since = time.time() - days * 86400
    rows = db.query("SELECT ts, who, role, text FROM messages WHERE ts >= ? AND role = 'user' ORDER BY ts", (since,))
    out = []
    for r in rows:
        m = family.member(r["who"])
        out.append(f"{(m or {}).get('name', 'Someone')}: {r['text'][:500]}")
    return "\n".join(out[-150:])


def review_prompt():
    from . import notes
    return REVIEW_PROMPT.format(messages=week_messages() or "(no conversations)",
                                log=(notes.recent_log(7) or "(nothing logged)")[-8000:])


def week_key(now=None):
    now = now or clock.now()
    y, w, _ = now.isocalendar()
    return f"{y}-W{w:02d}"


def due(now, what):
    """Is the Sunday review/recap due now (and not done yet this week)?"""
    if now.weekday() != 6:
        return False
    at = REVIEW_HOUR if what == "review" else RECAP_HOUR
    return now.strftime("%H:%M") >= at and not db.already_sent(f"{what}:{week_key(now)}")
