"""Filing documents in the family's own Paperless-ngx, and finding them again.

Paperless-ngx runs next to Miles (usually on the same home computer). Miles needs its address
(e.g. http://localhost:8000) and an API token (Paperless: your name, top right -> My Profile -> API Auth Token).

What gets filed (as well as being kept by Miles):
- photos sent to Miles in Telegram: receipts (tagged Receipt + the expense category), school flyers, bills, other papers
- bill and statement PDFs attached to emails Miles reads

Filing goes through a queue (paperless_queue): if Paperless is down or the computer was asleep, Miles keeps
trying. Nothing is ever deleted or changed in Paperless.
"""

import json
import logging
import mimetypes
import re
import threading
import time
from pathlib import Path

from . import config, db, net, paths

log = logging.getLogger("miles.paperless")
SCHEMA = """CREATE TABLE IF NOT EXISTS paperless_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, filename TEXT NOT NULL, title TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]', attempts INTEGER NOT NULL DEFAULT 0,
    next_try REAL NOT NULL DEFAULT 0, added REAL NOT NULL)"""
GIVE_UP_AFTER = 14 * 86400
_tag_ids = {}
_flush_lock = threading.Lock()


class PaperlessError(Exception):
    pass


def settings():
    try:
        return json.loads(config.secret("paperless") or "{}")
    except ValueError:
        return {}


def connected():
    s = settings()
    return bool(s.get("url") and s.get("token"))


def _base(url):
    url = (url or "").strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url[:-4] if url.endswith("/api") else url


def _call(method, path, s=None, raw=False, timeout=30, **kw):
    s = s or settings()
    headers = {"Authorization": f"Token {s.get('token', '')}", "Accept": "application/json"}
    headers.update(kw.pop("headers", {}))
    try:
        return net.request(method, f"{s['url']}/api{path}", headers=headers, raw=raw, timeout=timeout, **kw)
    except net.HttpError as e:
        if e.status in (401, 403):
            raise PaperlessError("Paperless didn't accept that token. Make a new one under My Profile and paste it again.") from None
        raise PaperlessError(f"Paperless answered with an error ({e.status}).") from None
    except OSError as e:
        raise PaperlessError(f"Couldn't reach Paperless at {s.get('url')} ({e}). Is it running?") from None


def connect(url, token):
    """Check the address and token, then save them. Returns how many documents Paperless has."""
    s = {"url": _base(url), "token": (token or "").strip()}
    if not s["url"] or not s["token"]:
        raise PaperlessError("Paste the Paperless address and API token.")
    r = _call("GET", "/documents/?page_size=1", s)
    config.set_secret("paperless", json.dumps(s))
    _tag_ids.clear()
    return int((r or {}).get("count", 0))


def disconnect():
    config.set_secret("paperless", "")
    _tag_ids.clear()


# --- tags ------------------------------------------------------------------------------

def tag_id(name):
    """The id of a tag, made if it doesn't exist yet."""
    key = name.strip().lower()
    if key in _tag_ids:
        return _tag_ids[key]
    r = _call("GET", "/tags/?" + net.qs({"name__iexact": name.strip(), "page_size": 1}))
    found = (r or {}).get("results") or []
    if found:
        tid = found[0]["id"]
    else:
        tid = _call("POST", "/tags/", json_body={"name": name.strip()[:120]})["id"]
    _tag_ids[key] = tid
    return tid


# --- filing (through a queue) ------------------------------------------------------------

def _table():
    db.execute(SCHEMA)


def outbox_dir():
    d = paths.home() / "paperless-outbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


def queue(path, title, created="", tags=(), filename=""):
    """File a document that's already on disk. Returns quickly; the upload happens in the background."""
    if not connected():
        return False
    _table()
    p = Path(path)
    db.execute("INSERT INTO paperless_queue (path, filename, title, created, tags, added) VALUES (?,?,?,?,?,?)",
               (str(p), filename or p.name, title.strip()[:120] or p.stem, created[:10], json.dumps(list(tags)), time.time()))
    _kick()
    return True


