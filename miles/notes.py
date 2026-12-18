"""Miles's memory: plain Markdown notes the owner can open and edit too.

    notes/About-Us.md        facts about the family (always shown to the brain)
    notes/<Title>.md         anything else worth keeping
    notes/People/<Name>.md   one note per person, with optional
                             "## Dates" and "## Gift ideas" sections
"""

import re
from datetime import datetime

from . import paths

ABOUT_ME = "About-Us"


def slug(title: str) -> str:
    t = re.sub(r"[^\w\s'.-]", "", title, flags=re.UNICODE).strip()
    t = re.sub(r"\s+", "-", t)
    t = t.strip(".-")[:80]
    return t or "Untitled"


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
        heading = title.strip() if folder else title.strip()
        body = content if content.startswith("# ") else f"# {heading}\n\n{content}"
        p.write_text(body + "\n", encoding="utf-8")
    else:
        with p.open("a", encoding="utf-8") as f:
            f.write(f"\n{content}\n")
    return p


def delete(title, folder=None):
    p = _path(title, folder)
    if p.exists():
        p.unlink()
        return True
    return False


def all_notes():
    root = paths.notes_dir()
    out = []
    for p in sorted(root.rglob("*.md")):
        rel = p.relative_to(root)
        out.append({"title": p.stem.replace("-", " "), "folder": str(rel.parent) if rel.parent.name else "",
                    "path": p, "modified": datetime.fromtimestamp(p.stat().st_mtime)})
    return out


def search(query, limit=8):
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
    if not words:
        return []
    hits = []
    for n in all_notes():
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
