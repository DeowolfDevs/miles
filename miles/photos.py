"""Family photos from the family's own Immich server, for the dashboard's screensaver.

Immich runs next to Miles (usually on the same home computer). Miles needs:
- the Immich address, e.g. http://localhost:2283
- an API key made in Immich (Account settings -> API keys) with read-only permissions: asset.read, asset.view

Miles only reads: it lists the photos the family has marked as favorites and passes preview-size images to
the family page. The key never leaves this computer; phones get photos through Miles.
"""

import json
import logging
import random
import re
import threading
import time

from . import config, net

log = logging.getLogger("miles.photos")
CACHE_SECONDS = 30 * 60
MAX_PHOTOS = 300
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

_lock = threading.Lock()
_cache = {"ts": 0, "items": [], "ids": set()}
_thumbs = {}            # asset id -> (bytes, content type), a small in-memory cache
THUMB_CACHE = 40


class PhotoError(Exception):
    pass


def settings():
    try:
        return json.loads(config.secret("immich") or "{}")
    except ValueError:
        return {}


def connected():
    return bool(settings().get("url") and settings().get("key"))


def _base(url):
    url = (url or "").strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    if url.endswith("/api"):
        url = url[:-4]
    return url


def _call(base, key, method, path, body=None, raw=False, timeout=20):
    try:
        return net.request(method, f"{base}/api{path}", json_body=body, raw=raw, timeout=timeout,
                           headers={"x-api-key": key, "Accept": "application/json" if not raw else "*/*"})
    except net.HttpError as e:
        if e.status == 401:
            raise PhotoError("Immich didn't accept that API key. Make a new one and paste it again.") from None
        if e.status == 403:
            raise PhotoError("That API key isn't allowed to read photos. Give it the asset.read and asset.view "
                             "permissions.") from None
        raise PhotoError(f"Immich answered with an error ({e.status}).") from None
    except OSError as e:
        raise PhotoError(f"Couldn't reach Immich at {base} ({e}). Is it running?") from None


def connect(url, key):
    """Check the address and key work, then save them. Returns how many favorites there are."""
    base, key = _base(url), (key or "").strip()
    if not base or not key:
        raise PhotoError("Paste the Immich address and an API key.")
    items = _favorites(base, key, size=50)
    config.set_secret("immich", json.dumps({"url": base, "key": key}))
    with _lock:
        _cache.update(ts=0, items=[], ids=set())
    return len(items)


def disconnect():
    config.set_secret("immich", "")
    with _lock:
        _cache.update(ts=0, items=[], ids=set())
        _thumbs.clear()


def _favorites(base, key, size=MAX_PHOTOS):
    body = {"isFavorite": True, "type": "IMAGE", "size": min(size, 1000), "page": 1, "withExif": True,
            "order": "desc"}
    r = _call(base, key, "POST", "/search/metadata", body)
    items = ((r or {}).get("assets") or {}).get("items") or []
    out = []
    for a in items:
        if not UUID.match(str(a.get("id", ""))) or a.get("isTrashed") or a.get("isArchived"):
            continue
        ex = a.get("exifInfo") or {}
        place = ", ".join(x for x in (ex.get("city"), ex.get("state")) if x)
        out.append({"id": a["id"], "date": str(a.get("localDateTime") or a.get("fileCreatedAt") or "")[:10],
                    "place": place, "w": a.get("width"), "h": a.get("height")})
    return out


def favorites():
    """Favorite photos (cached half an hour), shuffled so the slideshow isn't always in the same order."""
    s = settings()
    if not (s.get("url") and s.get("key")):
        return []
    with _lock:
        fresh = time.time() - _cache["ts"] < CACHE_SECONDS
        if fresh:
            return list(_cache["items"])
    try:
        items = _favorites(s["url"], s["key"])
    except PhotoError as e:
        log.warning("immich: %s", e)
        with _lock:
            return list(_cache["items"])        # keep showing what we had
    random.shuffle(items)
    with _lock:
        _cache.update(ts=time.time(), items=items, ids={i["id"] for i in items})
    return list(items)


def thumbnail(asset_id):
    """Preview-size image bytes for one favorite. Only favorites can be fetched this way."""
    if not UUID.match(asset_id or ""):
        raise PhotoError("bad id")
    with _lock:
        known = asset_id in _cache["ids"]
        hit = _thumbs.get(asset_id)
    if not known:
        favorites()
        with _lock:
            if asset_id not in _cache["ids"]:
                raise PhotoError("not a favorite")
    if hit:
        return hit
    s = settings()
    content, headers = _call(s["url"], s["key"], "GET", f"/assets/{asset_id}/thumbnail?size=preview", raw=True, timeout=30)
    ctype = headers.get("Content-Type", "image/jpeg") if headers else "image/jpeg"
    if not ctype.startswith("image/"):
        raise PhotoError("not an image")
    with _lock:
        _thumbs[asset_id] = (content, ctype)
        while len(_thumbs) > THUMB_CACHE:
            _thumbs.pop(next(iter(_thumbs)))
    return content, ctype