def _kick():
    """Try the upload now, off the conversation thread (tests replace this)."""
    threading.Thread(target=flush, name="paperless", daemon=True).start()


def queue_bytes(content, filename, title, created="", tags=()):
    """File something that isn't on disk yet (an email attachment): saved first so a retry can find it."""
    if not connected():
        return False
    safe = re.sub(r"[^\w.\- ]", "_", filename)[-80:] or "document.pdf"
    p = outbox_dir() / f"{int(time.time() * 1000)}_{safe}"
    p.write_bytes(content)
    return queue(p, title, created, tags, safe)


def receipt_path(name):
    """A Miles receipt file name ('2026-12/2026-12-18_123.jpg') -> its full path, only inside the receipts folder."""
    base = paths.receipts_dir().resolve()
    p = (base / name).resolve()
    if base not in p.parents or not p.is_file():
        return None
    return p


def _upload(row):
    p = Path(row["path"])
    if not p.is_file():
        return "gone"
    ctype = mimetypes.guess_type(row["filename"])[0] or "application/octet-stream"
    fields = {"title": row["title"]}
    if row["created"]:
        fields["created"] = row["created"]
    tags = [tag_id(t) for t in json.loads(row["tags"] or "[]") if t]
    body, mp = net.multipart(fields, {"document": (row["filename"], p.read_bytes(), ctype)})
    if tags:   # tags may be given several times; add them as extra plain fields
        boundary = mp.split("boundary=", 1)[1]
        extra = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="tags"\r\n\r\n{t}\r\n'.encode()
                         for t in tags)
        body = extra + body
    _call("POST", "/documents/post_document/", data=body, headers={"Content-Type": mp}, timeout=120)
    return "ok"


def flush():
    """Send everything waiting in the queue. Safe to call often."""
    if not connected() or not _flush_lock.acquire(blocking=False):
        return 0
    sent = 0
    try:
        _table()
        now = time.time()
        for row in db.query("SELECT * FROM paperless_queue WHERE next_try <= ? ORDER BY id", (now,)):
            try:
                result = _upload(row)
            except PaperlessError as e:
                if now - row["added"] > GIVE_UP_AFTER:
                    log.error("giving up filing %s: %s", row["title"], e)
                    db.execute("DELETE FROM paperless_queue WHERE id = ?", (row["id"],))
                    continue
                delay = min(300 * 2 ** row["attempts"], 6 * 3600)
                db.execute("UPDATE paperless_queue SET attempts = attempts + 1, next_try = ? WHERE id = ?",
                           (now + delay, row["id"]))
                db.put("paperless_error", str(e))
                break          # Paperless is unreachable: try the rest later
            db.execute("DELETE FROM paperless_queue WHERE id = ?", (row["id"],))
            if Path(row["path"]).parent == outbox_dir():
                Path(row["path"]).unlink(missing_ok=True)   # our own temporary copy
            if result == "ok":
                sent += 1
                db.put("paperless_error", None)
    finally:
        _flush_lock.release()
    return sent


def waiting():
    _table()
    return db.query("SELECT COUNT(*) AS n FROM paperless_queue")[0]["n"]


# --- finding ---------------------------------------------------------------------------

def search(query, limit=6):
    r = _call("GET", "/documents/?" + net.qs({"query": query, "page_size": limit}))
    out = []
    for d in (r or {}).get("results", [])[:limit]:
        hit = (d.get("__search_hit__") or {}).get("highlights") or ""
        out.append({"id": d["id"], "title": d.get("title", ""), "created": str(d.get("created") or "")[:10],
                    "snippet": re.sub(r"<[^>]+>", "", hit)[:200]})
    return out


def download(doc_id):
    """(bytes, file name) of the original document."""
    content, headers = _call("GET", f"/documents/{int(doc_id)}/download/?original=true", raw=True, timeout=120)
    disp = (headers.get("Content-Disposition") or "") if headers else ""
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disp)
    name = m.group(1) if m else f"document-{doc_id}"
    return content, re.sub(r"[^\w.\- ]", "_", name)[-100:]
