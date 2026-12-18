"""Miles's local page: the setup wizard first, then a small control panel.

Who can use it:
- It listens on 127.0.0.1 only, and the Host header must be this machine (blocks DNS tricks).
- Every API call needs this install's control key. The Miles app opens the browser with the key
  in the link once; the page trades it for a private cookie. Other programs and other accounts on
  the computer can't use the page without reading Miles's own private files.
- Changes also need the X-Miles header and a matching Origin (blocks other websites).
"""

import hmac
import io
import json
import logging
import os
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from . import __version__, autostart, brains, config, db, family, homeserver, notes, pages, paperless, paths, photos, web
from . import assistant as assistant_mod
from .telegram import Telegram, new_pairing_code, start_pairing, wait_for_code

log = logging.getLogger("miles.server")
PAGE = Path(__file__).parent / "web" / "index.html"
QR_LIB = Path(__file__).parent / "web" / "qrcode.js"     # qrcode-generator 1.4.4, MIT (Kazuhiko Arase)


def page_html():
    """The settings page with the QR-code library inlined (no internet needed)."""
    html = PAGE.read_text(encoding="utf-8")
    lib = QR_LIB.read_text(encoding="utf-8") if QR_LIB.exists() else ""
    return html.replace("<!-- QRCODE_LIB -->", f"<script>{lib}</script>", 1).encode("utf-8")
PAIR_IDLE_SECONDS = 180

