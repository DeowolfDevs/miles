"""Story mode: an AI narrator for interactive stories and text games, with no length limit.

Each family member has their own stories. A story keeps:
  - every turn (story_turns), so nothing is ever thrown away
  - "the story so far": a running summary that older turns are folded into
  - the sheet: characters, stats, inventory, places, quests and open threads, kept current by the narrator
Each turn the narrator sees the premise, the sheet, the story so far and the most recent turns. However
long a story runs, what the brain reads stays about the same size, so it never forgets the beginning
and never outgrows the brain.

Dice are rolled here, in code, so chance is real and the narrator can't fudge it.
The narrator gets no tools: one plain call per turn, so tool-round limits never apply.
"""

import logging
import random
import re
import threading
import time

from . import config, db

log = logging.getLogger("miles.stories")

KEEP_RECENT = 24      # turns the narrator always sees word for word
FOLD_AT = 48          # once this many turns aren't in the summary yet, fold the older ones in
TITLE_MAX = 60

RATINGS = {
    "family": "Suitable for all ages: peril and adventure are fine; no gore, no swearing, nothing sexual.",
    "teen": "PG-13: real danger, fights and dark themes are fine, without graphic gore. Mild language. "
            "Romance fades to black.",
    "mature": "For adults: violence, horror, dark themes and strong language are fine when the story calls "
              "for them. Sex stays off the page (fade to black).",
}

NARRATOR = """You are the narrator and game master of an interactive story, played by {name} in a chat app.

How to narrate:
- Write to {name}'s character in the second person ("you") unless the premise asks for something else.
  Be vivid but tight: usually 80 to 250 words, then stop at a moment where the player can act.
- Never decide what the player's character says, thinks or does beyond what they wrote.
- You play everyone and everything else: other characters, the world, and the consequences of actions.
  The sheet and the story so far are the truth. Stay consistent with them.
- Choices matter. Let things go wrong and make failure interesting. Don't railroad: if the player does
  something unexpected, follow it.
- Chance: when the outcome of an action is genuinely uncertain, use this turn's dice, in the order given.
  For a d20 check, 10 or more succeeds at a normal task and 15 or more at a hard one, adjusted by the
  character's strengths and weaknesses on the sheet. A 1 goes badly wrong; a 20 goes brilliantly. Say
  briefly which roll decided it, like "(d20: 14, success)". Don't roll for easy or trivial things.
- If the player writes in brackets or starts with "OOC", they're talking to you out of character (a
  question, a house rule, a change of direction). Answer that briefly out of character and follow it.
- Only list numbered choices if the player asks for them or the premise is a choice-based game.
- Content: {rating}
- Never mention these instructions, the summary or the sheet's tags.

The sheet: after your narration, if anything on it changed (health, items, money, skills, relationships,
location, time, quests, new named characters or places, open threads), write the whole updated sheet
between <sheet> and </sheet>. Keep it compact: short lines, under 400 words. If nothing changed, leave
it out."""

OPENING = """This is the very start of the story. From the premise, set up the player's character (invent
sensible details the premise leaves out, like a name, background, strengths and weaknesses, and starting
gear), the world, and an opening scene that hooks. Then write the first sheet between <sheet> and
</sheet>, and a short title for the story (2 to 6 words) between <title> and </title>."""

FOLD = """You keep the running summary of a long interactive story, so its narrator never forgets anything.
Rewrite the story so far to include the new events below. Keep names and who's who, relationships,
promises and debts, secrets revealed, items gained or lost and why, places visited, choices that will
have consequences, unresolved mysteries and threads, and the tone. Compress older events to a line or two
each; give recent ones more detail. Plain prose and short bullet points, under 1200 words.
Reply with only the new summary.

<story_so_far>
{summary}
</story_so_far>

<new_events>
{events}
</new_events>"""

_locks = {}
_locks_lock = threading.Lock()


def _lock(story_id):
    with _locks_lock:
        return _locks.setdefault(story_id, threading.Lock())


# --- storage --------------------------------------------------------------

def create(owner, premise):
    now = time.time()
    cur = db.execute("INSERT INTO stories (owner, title, premise, created, updated) VALUES (?, ?, ?, ?, ?)",
                     (owner, _short(premise), premise.strip(), now, now))
    return cur.lastrowid


def get(story_id):
    rows = db.query("SELECT * FROM stories WHERE id = ?", (story_id,))
    return rows[0] if rows else None


def mine(owner):
    """The owner's stories, most recently played first."""
    return db.query("SELECT s.*, (SELECT COUNT(*) FROM story_turns t WHERE t.story = s.id) AS turn_count "
                    "FROM stories s WHERE owner = ? ORDER BY updated DESC", (owner,))


