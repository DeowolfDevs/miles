"""Where Miles keeps his things. One folder per user, never anywhere else.

    Windows  %LOCALAPPDATA%\\Miles
    macOS    ~/Library/Application Support/Miles
    Linux    ~/.local/share/miles   (or $XDG_DATA_HOME/miles)

Set MILES_HOME to use a different folder (handy for testing).
"""

import os
import sys
from pathlib import Path


def home() -> Path:
    if os.environ.get("MILES_HOME"):
        base = Path(os.environ["MILES_HOME"]).expanduser()
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Miles"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Miles"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "miles"
    if not base.exists():
        base.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(base, 0o700)   # notes, history and settings are private to this user
    return base


def config_file() -> Path:
    return home() / "config.json"


def secrets_file() -> Path:
    return home() / "secrets.json"


def db_file() -> Path:
    return home() / "miles.db"


def notes_dir() -> Path:
    d = home() / "notes"
    (d / "People").mkdir(parents=True, exist_ok=True)
    return d


def receipts_dir() -> Path:
    d = home() / "receipts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def logs_dir() -> Path:
    d = home() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def workspace_dir() -> Path:
    """Scratch folder CLI brains (Claude Code, Gemini CLI) run in."""
    d = home() / "workspace"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bin_dir() -> Path:
    d = home() / "bin"
    d.mkdir(parents=True, exist_ok=True)
    return d


def frozen() -> bool:
    """True when running from the packaged single-file app."""
    return bool(getattr(sys, "frozen", False))


def self_command() -> list:
    """The command that starts this same Miles (packaged app or source)."""
    if frozen():
        return [sys.executable]
    return [sys.executable, "-m", "miles"]