LOCKED_PAGE = b"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Miles</title><body style="font:16px system-ui;margin:40px 16px;max-width:520px">
<h2>Use your private link to open this page</h2>
<p>For your privacy, Miles's settings only open with this install's private link.</p>
<ul><li>On a computer with a screen: open the Miles app and the page opens by itself.</li>
<li>On a server: run <code>miles setup-link</code> there and open the link it prints, from any device on your Tailscale.</li></ul></body>"""


def valid_timezone(name):
    try:
        ZoneInfo(str(name))
        return True
    except Exception:
        return False


class App:
    """Holds the running assistant; the page talks to this."""

    def __init__(self, port, install=True):
        self.port = port
        self.install = install          # False in tests: no copying, no login items
        self.assistant = None
        self.httpd = None
        self.after_response = None      # set by /api/finish to hand over to the installed copy
        self.key = config.control_key()
        self.remote_hosts = set()      # Tailscale address(es) the settings page also answers on
        self.remote_httpd = None
        self.pair_code = None
        self.pair_role = "driver"
        self.pair_name = ""
        self.pair_tg = None
        self.pair_seen = 0
        threading.Thread(target=self._pair_watchdog, daemon=True).start()

    def start_assistant(self):
        if self.assistant:
            self.assistant.shutdown()
        a = assistant_mod.Assistant()
        self.assistant = a if a.start() else None

    def running(self):
        return bool(self.assistant and not self.assistant.stop.is_set())

    def stop_pairing(self):
        if self.pair_code:
            self.pair_code, self.pair_tg = None, None
            if config.load().get("setup_complete") and not self.running():
                self.start_assistant()

    def _pair_watchdog(self):
        """If the page is closed mid-pairing, hand Telegram back to the assistant."""
        while True:
            time.sleep(30)
            if self.pair_code and time.time() - self.pair_seen > PAIR_IDLE_SECONDS:
                log.info("pairing abandoned; resuming")
                self.stop_pairing()


def _safe_config(cfg):
    s = config.secrets()
    return {
        "assistant_name": cfg["assistant_name"], "owner_name": cfg["owner_name"],
        "personality": cfg["personality"], "timezone": cfg["timezone"],
        "timezone_confirmed": cfg.get("timezone_confirmed", False), "location": cfg["location"],
        "units": cfg.get("units", "imperial"), "brain": cfg["brain"].get("type", ""), "models": cfg.get("models", {}),
        "custom": {"base_url": (cfg.get("custom") or {}).get("base_url", "")},
        "briefing": cfg["briefing"], "family_name": cfg.get("family_name", ""),
        "household": cfg.get("household", []), "no_kids": cfg.get("no_kids", False),
        "is_driver": bool(family.members()) and family.members()[0].get("role") == "driver",
        "members": [{"id": m["id"], "name": m["name"], "role": m.get("role"), "username": m.get("username", "")}
                    for m in family.members()],
        "owner_set": bool(family.members()), "bot_username": cfg["telegram"].get("bot_username", ""),
        "group_chat": bool(cfg["telegram"].get("group_chat")), "per_diem": cfg.get("per_diem", {}),
        "bills": cfg.get("bills", {}), "calendar": cfg.get("calendar", {}),
        "keys": {k: config.masked(s.get(k, "")) for k in config.SECRET_KEYS if k != "control_key"},
        "setup_complete": cfg.get("setup_complete", False),
    }


def make_handler(app):
    cookie_name = f"miles_k_{app.port}"

    def allowed_hosts():
        """This computer, plus its Tailscale address/name (setup and settings from another device)."""
        hosts = {f"127.0.0.1:{app.port}", f"localhost:{app.port}"}
        hosts |= {f"{h}:{app.port}" for h in app.remote_hosts}
        return hosts

    class Handler(BaseHTTPRequestHandler):
        server_version = "Miles"

        def log_message(self, fmt, *args):
            log.debug("http " + fmt, *args)

        # --- plumbing ------------------------------------------------------

        def _host_ok(self):
            host = (self.headers.get("Host") or "").lower()
            return host in allowed_hosts() or (bool(app.remote_hosts) and host.endswith(f".ts.net:{app.port}"))

        def _authed(self):
            given = self.headers.get("X-Miles-Key", "")
            for part in (self.headers.get("Cookie") or "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == cookie_name:
                    given = given or value
            return bool(given) and hmac.compare_digest(given, app.key)

        def _send(self, code, body, ctype="application/json", extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                return None
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return None

        # --- GET -----------------------------------------------------------

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "bad host"})
            path, _, qs = self.path.partition("?")
            if path == "/api/version":   # public: lets a second launch find this one
                return self._send(200, {"version": __version__, "app": "miles"})
            if path in ("/", "/index.html"):
                key = dict(p.partition("=")[::2] for p in qs.split("&") if p).get("k", "")
                if key and hmac.compare_digest(key, app.key):
                    # trade the one-time link for a private cookie, and drop the key from the address bar
                    return self._send(303, b"", "text/plain", {
                        "Location": "/",
                        "Set-Cookie": f"{cookie_name}={app.key}; HttpOnly; SameSite=Strict; Path=/"})
                if not self._authed():
                    return self._send(200, LOCKED_PAGE, "text/html; charset=utf-8")
                return self._send(200, page_html(), "text/html; charset=utf-8")
            if not self._authed():
                return self._send(401, {"error": "locked"})
            if path == "/api/state":
                return self._send(200, state(app))
            if path == "/api/logs":
                f = paths.logs_dir() / "miles.log"
                lines = f.read_text(encoding="utf-8", errors="replace").splitlines()[-200:] if f.exists() else []
                return self._send(200, {"lines": lines})
            if path == "/api/backup":
                return self._send(200, backup_zip(), "application/zip",
                                  {"Content-Disposition": f'attachment; filename="miles-backup-{time.strftime("%Y%m%d")}.zip"'})
            return self._send(404, {"error": "not found"})

        # --- POST ----------------------------------------------------------

        def do_POST(self):
            origin = self.headers.get("Origin")
            if (not self._host_ok() or self.headers.get("X-Miles") != "1"
                    or (origin and origin != "http://" + (self.headers.get("Host") or "").lower()) or not self._authed()):
                return self._send(403, {"error": "forbidden"})
            body = self._body()
            if body is None:
                return self._send(400, {"error": "bad request"})
            path = self.path.split("?")[0]
            try:
                result = route(app, path, body)
            except brains.BrainError as e:
                return self._send(200, {"ok": False, "error": str(e)})
            except Exception as e:
                log.exception("api %s failed", path)
                return self._send(200, {"ok": False, "error": str(e)})
            if result is None:
                return self._send(404, {"error": "not found"})
            self._send(200, result)
            if app.after_response:
                fn, app.after_response = app.after_response, None
                threading.Thread(target=fn, daemon=True).start()

    return Handler


def state(app):
    cfg = config.load()
    choices = []
    for c in brains.CHOICES:
        item = dict(c)
        if c["type"] in ("claude_code", "gemini_cli"):
            item["installed"] = bool(brains.cli.find("claude" if c["type"] == "claude_code" else "gemini"))
        else:
            item["has_key"] = bool(config.secret(c["key"]))
        choices.append(item)
    last = db.get("last_poll")
    return {
        "version": __version__, "os": sys.platform, "config": _safe_config(cfg), "choices": choices,
        "running": app.running(), "last_poll_ago": int(time.time() - float(last)) if last else None,
        "last_error": db.get("last_error") or "", "notes_dir": str(paths.notes_dir()),
        "home": str(paths.home()), "log_file": str(paths.logs_dir() / "miles.log"),
        "autostart": autostart.is_enabled() if app.install else None,
        "reminders": db.query("SELECT COUNT(*) AS n FROM reminders WHERE active = 1")[0]["n"],
        "queued": db.query("SELECT COUNT(*) AS n FROM outbox")[0]["n"],
        "notes": len(notes.all_notes()), "voice": brains.voice_source(),
        "has_groq": bool(config.secret("groq_key")), "pairing": bool(app.pair_code),
        "eyes": (brains.eyes().label if brains.eyes() else ""),
        "accounts": {str(m["id"]): pages.accounts_status(m["id"]) for m in family.members()},
        "mail_enabled": (cfg.get("mail") or {}).get("enabled", True),
        "immich": photos.settings().get("url", ""),
        "homeserver": homeserver.status() if homeserver.sys_is_linux() else {"linux": False},
        "paperless": paperless.settings().get("url", ""),
        "paperless_waiting": paperless.waiting(),
        "paperless_error": db.get("paperless_error") or "",
        "screensaver": cfg.get("screensaver", {}),
        "tailscale_ip": pages.tailscale_ip(), "page_url": pages.base_url(),
        "page_links": ({m["name"]: f"{pages.base_url()}/f/{family.page_token(m['id'])}/" for m in family.members()}
                       if pages.base_url() else {}),
    }


def route(app, path, b):
    if path == "/api/brain/key":
        provider = b.get("provider")
        if provider not in brains.PICKERS or not (b.get("key") or "").strip():
            return {"ok": False, "error": "Paste the key first."}
        model = brains.check_key(provider, b["key"])
        if b.get("use", True):
            config.update(brain={"type": provider})
        return {"ok": True, "model": model}
    if path == "/api/brain/custom":
        r = brains.check_custom(b.get("base_url"), b.get("key"), b.get("model"))
        if b.get("use", True):
            config.update(brain={"type": "custom"})
        return {"ok": True, "model": r["model"], "tools": r["tools"], "base_url": r["base_url"]}
    if path == "/api/brain/cli":
        t = b.get("type")
        if t not in {c["type"] for c in brains.CHOICES} or t not in ("claude_code", "gemini_cli"):
            return {"ok": False, "error": "unknown"}
        ok, msg = brains.check_cli(t)
        if ok and b.get("use", True):
            config.update(brain={"type": t})
        return {"ok": ok, "error": "" if ok else msg}
    if path == "/api/voice/key":
        key = (b.get("key") or "").strip()
        if not key:
            return {"ok": False, "error": "Paste the key first."}
        brains.check_voice_key(key)
        return {"ok": True}
    if path == "/api/brain/use":
        t = b.get("type")
        if t not in {c["type"] for c in brains.CHOICES}:
            return {"ok": False, "error": "unknown brain"}
        if t == "custom" and not (config.load().get("custom") or {}).get("base_url"):
            return {"ok": False, "error": "Enter the provider's address, key and model name first."}
        config.update(brain={"type": t})
        return {"ok": True}
    if path == "/api/telegram/token":
        token = (b.get("token") or "").strip()
        if ":" not in token:
            return {"ok": False, "error": "That doesn't look like a bot token. It looks like 123456789:ABC-def…"}
        try:
            me = Telegram(token).me()
        except Exception:
            return {"ok": False, "error": "Telegram didn't accept that token. Copy it again from BotFather."}
        old = config.secret("telegram_token")
        config.set_secret("telegram_token", token)
        tg = config.load()["telegram"]
        if old and old != token:
            tg = dict(tg, members=[], group_chat=None)
            db.put("tg_offset", None)
        config.update(telegram=dict(tg, bot_username=me.get("username", "")))
        return {"ok": True, "username": me.get("username", ""), "name": me.get("first_name", "")}
    if path == "/api/telegram/pair":
        token = config.secret("telegram_token")
        if not token:
            return {"ok": False, "error": "Add the bot token first."}
        if app.running():
            app.assistant.shutdown()   # the page listens instead while pairing
            app.assistant = None
            time.sleep(1)
        app.pair_code = new_pairing_code()
        app.pair_role = b.get("role") if b.get("role") in family.ROLES else ("other" if not family.members() else "spouse")
        app.pair_name = (b.get("name") or "").strip()[:40]
        app.pair_tg = start_pairing(token)
        app.pair_seen = time.time()
        bot = config.load()["telegram"].get("bot_username", "")
        return {"ok": True, "code": app.pair_code, "link": f"https://t.me/{bot}?start={app.pair_code}"}
    if path == "/api/telegram/wait":
        if not app.pair_code:
            return {"ok": False, "error": "Pairing isn't running. Go back a step and try again."}
        app.pair_seen = time.time()
        code, tg = app.pair_code, app.pair_tg
        user, _ = wait_for_code(tg, code, seconds=min(int(b.get("seconds", 45)), 50))
        app.pair_seen = time.time()
        if not user:
            return {"ok": False, "waiting": True}
        name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x)
        first = not family.members()
        family.add(user["id"], app.pair_name or user.get("first_name", "") or name, app.pair_role,
                   user.get("username", ""))
        if first:
            config.update(owner_name=config.load().get("owner_name") or app.pair_name or user.get("first_name", ""))
        elif config.load().get("setup_complete"):
            db.enqueue(f"👋 Hi {app.pair_name or user.get('first_name', '')}! I'm {config.load()['assistant_name']}, "
                       "the family assistant. Send /help to see what I can do, and /link for the family page.",
                       user["id"])
        db.put("tg_offset", tg.offset)
        app.stop_pairing()
        return {"ok": True, "name": name, "first_name": user.get("first_name", "")}
    if path == "/api/telegram/pair_cancel":
        app.stop_pairing()
        return {"ok": True}
    if path == "/api/member/remove":
        uid = int(b.get("id") or 0)
        if not family.is_member(uid):
            return {"ok": False, "error": "Not a family member."}
        if len(family.members()) == 1:
            return {"ok": False, "error": "Miles needs at least one person. Pair someone else first."}
        family.remove(uid)
        db.clear_messages(uid)
        return {"ok": True}
    if path == "/api/member/rename":
        m = family.member(int(b.get("id") or 0))
        if not m or not (b.get("name") or "").strip():
            return {"ok": False, "error": "Type a name."}
        rename_member(m, b["name"], b.get("role"))
        return {"ok": True}
    if path in ("/api/accounts/mail", "/api/accounts/calendar"):
        uid = int(b.get("id") or 0)
        if not family.is_member(uid):
            return {"ok": False, "error": "Pick a family member."}
        return pages.api(family.member(uid), "account/" + path.rsplit("/", 1)[1], b)
    if path == "/api/homeserver/install":
        what = b.get("what")
        if what not in ("immich", "paperless", "update"):
            return {"ok": False, "error": "unknown"}
        if not homeserver.start(what):
            return {"ok": False, "error": "That's already running."}
        return {"ok": True}
    if path == "/api/homeserver/folder":
        if homeserver.installed("immich") or homeserver.installed("paperless"):
            return {"ok": False, "error": "Something is already installed in the current folder, so it can't move now."}
        d = Path(str(b.get("path") or "")).expanduser()
        if not d.is_absolute():
            return {"ok": False, "error": "Use a full path, like /mnt/bigdrive/miles."}
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".miles-write-test"
            probe.write_text("ok")
            probe.unlink()
        except OSError as e:
            return {"ok": False, "error": f"Miles can't write there ({e.strerror})."}
        config.update(homeserver={"data_dir": str(d)})
        return {"ok": True}
    if path == "/api/paperless":
        if b.get("remove"):
            paperless.disconnect()
            return {"ok": True}
        try:
            n = paperless.connect(b.get("url"), b.get("token"))
        except paperless.PaperlessError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "documents": n}
    if path == "/api/photos":
        if b.get("remove"):
            photos.disconnect()
            return {"ok": True}
        try:
            n = photos.connect(b.get("url"), b.get("key"))
        except photos.PhotoError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "favorites": n}
    if path == "/api/settings":
        changes = {}
        if b.get("per_diem_rate") not in (None, ""):
            rate = float(b["per_diem_rate"])
            if not 0 < rate < 1000:
                return {"ok": False, "error": "That per-diem rate doesn't look right."}
            changes["per_diem"] = {"rate": rate}
        if b.get("screensaver_minutes") not in (None, ""):
            m = int(b["screensaver_minutes"])
            changes["screensaver"] = {"minutes": min(max(m, 1), 120), "enabled": bool(b.get("screensaver_on", True))}
        if b.get("mail_enabled") is not None:
            changes["mail"] = {"enabled": bool(b["mail_enabled"])}
        if b.get("send_files") is not None:
            changes["calendar"] = {"send_files": bool(b["send_files"])}
        if b.get("bill_time"):
            t = str(b["bill_time"])
            changes["bills"] = {"time": t if len(t) == 5 and t[2] == ":" else "08:00"}
        config.update(**changes)
        return {"ok": True}
    if path == "/api/profile":
        return profile(b)
    if path == "/api/finish":
        return finish(app, b)
    if path == "/api/test":
        if not app.running():
            app.start_assistant()
        if not app.assistant:
            return {"ok": False, "error": "Miles isn't connected to Telegram yet."}
        name = config.load()["assistant_name"]
        try:
            for m in family.members():
                app.assistant.tg.send(m["id"], f"👋 {name} here. Everything's working. Ask me anything, or send /help.")
        except Exception as e:
            return {"ok": False, "error": f"Couldn't reach Telegram: {e}"}
        return {"ok": True}
    if path == "/api/open_notes":
        open_folder(paths.notes_dir())
        return {"ok": True}
    if path == "/api/stop":
        app.after_response = lambda: stop_process(app)
        return {"ok": True}
    if path == "/api/uninstall":
        if app.install:
            autostart.disable()
        app.after_response = lambda: stop_process(app)
        return {"ok": True, "home": str(paths.home())}
    return None


def rename_member(m, name, role=None):
    """Fix a person's name (typos): their private notes and the setup name follow."""
    old = m["name"]
    family.add(m["id"], name, role or m.get("role"), m.get("username", ""))
    new = family.member(m["id"])["name"]
    src, dst = paths.notes_dir() / notes.private_folder(old), paths.notes_dir() / notes.private_folder(new)
    if src.exists() and not dst.exists():
        src.rename(dst)
    if (config.load().get("owner_name") or "").strip().lower() == old.strip().lower():
        config.update(owner_name=new)
    return new