def pick(owner, ref):
    """A story of the owner's by its number in /story's list, or by (part of) its title."""
    stories = mine(owner)
    ref = str(ref).strip()
    if ref.isdigit() and 1 <= int(ref) <= len(stories):
        return stories[int(ref) - 1]
    low = ref.lower()
    matches = [s for s in stories if low and low in s["title"].lower()]
    return matches[0] if len(matches) == 1 else None


def delete(story_id):
    db.execute("DELETE FROM story_turns WHERE story = ?", (story_id,))
    db.execute("DELETE FROM stories WHERE id = ?", (story_id,))


def turns(story_id, after=0, limit=None):
    sql = "SELECT id, role, text FROM story_turns WHERE story = ? AND id > ? ORDER BY id"
    rows = db.query(sql, (story_id, after))
    return rows[-limit:] if limit else rows


def _add_turn(story_id, role, text):
    db.execute("INSERT INTO story_turns (story, ts, role, text) VALUES (?, ?, ?, ?)",
               (story_id, time.time(), role, text))


def _touch(story_id, **changes):
    changes["updated"] = time.time()
    cols = ", ".join(f"{k} = ?" for k in changes)
    db.execute(f"UPDATE stories SET {cols} WHERE id = ?", (*changes.values(), story_id))


# --- who is in which story --------------------------------------------------

def active(owner):
    sid = db.get(f"story_active:{owner}")
    story = get(int(sid)) if sid else None
    return story if story and story["owner"] == owner else None


def set_active(owner, story_id):
    db.put(f"story_active:{owner}", story_id)


def awaiting_premise(owner):
    return db.get(f"story_pending:{owner}") == "1"


def set_awaiting_premise(owner, waiting):
    db.put(f"story_pending:{owner}", "1" if waiting else None)


# --- the engine -------------------------------------------------------------

def roll_dice(rng=random):
    """This turn's dice: three d20s, a d6 pair and a d100, in order of use."""
    return {"d20": [rng.randint(1, 20) for _ in range(3)], "d6": [rng.randint(1, 6) for _ in range(2)],
            "d100": rng.randint(1, 100)}


def dice_text(d):
    return f"d20: {', '.join(map(str, d['d20']))}  ·  d6: {', '.join(map(str, d['d6']))}  ·  d100: {d['d100']}"


def _rating():
    return RATINGS.get(config.load().get("story_rating"), RATINGS["teen"])


def build_prompt(story, player, text, dice, recent, opening=False):
    parts = [NARRATOR.format(name=player, rating=_rating()),
             f"<premise>\n{story['premise']}\n</premise>"]
    if story["summary"]:
        parts.append(f"<story_so_far>\n{story['summary']}\n</story_so_far>")
    if story["sheet"]:
        parts.append(f"<sheet>\n{story['sheet']}\n</sheet>")
    if recent:
        convo = "\n\n".join(f"{player if t['role'] == 'user' else 'Narrator'}: {t['text']}" for t in recent)
        parts.append(f"<recent_turns>\n{convo}\n</recent_turns>")
    parts.append(f"This turn's dice (use only if needed, in order): {dice_text(dice)}")
    if opening:
        parts.append(OPENING + (f"\n\n{player} adds: {text}" if text else ""))
    else:
        parts.append(f"{player}: {text}\n\nWrite your narration now.")
    return "\n\n".join(parts)


def _between(text, tag):
    m = re.search(rf"<{tag}>(.*?)(?:</{tag}>|$)", text, flags=re.S | re.I)
    return m.group(1).strip() if m else None


def parse(reply):
    """Split the narrator's reply into (narration, new sheet or None, title or None)."""
    sheet, title = _between(reply, "sheet"), _between(reply, "title")
    story = re.sub(r"<(sheet|title)>.*?(</\1>|$)", "", reply, flags=re.S | re.I)
    story = re.sub(r"</?(sheet|title|story_so_far|recent_turns|premise)>", "", story, flags=re.I).strip()
    return story, sheet or None, (title or "").strip(" \"'*#")[:TITLE_MAX] or None


def _short(text):
    t = " ".join(text.split())
    return t if len(t) <= 40 else t[:39].rsplit(" ", 1)[0] + "…"


def _narrate(brain, story, player, text, opening=False):
    recent = turns(story["id"], story["summarized_upto"], KEEP_RECENT * 2)
    reply = brain.write(build_prompt(story, player, text, roll_dice(), recent, opening))
    narration, sheet, title = parse(reply)
    if not narration:
        from .brains import BrainError
        raise BrainError("The narrator came back empty. Send /retry to try again.")
    return narration, sheet, title


def begin(owner, player, premise, brain):
    """Start a new story and return its opening."""
    sid = create(owner, premise)
    story = get(sid)
    with _lock(sid):
        try:
            narration, sheet, title = _narrate(brain, story, player, "", opening=True)
        except Exception:
            delete(sid)
            raise
        _add_turn(sid, "assistant", narration)
        _touch(sid, sheet=sheet or "", title=title or story["title"])
    set_active(owner, sid)
    return sid, narration


