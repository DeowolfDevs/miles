"""Install Miles for this user and start him at login. No admin rights needed.

    Windows  copy to %LOCALAPPDATA%\\Miles\\bin, registry Run key (HKCU)
    macOS    copy to ~/Library/Application Support/Miles/bin, LaunchAgent
    Linux    copy to ~/.local/share/miles/bin, systemd user service
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import paths

LABEL = "com.deowolfdevs.miles"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def installed_exe():
    if sys.platform == "darwin":
        return Path.home() / "Applications" / "Miles.app" / "Contents" / "MacOS" / "Miles"
    name = "Miles.exe" if sys.platform == "win32" else "miles"
    return paths.bin_dir() / name


def _bundle(exe):
    """macOS: the Miles.app folder around Contents/MacOS/Miles."""
    return Path(exe).resolve().parents[2]


def install_copy():
    """Copy the packaged app into Miles's folder so the download can be deleted.
    Returns the command that starts the installed copy."""
    if not paths.frozen():
        return paths.self_command()
    src, dst = Path(sys.executable).resolve(), installed_exe()
    if sys.platform == "darwin":
        app_src, app_dst = _bundle(src), _bundle(dst) if dst.exists() else dst.parents[2]
        if app_src != app_dst:
            app_dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = app_dst.with_name("Miles.app.new")
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.copytree(app_src, tmp, symlinks=True)
            shutil.rmtree(app_dst, ignore_errors=True)
            os.replace(tmp, app_dst)
            subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(app_dst)], capture_output=True)
        return [str(dst)]
    if not dst.exists() or src != dst.resolve():
        tmp = dst.with_suffix(".new")
        shutil.copy2(src, tmp)
        os.chmod(tmp, 0o755)
        os.replace(tmp, dst)
    return [str(dst)]


def run_command():
    if paths.frozen():
        return [str(installed_exe()), "run", "--no-browser"]
    return paths.self_command() + ["run", "--no-browser"]


def enable():
    cmd = run_command()
    if sys.platform == "win32":
        import winreg
        line = subprocess.list2cmdline(cmd)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "Miles", 0, winreg.REG_SZ, line)
        return "Starts when you sign in to Windows."
    if sys.platform == "darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        plist.parent.mkdir(parents=True, exist_ok=True)
        args = "\n".join(f"    <string>{_xml(a)}</string>" for a in cmd)
        log = paths.logs_dir() / "launchd.log"
        plist.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array>
{args}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardOutPath</key><string>{_xml(str(log))}</string>
  <key>StandardErrorPath</key><string>{_xml(str(log))}</string>
</dict></plist>
""", encoding="utf-8")
        return "Starts when you log in to your Mac."
    unit_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit = unit_dir / "miles.service"
    unit.write_text(f"""[Unit]
Description=Miles personal assistant
After=network-online.target

[Service]
ExecStart={' '.join(_sh(a) for a in cmd)}
Environment=MILES_HOME={paths.home()}
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
""", encoding="utf-8")
    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        subprocess.run(["systemctl", "--user", "enable", "miles.service"], capture_output=True)
        linger = subprocess.run(["loginctl", "enable-linger"], capture_output=True)
        if linger.returncode == 0:
            return "Starts when this computer starts."
        return "Starts when you log in."
    return "Couldn't find systemd; start Miles yourself after a reboot."


def start_background():
    """Start the installed Miles detached from this process."""
    if sys.platform == "darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        if plist.exists():
            uid = os.getuid()
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist)], capture_output=True)
            if subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], capture_output=True).returncode == 0:
                return
    if sys.platform.startswith("linux") and shutil.which("systemctl"):
        if subprocess.run(["systemctl", "--user", "restart", "miles.service"], capture_output=True).returncode == 0:
            return
    _spawn(run_command())


def _spawn(cmd):
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "close_fds": True}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # detached, new group, no window
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)


def is_enabled():
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, "Miles")
            return True
        except OSError:
            return False
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist").exists()
    return (Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user" / "miles.service").exists()


def disable():
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, "Miles")
        except OSError:
            pass
    elif sys.platform == "darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(plist)], capture_output=True)
        plist.unlink(missing_ok=True)
    else:
        subprocess.run(["systemctl", "--user", "disable", "--now", "miles.service"], capture_output=True)
        unit = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user" / "miles.service"
        unit.unlink(missing_ok=True)


def _xml(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _sh(s):
    return s if all(c.isalnum() or c in "/._-:" for c in s) else '"' + s.replace('"', '\\"') + '"'