def profile(b):
    changes = {}
    for k in ("owner_name", "assistant_name", "family_name"):
        if isinstance(b.get(k), str) and b[k].strip():
            changes[k] = b[k].strip()[:40]
    if b.get("personality") in ("butler", "friendly", "direct"):
        changes["personality"] = b["personality"]
    if b.get("units") in ("imperial", "metric"):
        changes["units"] = b["units"]
    if isinstance(b.get("briefing"), dict):
        t = str(b["briefing"].get("time", "07:30"))
        changes["briefing"] = {"enabled": bool(b["briefing"].get("enabled", True)),
                               "time": t if len(t) == 5 and t[2] == ":" else "07:30"}
    me = family.members()[0] if family.members() else None
    new_owner = (b.get("owner_name") or "").strip()[:40]
    if me and new_owner and config.load().get("setup_complete") and new_owner != me["name"] \
            and (config.load().get("owner_name") or me["name"]) == me["name"]:
        rename_member(me, new_owner)       # fixing your own name in the details form renames you everywhere
    if isinstance(b.get("is_driver"), bool) and family.members():
        me = family.members()[0]
        if b["is_driver"]:
            family.set_role(me["id"], "driver")
        elif me.get("role") == "driver":
            family.set_role(me["id"], "other")
    if b.get("no_kids") is True:
        family.set_household([])
        changes["no_kids"] = True
    elif isinstance(b.get("household"), list):
        try:
            family.set_household(b["household"])
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        changes["no_kids"] = False
    city_tz = None
    if (b.get("city") or "").strip():
        loc = web.geocode(b["city"].strip())
        if not loc:
            return {"ok": False, "error": f"I couldn't find “{b['city']}”. Try 'City, State' or 'City, Country'."}
        changes["location"] = {"name": loc["name"], "lat": loc["lat"], "lon": loc["lon"]}
        city_tz = loc.get("timezone")
    # time zone: one picked on the page wins, then the city's, then this computer's (from the browser)
    for tz in (b.get("timezone"), city_tz, b.get("browser_tz")):
        if tz and valid_timezone(tz):
            changes["timezone"] = tz
            changes["timezone_confirmed"] = True
            break
    else:
        if not config.load().get("timezone_confirmed"):
            return {"ok": False, "error": "Pick your time zone so reminders arrive at the right time."}
    cfg = config.update(**changes)
    return {"ok": True, "location": cfg["location"], "timezone": cfg["timezone"]}


