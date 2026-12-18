"""Miles's front door.

    Miles                 open (double-click): setup page first time, control page after
    miles run --no-browser   what the login item runs
    miles doctor          check everything, in plain English
    miles status          one-line health
    miles backup [DIR]    save notes, settings and history to a zip
    miles mcp             (internal) tool server for Claude Code / Gemini CLI
"""

import argparse
import json
import logging
import logging.handlers
import os
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from . import __version__, config, paths


def setup_logging(console):
    handlers = [logging.handlers.RotatingFileHandler(paths.logs_dir() / "miles.log", maxBytes=1_000_000,
                                                     backupCount=3, encoding="utf-8")]
    if console and sys.stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")


def _running_version(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=2) as r:
            data = json.loads(r.read())
            return data.get("version") if data.get("app") == "miles" else "other"
    except Exception:
        return None


def _vtuple(v):
    try:
        return tuple(int(x) for x in v.split("."))
    except (AttributeError, ValueError):
        return (0,)


def _stop_running(port):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/stop", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "X-Miles": "1",
                                          "X-Miles-Key": config.control_key()})
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:
        pass
    for _ in range(40):
        if _running_version(port) is None:
            return True
        time.sleep(0.25)
    return False


def _wait_for_version(port, version, seconds=30):
    for _ in range(seconds * 2):
        if _running_version(port) == version:
            return True
        time.sleep(0.5)
    return False


def _page_url(port):
    """The settings page, with this install's key so the browser gets in."""
    return f"http://127.0.0.1:{port}/?k={config.control_key()}"


def cmd_run(args):
    from . import autostart, server
    cfg = config.load()
    port = args.port or cfg.get("control_port", 47825)
    url = _page_url(port)
    if os.name != "nt":
        os.chmod(paths.home(), 0o700)
    running = _running_version(port)
    if running == "other":
        print(f"Port {port} is used by another program. Set a different control_port in {paths.config_file()}.")
        return 1
    if running:
        if paths.frozen() and _vtuple(__version__) > _vtuple(running):
            logging.info("updating running Miles %s -> %s", running, __version__)
            if not _stop_running(port):
                logging.error("update: the running Miles %s didn't stop; leaving it as it is", running)
                if not args.no_browser:
                    webbrowser.open(url)
                return 1
            if cfg.get("setup_complete") and not args.no_install:
                autostart.install_copy()
                autostart.enable()
                autostart.start_background()
                if not _wait_for_version(port, __version__):
                    logging.error("update: Miles %s didn't come back up; starting it here instead", __version__)
                    running = None   # fall through and run this copy in the foreground
                elif not args.no_browser:
                    webbrowser.open(url)
                    return 0
                else:
                    return 0
            else:
                running = None
        else:
            if not args.no_browser:
                webbrowser.open(url)
            return 0

    app, httpd = server.serve(port, install=not args.no_install)
    for where, link in server.setup_links(port).items():
        logging.info("settings page (%s): %s", where, link.split("?k=")[0])
        if (args.no_browser or _headless()) and sys.stdout and sys.stdout.isatty():   # never into logs: the key is private
            print(f"Settings page from {where}: {link}")
    if cfg.get("setup_complete"):
        app.start_assistant()
        from . import pages
        pages.start()
    logging.info("Miles %s control page on http://127.0.0.1:%s/", __version__, port)
    if not args.no_browser:
        webbrowser.open(url)
    if sys.stdout and not args.no_browser:
        print(f"Miles is running. Settings page: {url}" + ("" if paths.frozen() else "  (Ctrl+C to stop)"))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_doctor(_args):
    from . import autostart, brains, db, notes
    from .telegram import Telegram
    cfg = config.load()
    ok = True

    def line(good, what, fix=""):
        nonlocal ok
        ok &= good
        print(("  ✓ " if good else "  ✗ ") + what + ("" if good or not fix else f"\n      → {fix}"))

    print(f"Miles {__version__} — files in {paths.home()}\n")
    line(cfg.get("setup_complete"), "Setup finished", "Open Miles and finish the setup page.")
    try:
        b = brains.make()
        custom = b.type == "custom"   # [2026-12-18] show where the family's data goes (the address, never the key)
        line(True, f"Brain: {b.label}" + (f" at {b.base_url}, model {b.model or '(none set)'}" if custom else ""))
        try:
            if custom:
                out, tools_ok = b.ping()
                line(True, f"Test call to {b.base_url} worked" + ("" if tools_ok else " (this model can't use tools)"))
            else:
                out = b.reply([], "Reply with exactly the word READY.")
                line("READY" in out.upper(), "Brain answers", f"It said: {out[:120]}")
        except brains.BrainError as e:
            line(False, f"Test call to {b.base_url} worked" if custom else "Brain answers", str(e))
    except brains.BrainError as e:
        line(False, "Brain chosen", str(e))
    token = config.secret("telegram_token")
    if token:
        try:
            me = Telegram(token).me()
            line(True, f"Telegram bot @{me.get('username')}")
        except Exception as e:
            line(False, "Telegram bot", f"Telegram rejected the token ({e}). Paste a new one on the settings page.")
    else:
        line(False, "Telegram bot", "Connect a bot on the settings page.")
    from . import family, pages
    family.migrate_single_owner()
    ms = family.members()
    line(bool(ms), "Family: " + (", ".join(m["name"] for m in ms) or "nobody paired"),
         "Pair your Telegram on the settings page.")
    line(bool(pages.tailscale_ip()), "Tailscale is on (family page and calendar feed)",
         "Install Tailscale from tailscale.com/download and sign in.")
    port = cfg.get("control_port", 47825)
    running = _running_version(port)
    line(bool(running and running != "other"), "Miles is running", "Open the Miles app (or reboot).")
    last = db.get("last_poll")
    if running and last:
        line(time.time() - float(last) < 180, f"Checked Telegram {int(time.time() - float(last))}s ago",
             "Miles can't reach Telegram. Check the internet connection.")
    line(autostart.is_enabled(), "Starts with the computer", "Open Miles and press Start on the last setup step.")
    print(f"\n  Notes: {len(notes.all_notes())} in {paths.notes_dir()}")
    if db.get("last_error"):
        print(f"  Last problem: {db.get('last_error')}")
    print("\nAll good." if ok else "\nSomething needs attention (see → above).")
    return 0 if ok else 1


