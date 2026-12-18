"""Settings (config.json) and secrets (secrets.json, owner-only permissions).

Nobody should have to edit these by hand — the setup page writes them.
"""

import copy
import json
import os
import threading

from . import paths

DEFAULTS = {
    "assistant_name": "Miles",
    "owner_name": "",                 # the person who ran setup (usually the driver)
    "family_name": "",                # e.g. "the Thompsons"
    "household": [],                  # kids and pets: {"name", "kind": kid|pet, "birthday", "details"}
    "no_kids": False,                 # set when setup was told there are no kids or pets
    "personality": "friendly",        # butler | friendly | direct
    "timezone": "UTC",
    "timezone_confirmed": False,      # set once the owner (or their browser) has given one
    "location": {"name": "", "lat": None, "lon": None},
    "units": "imperial",              # imperial (°F, mph) | metric
    "brain": {"type": ""},             # gemini | anthropic | openai | custom | claude_code | gemini_cli
    "models": {"gemini": "", "anthropic": "", "openai": "", "custom": ""},   # picked when a key is checked
    "custom": {"base_url": ""},        # the "Other (OpenAI-compatible)" brain; its key is secrets.json custom_key
    "telegram": {"members": [], "group_chat": None, "bot_username": ""},   # see family.py
    "briefing": {"enabled": True, "time": "07:30"},
    "people": {"remind_days": [7, 1, 0], "time": "09:00"},
    "bills": {"remind_days": [3, 1, 0], "time": "08:00"},
    "calendar": {"send_files": True},  # also send each new/changed event as a tap-to-add file
    "per_diem": {"rate": 80.0, "partial_pct": 75},   # check the IRS rate each year
    "mail": {"enabled": True, "every_minutes": 30},
    "screensaver": {"enabled": True, "minutes": 3},   # favorite Immich photos after this long with no taps   # read connected Gmail for bills and family news
    "control_port": 47825,
    "page_port": 47826,               # the family page, on the Tailscale address only
    "setup_complete": False,
}

SECRET_KEYS = ("telegram_token", "gemini_key", "anthropic_key", "openai_key", "custom_key", "groq_key", "control_key",
               "page_tokens", "mail_accounts", "cal_feeds", "immich", "paperless", "server_admin")

_lock = threading.Lock()


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write(path, data, private=False):
    tmp = str(path) + ".tmp"
    if private:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        f = os.fdopen(fd, "w", encoding="utf-8")
    else:
        f = open(tmp, "w", encoding="utf-8")
    with f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
    if private:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def load() -> dict:
    with _lock:
        return _merge(DEFAULTS, _read(paths.config_file()))


def save(cfg: dict):
    with _lock:
        _write(paths.config_file(), cfg)


def update(**changes) -> dict:
    """Merge changes into the saved config and return the result."""
    cfg = _merge(load(), changes)
    save(cfg)
    return cfg


def secrets() -> dict:
    with _lock:
        return _read(paths.secrets_file())


def set_secret(name: str, value: str):
    if name not in SECRET_KEYS:
        raise KeyError(name)
    with _lock:
        s = _read(paths.secrets_file())
        if value:
            s[name] = value.strip()
        else:
            s.pop(name, None)
        _write(paths.secrets_file(), s, private=True)


def secret(name: str) -> str:
    return secrets().get(name, "")


def control_key() -> str:
    """Random per-install key for the local settings page (made on first use)."""
    key = secret("control_key")
    if not key:
        import secrets as _secrets
        key = _secrets.token_urlsafe(24)
        set_secret("control_key", key)
    return key


def masked(value: str) -> str:
    if not value:
        return ""
    return value[:4] + "…" + value[-4:] if len(value) > 12 else "…"