def finish(app, b):
    cfg = config.load()
    problems = []
    if not cfg["brain"].get("type"):
        problems.append("pick a brain")
    if not config.secret("telegram_token"):
        problems.append("connect a Telegram bot")
    if not family.members():
        problems.append("send the pairing code to your bot so Miles knows it's you")
    if not cfg.get("timezone_confirmed"):
        problems.append("set your time zone (About you step)")
    if problems:
        return {"ok": False, "error": "Almost — still need to " + ", ".join(problems) + "."}
    first_time = not cfg.get("setup_complete")
    config.update(setup_complete=True)
    prepare_obsidian()
    if first_time:
        name = cfg["assistant_name"]
        db.enqueue(f"👋 Hello {cfg['owner_name'] or ''}! {name} here, all set up. "
                   "Ask me anything, or send /help to see what I can do. Add your family on my settings page, "
                   "and send /link for the family page and calendar.")
    msg = "Miles is running."
    if app.install:
        autostart.install_copy()
        msg = autostart.enable()
        if paths.frozen() and Path(sys.executable).resolve() != autostart.installed_exe().resolve():
            # hand over to the installed copy: free the port, then start it. The page then
            # checks that the new copy really is running before it says "all set".
            app.after_response = lambda: handoff(app)
            return {"ok": True, "message": msg, "handoff": True, "expect_version": __version__}
    app.start_assistant()
    pages.start()
    if not app.running():
        return {"ok": False, "error": "Miles couldn't connect to Telegram. Check the internet connection and try again."}
    app.assistant.flush_outbox()
    return {"ok": True, "message": msg, "handoff": False, "expect_version": __version__}


