"""The family: who may talk to Miles, who is talking right now, and their private page links.

Members live in config.json under telegram.members:
    {"id": 123456, "name": "Mike", "role": "driver", "username": "mike_t"}
role is driver | spouse | other. The first member paired is the one who ran setup.

"Who is talking" is per thread (the conversation being answered). CLI brains run tools in
a separate `miles mcp` process, which gets the speaker through MILES_SPEAKER.
"""

import json
import os
import secrets
import threading

from . import config

ROLES = ("driver", "spouse", "roommate", "other")
_local = threading.local()


def members():
    return list(config.load()["telegram"].get("members") or [])


def member(uid):
    for m in members():
        if m["id"] == uid:
            return m
    return None


def is_member(uid):
    return uid is not None and member(uid) is not None


def by_name(name):
    """Find a member by first name, role ('driver', 'wife'…) or username."""
    n = (name or "").strip().lower().lstrip("@")
    for prefix in ("my ", "the "):
        n = n[len(prefix):] if n.startswith(prefix) else n
    aliases = {"husband": "driver", "dad": "driver", "wife": "spouse", "mom": "spouse", "partner": "spouse"}
    n_role = aliases.get(n, n)
    for m in members():
        if n in ((m.get("name") or "").lower(), (m.get("name") or "").lower().split(" ")[0],
                 (m.get("username") or "").lower()) or n_role == m.get("role"):
            return m
    return None


def add(uid, name, role="other", username=""):
    """Add someone, or update them in place (keeping their position: the first person set Miles up)."""
    entry = {"id": uid, "name": (name or "").strip()[:40] or "Family member",
             "role": role if role in ROLES else "other", "username": username or ""}
    ms = members()
    idx = next((i for i, m in enumerate(ms) if m["id"] == uid), None)
    if idx is None:
        ms.append(entry)
    else:
        ms[idx] = entry
    tg = config.load()["telegram"]
    config.update(telegram=dict(tg, members=ms))


def set_role(uid, role):
    m = member(uid)
    if m and role in ROLES:
        add(uid, m["name"], role, m.get("username", ""))


def solo():
    """Just one person, no kids: Miles is a personal assistant, not a family one."""
    return len(members()) <= 1 and not any(h["kind"] == "kid" for h in household())


def remove(uid):
    ms = [m for m in members() if m["id"] != uid]
    tg = config.load()["telegram"]
    config.update(telegram=dict(tg, members=ms))
    tokens = _tokens()
    tokens.pop(str(uid), None)
    config.set_secret("page_tokens", json.dumps(tokens))


def group_chat():
    return config.load()["telegram"].get("group_chat")


def set_group_chat(chat_id):
    tg = config.load()["telegram"]
    config.update(telegram=dict(tg, group_chat=chat_id))


# --- kids and pets ----------------------------------------------------------

def household():
    return [h for h in (config.load().get("household") or []) if h.get("name")]


def set_household(items):
    """Save the kids and pets from the setup page. Kids' birthdays also go on the reminder list."""
    from datetime import date
    from . import people
    clean = []
    for h in items[:20]:
        name = str(h.get("name") or "").strip()[:40]
        if not name:
            continue
        kind = "pet" if h.get("kind") == "pet" else "kid"
        bday = str(h.get("birthday") or "").strip()[:10]
        if bday:
            try:
                date.fromisoformat(bday)
            except ValueError:
                raise ValueError(f"{name}'s birthday doesn't look like a date.") from None
        clean.append({"name": name, "kind": kind, "birthday": bday, "details": str(h.get("details") or "").strip()[:120]})
        if bday:
            have = {(p["name"].lower(), e["label"].lower()) for p in people.load()[0] for e in p["dates"]}
            if (name.lower(), "birthday") not in have:
                people.add_date(name, "Birthday", bday)
    config.update(household=clean)
    return clean


def _age(bday):
    from datetime import date
    try:
        b = date.fromisoformat(bday)
    except ValueError:
        return None
    t = date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


def household_text():
    """'Kids: Maya (12, 7th grade at Lincoln Middle) …' for the brain."""
    kids, pets = [], []
    for h in household():
        bits = []
        age = _age(h["birthday"]) if h.get("birthday") else None
        if age is not None:
            bits.append(f"{age}" if h["kind"] == "kid" else f"{age} yrs")
        if h.get("details"):
            bits.append(h["details"])
        (kids if h["kind"] == "kid" else pets).append(h["name"] + (f" ({', '.join(bits)})" if bits else ""))
    out = []
    if kids:
        out.append("Kids: " + "; ".join(kids))
    if pets:
        out.append("Pets: " + "; ".join(pets))
    return "\n".join(out)


# --- who is talking ---------------------------------------------------------

def set_speaker(uid):
    _local.uid = uid


def speaker_id():
    uid = getattr(_local, "uid", None)
    if uid is None and os.environ.get("MILES_SPEAKER"):
        try:
            uid = int(os.environ["MILES_SPEAKER"])
        except ValueError:
            uid = None
    return uid


def speaker():
    return member(speaker_id())


def speaker_name():
    m = speaker()
    return m["name"] if m else ""


# --- private family-page links ----------------------------------------------

def _tokens():
    try:
        return json.loads(config.secret("page_tokens") or "{}")
    except ValueError:
        return {}


def page_token(uid):
    """This member's secret link token for the family page and calendar feed (made on first use)."""
    tokens = _tokens()
    if str(uid) not in tokens:
        tokens[str(uid)] = secrets.token_urlsafe(18)
        config.set_secret("page_tokens", json.dumps(tokens))
    return tokens[str(uid)]


def member_for_token(token):
    import hmac
    for uid, t in _tokens().items():
        if token and hmac.compare_digest(t, token):
            m = member(int(uid))
            if m:
                return m
    return None


def migrate_single_owner():
    """Configs from before members existed (Alfred style) had one owner_id."""
    cfg = config.load()
    tg = cfg["telegram"]
    if tg.get("owner_id") and not tg.get("members"):
        add(tg["owner_id"], cfg.get("owner_name") or "", "driver", tg.get("owner_username", ""))
