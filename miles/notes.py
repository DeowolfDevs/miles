"""Miles's memory: plain Markdown notes the family can open and edit too (Obsidian-ready).

    notes/About-Us.md               lasting facts about the household (always shown to the brain)
    notes/How-Miles-Behaves.md      the family's own rules for Miles (always shown, and followed)
    notes/People/<Name>.md          one note per person: facts, "## Dates", "## Gift ideas"
    notes/Home/ Vehicles/ Health/ Money/ School/ Routines/ Recipes/ Road/   topic notes
    notes/Log/<YYYY-MM-DD>.md       what Miles did each day (written automatically)
    notes/Private/<Name>/<Title>.md things someone said were "just for me": only shown to that person

Notes link to each other with [[wikilinks]]. Miles reads them fresh every time, so edits by hand count.
"""

import re
import time
from datetime import datetime

from . import paths

ABOUT_ME = "About-Us"
RULES = "How-Miles-Behaves"
FOLDERS = ("People", "Home", "Vehicles", "Health", "Money", "School", "Routines", "Recipes", "Road")
PRIVATE = "Private"
LOG = "Log"

RULES_TEMPLATE = """# How Miles Behaves

Write rules for Miles here, in plain words. He reads this note before every reply and follows it.
Delete the examples you don't want.

- Keep messages short; we read them on our phones.
- Don't send messages between 9pm and 6am unless it's urgent.
"""

FOLDER_README = {
    "Home": "The house: Wi-Fi, appliances and warranties, filter sizes, contractors, utilities.",
    "Vehicles": "The truck and cars: maintenance, tires, registration, insurance.",
    "Health": "Doctors, medications, allergies, insurance details.",
    "Money": "Accounts (no passwords!), budgets, how bills are paid.",
    "School": "Schools, teachers, schedules, supplies.",
    "Routines": "How the household runs: weekly rhythms, chores, who does what.",
    "Recipes": "Family recipes and favorites.",
    "Road": "Trucking: routes, favorite stops, company contacts, dispatch notes.",
}


def slug(title: str) -> str:
    t = re.sub(r"[^\w\s'.-]", "", title, flags=re.UNICODE).strip()
    t = re.sub(r"\s+", "-", t)
    t = t.strip(".-")[:80]
    return t or "Untitled"


def private_folder(owner_name):
    return f"{PRIVATE}/{slug(owner_name)}"


def _path(title, folder=None):
    base = paths.notes_dir() / folder if folder else paths.notes_dir()
    return base / (slug(title) + ".md")


def read(title, folder=None):
    p = _path(title, folder)
    if not p.exists():
        return None
    return p.read_text(encoding="utf-8")


def write(title, content, folder=None, mode="append"):
    p = _path(title, folder)
    p.parent.mkdir(parents=True, exist_ok=True)
    content = content.strip()
    if mode == "replace" or not p.exists():
        body = content if content.startswith("# ") else f"# {title.strip()}\n\n{content}"
        p.write_text(body + "\n", encoding="utf-8")
    else:
        with p.open("a", encoding="utf-8") as f:
            f.write(f"\n{content}\n")
    return p


def edit(title, find, replace, folder=None):
    """Change text inside a note (corrections). Returns True if the text was found."""
    p = _path(title, folder)
    if not p.exists():
        return False
    text = p.read_text(encoding="utf-8")
    if find not in text:
        return False
    p.write_text(text.replace(find, replace, 1), encoding="utf-8")
    return True


def delete(title, folder=None):
    p = _path(title, folder)
    if p.exists():
        p.unlink()
        return True
    return False


def _visible(rel, viewer):
    """Private notes are only visible to their owner (viewer = that person's name, or None for nobody's)."""
    parts = rel.parts
    if parts and parts[0] == PRIVATE:
        return viewer is not None and len(parts) > 1 and parts[1] == slug(viewer)
    return True


def all_notes(viewer=None, include_log=True):
    root = paths.notes_dir()
    out = []
    for p in sorted(root.rglob("*.md")):
        rel = p.relative_to(root)
        if ".obsidian" in rel.parts or not _visible(rel, viewer):
            continue
        if not include_log and rel.parts and rel.parts[0] == LOG:
            continue
        out.append({"title": p.stem.replace("-", " "), "folder": str(rel.parent) if rel.parent.name else "",
                    "path": p, "modified": datetime.fromtimestamp(p.stat().st_mtime)})
    return out


def find(title, viewer=None):
    """A note by title in any folder the viewer may see: (folder, text) or (None, None)."""
    want = slug(title).lower()
    for n in all_notes(viewer):
        if n["path"].stem.lower() == want:
            return n["folder"], n["path"].read_text(encoding="utf-8")
    return None, None


def search(query, limit=8, viewer=None):
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
    if not words:
        return []
    hits = []
    for n in all_notes(viewer):
        text = n["path"].read_text(encoding="utf-8", errors="replace")
        low = text.lower()
        score = sum(low.count(w) for w in words) + 5 * sum(w in n["title"].lower() for w in words)
        if score:
            lines = [ln.strip() for ln in text.splitlines() if any(w in ln.lower() for w in words)]
            hits.append((score, n, lines[:4]))
    hits.sort(key=lambda h: -h[0])
    return hits[:limit]


def add_to_section(path, section, line):
    """Add a bullet under '## section', creating the section if needed."""
    text = path.read_text(encoding="utf-8") if path.exists() else f"# {path.stem.replace('-', ' ')}\n"
    lines = text.rstrip("\n").splitlines()
    head = f"## {section}"
    idx = next((i for i, ln in enumerate(lines) if ln.strip().lower() == head.lower()), None)
    if idx is None:
        lines += ["", head, f"- {line}"]
    else:
        end = idx + 1
        while end < len(lines) and not lines[end].startswith("#"):
            end += 1
        while end > idx + 1 and not lines[end - 1].strip():
            end -= 1
        lines.insert(end, f"- {line}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def person_path(name):
    return _path(name, "People")


# --- the daily log -------------------------------------------------------------------

def log(line, when=None):
    """One line in today's log (Log/YYYY-MM-DD.md): what Miles did, for the family to look back on."""
    from . import clock
    now = when or clock.now()
    p = _path(now.strftime("%Y-%m-%d"), LOG)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(f"# {now.strftime('%A %B')} {now.day}, {now.year}\n\n", encoding="utf-8")
    with p.open("a", encoding="utf-8") as f:
        f.write(f"- {now.strftime('%H:%M')} {line.strip()}\n")


def recent_log(days=7):
    from . import clock
    root = paths.notes_dir() / LOG
    if not root.exists():
        return ""
    cutoff = time.time() - days * 86400
    parts = [p.read_text(encoding="utf-8") for p in sorted(root.glob("*.md")) if p.stat().st_mtime >= cutoff]
    return "\n".join(parts)


# --- first-time layout --------------------------------------------------------------

def ensure_layout():
    """Folders with a one-line description each, and the rules note (never overwrites anything)."""
    root = paths.notes_dir()
    for folder, about in FOLDER_README.items():
        d = root / folder
        d.mkdir(parents=True, exist_ok=True)
        readme = d / f"About-{folder}.md"
        if not readme.exists() and not any(d.glob("*.md")):
            readme.write_text(f"# {folder}\n\n{about}\n", encoding="utf-8")
    rules = _path(RULES)
    if not rules.exists():
        rules.write_text(RULES_TEMPLATE, encoding="utf-8")