def handoff(app):
    time.sleep(0.5)
    if app.assistant:
        app.assistant.shutdown()
    app.httpd.shutdown()
    app.httpd.server_close()
    try:
        autostart.start_background()
    except Exception:
        log.exception("couldn't start the installed copy")
    os._exit(0)


def stop_process(app):
    time.sleep(0.5)
    if app.assistant:
        app.assistant.shutdown()
    app.httpd.shutdown()
    os._exit(0)


def open_folder(p):
    if sys.platform == "win32":
        os.startfile(str(p))  # noqa: S606 — opening our own folder
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


WELCOME = """# Welcome

This folder is Miles's memory. Every note here is plain text you can read and edit, and Miles reads
them fresh every time, so your edits count.

- **About Us**: lasting facts about the household.
- **How Miles Behaves**: your rules for Miles. He follows them.
- **People/**: one note per person, with birthdays (`## Dates`), gift ideas and what Miles has learned.
- **Home, Vehicles, Health, Money, School, Routines, Recipes, Road/**: topic notes.
- **Log/**: what Miles did each day.
- **Private/<name>/**: things someone said were just for them. Only that person sees them through Miles.

Tip: in Obsidian, the graph view shows how people, places and topics connect.
"""


def prepare_obsidian():
    """Make the notes folder a ready-to-open Obsidian vault."""
    d = paths.notes_dir()
    (d / ".obsidian").mkdir(exist_ok=True)
    app_json = d / ".obsidian" / "app.json"
    if not app_json.exists():
        app_json.write_text(json.dumps({"newFileLocation": "root", "alwaysUpdateLinks": True}), encoding="utf-8")
    w = d / "Welcome.md"
    if not w.exists():
        w.write_text(WELCOME, encoding="utf-8")
    notes.ensure_layout()