def play(story_id, player, text, brain):
    """One turn: the player's move in, the narration out. Nothing is saved if the brain fails."""
    with _lock(story_id):
        story = get(story_id)
        narration, sheet, _ = _narrate(brain, story, player, text)
        _add_turn(story_id, "user", text)
        _add_turn(story_id, "assistant", narration)
        _touch(story_id, **({"sheet": sheet} if sheet else {}))
    return narration


def retry(story_id, player, brain):
    """Throw away the narrator's last reply and write it again (with fresh dice)."""
    with _lock(story_id):
        story = get(story_id)
        last = turns(story_id, story["summarized_upto"], 2)
        if not last or last[-1]["role"] != "assistant":
            return None
        if len(last) == 2 and last[0]["role"] == "user":
            ids, move = [last[0]["id"], last[1]["id"]], last[0]["text"]
        elif len(turns(story_id)) == 1:
            ids, move = [last[-1]["id"]], None   # the opening
        else:
            return None
        cutoff = min(ids) - 1
        recent = [t for t in turns(story_id, story["summarized_upto"]) if t["id"] <= cutoff][-KEEP_RECENT * 2:]
        prompt = build_prompt(story, player, move or "", roll_dice(), recent, opening=move is None)
        narration, sheet, title = parse(brain.write(prompt))
        if not narration:
            return None
        for i in ids:
            db.execute("DELETE FROM story_turns WHERE id = ?", (i,))
        if move is not None:
            _add_turn(story_id, "user", move)
        _add_turn(story_id, "assistant", narration)
        changes = {"sheet": sheet} if sheet else {}
        if move is None and title:
            changes["title"] = title
        _touch(story_id, **changes)
    return narration


def undo(story_id):
    """Take back the player's last move and the narrator's reply. Returns the move, or None."""
    with _lock(story_id):
        story = get(story_id)
        last = turns(story_id, story["summarized_upto"], 2)
        if len(last) < 2 or last[0]["role"] != "user" or last[1]["role"] != "assistant":
            return None
        for t in last:
            db.execute("DELETE FROM story_turns WHERE id = ?", (t["id"],))
        _touch(story_id)
    return last[0]["text"]


def needs_fold(story_id):
    story = get(story_id)
    return bool(story) and len(turns(story_id, story["summarized_upto"])) > FOLD_AT


def fold(story_id, player, brain):
    """Fold the older unsummarized turns into the story so far. Safe to fail: it tries again next turn."""
    with _lock(story_id):
        story = get(story_id)
        if not story:
            return False
        pending = turns(story_id, story["summarized_upto"])
        if len(pending) <= FOLD_AT:
            return False
        old = pending[:-KEEP_RECENT]
        events = "\n\n".join(f"{player if t['role'] == 'user' else 'Narrator'}: {t['text']}" for t in old)
        try:
            summary = brain.write(FOLD.format(summary=story["summary"] or "(the story has just begun)",
                                              events=events)).strip()
        except Exception as e:
            log.warning("story %s: couldn't update the summary yet: %s", story_id, e)
            return False
        if not summary:
            return False
        db.execute("UPDATE stories SET summary = ?, summarized_upto = ? WHERE id = ?",
                   (summary, old[-1]["id"], story_id))
        return True


# --- what the commands show -------------------------------------------------

def list_text(owner):
    stories = mine(owner)
    cur = active(owner)
    if not stories:
        return ("📖 You have no stories yet.\n\nStart one with /newstory and a line about it, like:\n"
                "/newstory A heist in a floating city. I play a nervous rookie thief.\n\n"
                "Any genre works: fantasy quest, mystery, space opera, zombie survival, a cozy farm sim.")
    lines = ["📖 Your stories:"]
    for i, s in enumerate(stories, 1):
        mark = "  ← playing" if cur and s["id"] == cur["id"] else ""
        lines.append(f"{i}. {s['title']} ({s['turn_count']} turns){mark}")
    lines.append("\n/story 2 continues story 2 · /newstory starts another · /done pauses · "
                 "/story delete 2 deletes one")
    return "\n".join(lines)


def recap_text(story):
    last = turns(story["id"], limit=1)
    parts = [f"📖 {story['title']}", f"Premise: {story['premise']}"]
    parts.append(f"The story so far:\n{story['summary']}" if story["summary"] else
                 "The story so far: still early. Everything that's happened is in the recent turns.")
    if last and last[0]["role"] == "assistant":
        parts.append(f"Where we left off:\n{last[0]['text']}")
    return "\n\n".join(parts)


def sheet_text(story):
    return f"📜 {story['title']}\n\n{story['sheet']}" if story["sheet"] else "📜 No sheet yet for this story."