def cmd_status(_args):
    cfg = config.load()
    running = _running_version(cfg.get("control_port", 47825))
    print(f"Miles {__version__}: {'running' if running and running != 'other' else 'not running'}; "
          f"brain {cfg['brain'].get('type') or 'none'}; setup {'done' if cfg.get('setup_complete') else 'not finished'}")
    return 0


def cmd_backup(args):
    from .server import backup_zip
    out = Path(args.dir or Path.home()) / f"miles-backup-{time.strftime('%Y%m%d-%H%M')}.zip"
    out.write_bytes(backup_zip())
    print(f"Saved {out}")
    return 0


def _headless():
    return sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def cmd_setup_link(_args):
    """Print the private links that open the settings page (for a server with no screen)."""
    from . import server
    port = config.load().get("control_port", 47825)
    if not _running_version(port):
        print("Miles isn't running. Start it first (it starts at boot after setup).")
    for where, link in server.setup_links(port).items():
        print(f"From {where}:\n  {link}\n")
    print("Keep these links private: they open Miles's settings.")
    return 0


def cmd_server_setup(_args):
    from . import homeserver
    try:
        homeserver.setup_server(os.environ.get("SUDO_USER", ""))
    except homeserver.SetupError as e:
        print(f"✗ {e}")
        return 1
    return 0


def cmd_service_install(_args):
    """Install this copy for the current user and start it in the background (used by install.sh)."""
    from . import autostart
    autostart.install_copy()
    print(autostart.enable())
    autostart.start_background()
    port = config.load().get("control_port", 47825)
    if _wait_for_version(port, __version__, seconds=40):
        print("Miles is running.")
        return 0
    print("Miles was installed but didn't answer yet. Check: journalctl --user -u miles -n 50")
    return 1


def cmd_mcp(_args):
    from . import mcp_server
    mcp_server.serve()   # stdout is the protocol channel: logging goes to the file only
    return 0


def _attach_console():
    """The Windows app has no console window; borrow the terminal it was started from."""
    import ctypes
    if ctypes.windll.kernel32.AttachConsole(-1):
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        sys.stderr = sys.stdout
        print()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="miles", description="Miles, your personal assistant.")
    ap.add_argument("--version", action="version", version=f"Miles {__version__}")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="Start Miles (default)")
    r.add_argument("--no-browser", action="store_true", help="Don't open the settings page")
    r.add_argument("--no-install", action="store_true", help="Testing: don't copy or add a login item")
    r.add_argument("--port", type=int)
    sub.add_parser("doctor", help="Check everything and explain problems")
    sub.add_parser("status", help="One-line status")
    b = sub.add_parser("backup", help="Save a backup zip")
    b.add_argument("dir", nargs="?")
    sub.add_parser("mcp")      # internal: tool server for Claude Code
    sub.add_parser("setup-link", help="Print the private link to the settings page (for a server with no screen)")
    sub.add_parser("server-setup", help="Ubuntu server: install Docker for Immich/Paperless (run with sudo)")
    sub.add_parser("service-install", help="Install for this user and start in the background (used by install.sh)")
    args = ap.parse_args(argv)
    if args.cmd is None:   # double-clicked
        args = ap.parse_args(["run"] + (argv or sys.argv[1:]))

    if sys.platform == "win32" and paths.frozen() and args.cmd in ("doctor", "status", "backup"):
        _attach_console()
    setup_logging(console=args.cmd not in ("mcp",))
    return {"run": cmd_run, "doctor": cmd_doctor, "status": cmd_status, "backup": cmd_backup,
            "mcp": cmd_mcp, "setup-link": cmd_setup_link, "server-setup": cmd_server_setup,
            "service-install": cmd_service_install}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