def backup_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        home = paths.home()
        files = [paths.config_file(), paths.db_file()] + sorted(paths.notes_dir().rglob("*")) \
            + sorted(paths.receipts_dir().rglob("*"))
        for p in files:
            if p.is_file() and ".obsidian" not in p.parts:
                z.write(p, p.relative_to(home))
        z.writestr("README.txt", "Miles backup: config, notes, receipts and database (no passwords or keys).\n"
                                 "To restore, copy these files into " + str(home) + " while Miles is stopped.\n")
    return buf.getvalue()


def serve(port, install=True, remote=True):
    app = App(port, install=install)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    httpd.daemon_threads = True
    app.httpd = httpd
    if remote:
        threading.Thread(target=_remote_loop, args=(app,), name="settings-tailscale", daemon=True).start()
    return app, httpd


def _remote_loop(app):
    """Also answer on the Tailscale address, so a headless server can be set up from a laptop or phone.
    Still needs this install's key (the setup link), exactly like the local page."""
    while True:
        ip = pages.tailscale_ip()
        if ip and ip not in app.remote_hosts:
            try:
                h = ThreadingHTTPServer((ip, app.port), make_handler(app))
                h.daemon_threads = True
                threading.Thread(target=h.serve_forever, daemon=True).start()
                if app.remote_httpd:
                    app.remote_httpd.shutdown()
                app.remote_httpd, app.remote_hosts = h, {ip}
                log.info("settings page also on http://%s:%s/ (Tailscale)", ip, app.port)
            except OSError as e:
                log.warning("settings page couldn't listen on %s: %s", ip, e)
        time.sleep(60)


def setup_links(port):
    """Links that open the settings page with this install's key."""
    key = config.control_key()
    links = {"this computer": f"http://127.0.0.1:{port}/?k={key}"}
    ip = pages.tailscale_ip()
    if ip:
        links["another device on Tailscale"] = f"http://{ip}:{port}/?k={key}"
    return links
