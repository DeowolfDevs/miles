"""Telegram: long-polling, owner-only, plain HTTP (no extra libraries)."""

import logging
import time

from . import net

log = logging.getLogger("miles.telegram")
API = "https://api.telegram.org"
LIMIT = 4000


class Telegram:
    def __init__(self, token):
        self.token = token
        self.offset = None

    def _url(self, method):
        return f"{API}/bot{self.token}/{method}"

    def call(self, method, http_timeout=30, **params):
        """http_timeout: how long to wait for Telegram to answer. (Telegram's own `timeout` parameter, the
        long-poll wait for getUpdates, goes in **params like any other field.)"""
        r = net.post_json(self._url(method), params, timeout=http_timeout)
        if not r.get("ok"):
            raise net.HttpError(400, str(r))
        return r["result"]

    def me(self):
        return self.call("getMe")

    def updates(self, wait=50):
        params = {"timeout": wait, "allowed_updates": ["message"]}
        if self.offset is not None:
            params["offset"] = self.offset
        return self.call("getUpdates", http_timeout=wait + 15, **params)

    def ack(self, update_id):
        """Mark an update handled; Telegram drops it on the next poll."""
        self.offset = max(self.offset or 0, update_id + 1)

    def skip_backlog(self):
        """Ignore messages that arrived while Miles was off for a long time."""
        res = self.call("getUpdates", http_timeout=20, offset=-1)
        if res:
            self.offset = res[-1]["update_id"] + 1

    def send(self, chat_id, text):
        text = text.strip() or "(empty reply)"
        chunks = []
        while text:
            if len(text) <= LIMIT:
                chunks.append(text)
                break
            cut = text.rfind("\n", 0, LIMIT)
            cut = cut if cut > LIMIT // 2 else LIMIT
            chunks.append(text[:cut])
            text = text[cut:].lstrip()
        for c in chunks:
            try:
                self.call("sendMessage", chat_id=chat_id, text=c, parse_mode="Markdown",
                          link_preview_options={"is_disabled": True})
            except net.HttpError:
                # Markdown the AI wrote didn't parse; send it as plain text
                self.call("sendMessage", chat_id=chat_id, text=c, link_preview_options={"is_disabled": True})

    def send_document(self, chat_id, filename, content, caption=""):
        data = content.encode("utf-8") if isinstance(content, str) else content
        import mimetypes
        ctype = "text/calendar" if filename.endswith(".ics") else "text/csv" if filename.endswith(".csv") \
            else mimetypes.guess_type(filename)[0] or "application/octet-stream"
        fields = {"chat_id": str(chat_id)}
        if caption:
            fields["caption"] = caption[:1000]
        body, mp = net.multipart(fields, {"document": (filename, data, ctype)})
        r = net.request("POST", self._url("sendDocument"), data=body, headers={"Content-Type": mp}, timeout=60)
        if not r.get("ok"):
            raise net.HttpError(400, str(r))
        return r["result"]

    def typing(self, chat_id):
        try:
            self.call("sendChatAction", http_timeout=10, chat_id=chat_id, action="typing")
        except Exception:
            pass

    def download(self, file_id):
        f = self.call("getFile", file_id=file_id)
        content, _ = net.request("GET", f"{API}/file/bot{self.token}/{f['file_path']}", raw=True, timeout=60)
        return content

    def set_commands(self, commands):
        try:
            self.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])
        except Exception as e:
            log.warning("setMyCommands failed: %s", e)


def new_pairing_code():
    """Short one-time code shown only on the local setup page."""
    import secrets
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I mix-ups
    return "".join(secrets.choice(alphabet) for _ in range(6))


def _code_in(text, code):
    words = text.strip().upper().replace("/START", " ").split()
    return code.upper() in words


def start_pairing(token):
    """Begin pairing: forget old messages and return a Telegram session to wait on."""
    tg = Telegram(token)
    tg.skip_backlog()
    return tg


def wait_for_code(tg, code, seconds=50):
    """Setup: wait for the owner to send the pairing code (via the Start link, or typed).
    Returns (user, chat_id) or (None, None). Messages without the code are ignored, so a
    stranger who finds the bot can't claim it."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        for u in tg.updates(wait=min(25, max(1, int(deadline - time.time())))):
            tg.ack(u["update_id"])
            m = u.get("message") or {}
            if m.get("from") and _code_in(m.get("text") or "", code):
                try:
                    tg.call("getUpdates", http_timeout=15, offset=tg.offset)   # confirm, so it isn't seen again
                except Exception:
                    pass
                return m["from"], m["chat"]["id"]
    return None, None
