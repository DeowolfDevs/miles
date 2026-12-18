"""Installing Immich and Paperless-ngx on the family's Ubuntu server, and connecting Miles to them.

The one step that needs the admin password is `sudo miles server-setup` (see setup_server below): it installs
Docker from Ubuntu's own packages and lets Miles's user run it. After that, everything here runs as Miles's
own user, as fixed steps (the AI never runs commands):

    Install Immich      writes compose files into <data folder>/immich, starts it, creates the admin account,
                        makes a read-only API key (asset.read, asset.view) and connects photos.py
    Install Paperless   same for <data folder>/paperless, with an API token for paperless.py
    Update              docker compose pull + up -d for whatever is installed

Photos and documents live in the data folder (default ~/miles-server), so they're easy to put on a big drive
and to back up.
"""

import json
import logging
import os
import secrets
import shutil
import string
import subprocess
import threading
import time
from pathlib import Path

from . import clock, config, net, paths

log = logging.getLogger("miles.homeserver")

IMMICH_FILES = "https://github.com/immich-app/immich/releases/latest/download/"
IMMICH_PORT, PAPERLESS_PORT = 2283, 8000
_jobs = {}                      # name -> {"state": running|done|failed, "log": [...], "result": {...}}
_lock = threading.Lock()


class SetupError(Exception):
    pass


# --- what's here --------------------------------------------------------------------

def data_dir():
    d = (config.load().get("homeserver") or {}).get("data_dir") or str(Path.home() / "miles-server")
    return Path(d).expanduser()


def memory_gb():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return round(int(line.split()[1]) / 1024 / 1024, 1)
    except OSError:
        pass
    return None


def free_gb(path):
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return round(shutil.disk_usage(p).free / 1e9, 1)
    except OSError:
        return None


def _run(cmd, cwd=None, timeout=1800, log_to=None):
    if log_to is not None:
        log_to.append("$ " + " ".join(cmd))
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise SetupError(f"{cmd[0]} isn't installed.") from None
    except subprocess.TimeoutExpired:
        raise SetupError(f"{' '.join(cmd[:3])} took too long.") from None
    out = (p.stdout + p.stderr).strip()
    if log_to is not None and out:
        log_to.extend(out.splitlines()[-12:])
    if p.returncode != 0:
        raise SetupError(out.splitlines()[-1] if out else f"{cmd[0]} failed")
    return out


def docker_ready():
    """(ok, plain explanation)."""
    if not shutil.which("docker"):
        return False, "Docker isn't installed. On the server run: sudo miles server-setup"
    try:
        _run(["docker", "info"], timeout=20)
    except SetupError as e:
        if "permission denied" in str(e).lower():
            return False, ("Miles isn't allowed to use Docker yet. Run sudo miles server-setup, then restart the "
                           "server (or log out and back in).")
        return False, f"Docker isn't running ({e}). Try: sudo systemctl start docker"
    try:
        _run(["docker", "compose", "version"], timeout=20)
    except SetupError:
        return False, "Docker Compose is missing. Run: sudo miles server-setup"
    return True, "Docker is ready."


def installed(name):
    return (data_dir() / name / "docker-compose.yml").exists()


def status():
    ok, why = docker_ready() if sys_is_linux() else (False, "The home server tools are for Ubuntu.")
    mem = memory_gb()
    return {"linux": sys_is_linux(), "docker": ok, "docker_note": why, "memory_gb": mem,
            "data_dir": str(data_dir()), "free_gb": free_gb(data_dir()),
            "immich": installed("immich"), "paperless": installed("paperless"),
            "face_recognition": mem is None or mem >= 12,
            "jobs": {k: {"state": v["state"], "log": v["log"][-40:], "result": v.get("result", {})} for k, v in _jobs.items()},
            "admin": admin_logins()}


def sys_is_linux():
    import sys
    return sys.platform.startswith("linux")


# --- admin logins (shown on the settings page so they can be written down) ----------------

def admin_logins():
    try:
        return json.loads(config.secret("server_admin") or "{}")
    except ValueError:
        return {}


def _save_admin(name, data):
    logins = admin_logins()
    logins[name] = data
    config.set_secret("server_admin", json.dumps(logins))


def _password(n=20):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


# --- jobs ------------------------------------------------------------------------------

def start(name, **kw):
    """Run an install/update in the background. The settings page polls status()."""
    fn = {"immich": install_immich, "paperless": install_paperless, "update": update_all}[name]
    with _lock:
        if _jobs.get(name, {}).get("state") == "running":
            return False
        job = _jobs[name] = {"state": "running", "log": [], "started": time.time()}

    def run():
        try:
            job["result"] = fn(job["log"], **kw) or {}
            job["state"] = "done"
        except Exception as e:      # shown on the page in plain words
            log.exception("%s failed", name)
            job["log"].append(f"✗ {e}")
            job["state"] = "failed"
    threading.Thread(target=run, name=f"install-{name}", daemon=True).start()
    return True


def _wait_http(url, out, seconds=600, ok=lambda body: True):
    """Wait until the service answers. Any reply below 500 (even "please log in") means it's up."""
    out.append(f"Waiting for {url} …")
    deadline = time.time() + seconds
    last = ""
    while time.time() < deadline:
        try:
            body, _ = net.request("GET", url, raw=True, timeout=10)
            if ok(body):
                return body
        except net.HttpError as e:
            if e.status < 500:
                return b""
            last = f"HTTP {e.status}"
        except Exception as e:      # still starting
            last = str(e)[:80]
        time.sleep(5)
    raise SetupError(f"{url} didn't come up in time ({last}). Check: docker compose logs")


def _env_lines(values):
    return "".join(f"{k}={v}\n" for k, v in values.items())


def _uid_gid():
    return os.getuid(), os.getgid()


# --- Immich ------------------------------------------------------------------------------

def install_immich(out):
    ok, why = docker_ready()
    if not ok:
        raise SetupError(why)
    home = data_dir() / "immich"
    (home / "library").mkdir(parents=True, exist_ok=True)
    (home / "postgres").mkdir(parents=True, exist_ok=True)
    out.append(f"Folder: {home}")
    out.append("Downloading Immich's official setup files …")
    compose, _ = net.request("GET", IMMICH_FILES + "docker-compose.yml", raw=True, timeout=60)
    example, _ = net.request("GET", IMMICH_FILES + "example.env", raw=True, timeout=60)
    (home / "docker-compose.yml").write_bytes(compose)
    env_path = home / ".env"
    if not env_path.exists():
        values = {}
        for line in example.decode("utf-8", "replace").splitlines():    # Immich's own defaults (e.g. IMMICH_VERSION=v3)
            k, sep, v = line.partition("=")
            if sep and not k.strip().startswith("#"):
                values[k.strip()] = v.strip()
        values.update({"UPLOAD_LOCATION": str(home / "library"), "DB_DATA_LOCATION": str(home / "postgres"),
                       "TZ": config.load().get("timezone") or "UTC", "DB_PASSWORD": _password(24)})
        env_path.write_text(_env_lines(values))
        os.chmod(env_path, 0o600)
    services = []
    if not (memory_gb() is None or memory_gb() >= 12):
        services = ["immich-server", "redis", "database"]
        out.append(f"This server has {memory_gb()} GB of memory, so face recognition and smart search are left off "
                   "(they need about 6 GB on their own). Photos, albums, favorites and the slideshow all work.")
    out.append("Starting Immich (the first download is a few GB and can take a while) …")
    _run(["docker", "compose", "pull"] + services, cwd=home, log_to=out, timeout=3600)
    _run(["docker", "compose", "up", "-d"] + services, cwd=home, log_to=out)
    base = f"http://127.0.0.1:{IMMICH_PORT}"
    _wait_http(f"{base}/api/server/ping", out, ok=lambda body: b"pong" in body)

    logins = admin_logins().get("immich") or {}
    email = logins.get("email") or f"admin@{(config.load().get('family_name') or 'family').split()[-1].lower()}.home"
    password = logins.get("password") or _password()
    try:
        net.request("POST", f"{base}/api/auth/admin-sign-up", json_body={"email": email, "password": password, "name": "Admin"},
                    timeout=30)
        out.append("Created the Immich admin account.")
    except net.HttpError as e:
        if e.status != 400:     # 400: an admin already exists
            raise SetupError(f"Couldn't create the Immich admin ({e.status}).") from None
        if not logins:
            raise SetupError("Immich already has an admin account that Miles didn't make. Make a read-only API key in "
                             "Immich (asset.read, asset.view) and paste it in the Photos box instead.") from None
    _save_admin("immich", {"url": f"http://{_lan_host()}:{IMMICH_PORT}", "email": email, "password": password})
    token = net.request("POST", f"{base}/api/auth/login", json_body={"email": email, "password": password}, timeout=30)["accessToken"]
    key = net.request("POST", f"{base}/api/api-keys", json_body={"name": "Miles (read-only)", "permissions": ["asset.read", "asset.view"]},
                      headers={"Authorization": f"Bearer {token}"}, timeout=30)["secret"]
    from . import photos
    photos.connect(base, key)
    out.append("✓ Immich is running and Miles is connected (read-only).")
    return {"url": f"http://{_lan_host()}:{IMMICH_PORT}"}


# --- Paperless ----------------------------------------------------------------------------

PAPERLESS_COMPOSE = """# Paperless-ngx for MILES. Based on the official docker-compose.postgres.yml.
services:
  broker:
    image: docker.io/valkey/valkey:9-alpine
    restart: unless-stopped
    volumes:
      - ./redisdata:/data
  db:
    image: docker.io/library/postgres:18
    restart: unless-stopped
    volumes:
      - ./pgdata:/var/lib/postgresql
    environment:
      POSTGRES_DB: paperless
      POSTGRES_USER: paperless
      POSTGRES_PASSWORD: ${DB_PASSWORD}
  webserver:
    image: ghcr.io/paperless-ngx/paperless-ngx:latest
    restart: unless-stopped
    depends_on:
      - db
      - broker
    ports:
      - "8000:8000"
    volumes:
      - ./data:/usr/src/paperless/data
      - ./media:/usr/src/paperless/media
      - ./export:/usr/src/paperless/export
      - ./consume:/usr/src/paperless/consume
    env_file: docker-compose.env
    environment:
      PAPERLESS_REDIS: redis://broker:6379
      PAPERLESS_DBHOST: db
      PAPERLESS_DBENGINE: postgresql
      PAPERLESS_DBPASS: ${DB_PASSWORD}
"""


def install_paperless(out):
    ok, why = docker_ready()
    if not ok:
        raise SetupError(why)
    home = data_dir() / "paperless"
    for d in ("data", "media", "export", "consume", "pgdata", "redisdata"):
        (home / d).mkdir(parents=True, exist_ok=True)
    out.append(f"Folder: {home}")
    logins = admin_logins().get("paperless") or {}
    user, password = "admin", logins.get("password") or _password()
    uid, gid = _uid_gid()
    (home / "docker-compose.yml").write_text(PAPERLESS_COMPOSE)
    if not (home / ".env").exists():
        (home / ".env").write_text(_env_lines({"DB_PASSWORD": _password(24)}))
        os.chmod(home / ".env", 0o600)
    env = home / "docker-compose.env"
    if not env.exists():
        env.write_text(_env_lines({
            "USERMAP_UID": uid, "USERMAP_GID": gid, "PAPERLESS_TIME_ZONE": config.load().get("timezone") or "UTC",
            "PAPERLESS_OCR_LANGUAGE": "eng", "PAPERLESS_SECRET_KEY": secrets.token_urlsafe(48),
            "PAPERLESS_ADMIN_USER": user, "PAPERLESS_ADMIN_PASSWORD": password,
            "PAPERLESS_URL": f"http://{_lan_host()}:{PAPERLESS_PORT}"}))
        os.chmod(env, 0o600)
    out.append("Starting Paperless (first download takes a few minutes) …")
    _run(["docker", "compose", "pull"], cwd=home, log_to=out, timeout=3600)
    _run(["docker", "compose", "up", "-d"], cwd=home, log_to=out)
    base = f"http://127.0.0.1:{PAPERLESS_PORT}"
    _wait_http(f"{base}/api/", out, seconds=900)
    _save_admin("paperless", {"url": f"http://{_lan_host()}:{PAPERLESS_PORT}", "username": user, "password": password})
    token = net.request("POST", f"{base}/api/token/", json_body={"username": user, "password": password}, timeout=30)["token"]
    from . import paperless
    paperless.connect(base, token)
    out.append("✓ Paperless is running and Miles is connected.")
    return {"url": f"http://{_lan_host()}:{PAPERLESS_PORT}"}


def update_all(out):
    ok, why = docker_ready()
    if not ok:
        raise SetupError(why)
    done = []
    for name in ("immich", "paperless"):
        if installed(name):
            out.append(f"Updating {name.title()} …")
            _run(["docker", "compose", "pull"], cwd=data_dir() / name, log_to=out, timeout=3600)
            _run(["docker", "compose", "up", "-d"], cwd=data_dir() / name, log_to=out)
            done.append(name)
    out.append("✓ Up to date." if done else "Nothing installed yet.")
    return {"updated": done}


def _lan_host():
    """The address people use to open Immich/Paperless: Tailscale if there is one."""
    from . import pages
    return pages.tailscale_ip() or "localhost"


# --- sudo miles server-setup -----------------------------------------------------------------

def setup_server(user):
    """Run as root once: Docker from Ubuntu's packages, Docker access for Miles's user, start at boot."""
    def sh(cmd):
        print("  $ " + " ".join(cmd))
        r = subprocess.run(cmd)
        if r.returncode != 0:
            raise SetupError(f"{cmd[0]} failed (exit {r.returncode})")

    if os.geteuid() != 0:
        raise SetupError("Run this with sudo: sudo miles server-setup")
    if not user or user == "root":
        raise SetupError("Run it with sudo from the account Miles will run as (not as root itself).")
    print(f"Setting up this server for Miles (user: {user})\n")
    sh(["apt-get", "update"])
    sh(["apt-get", "install", "-y", "docker.io", "docker-compose-v2"])
    sh(["systemctl", "enable", "--now", "docker"])
    sh(["usermod", "-aG", "docker", user])
    sh(["loginctl", "enable-linger", user])      # Miles starts at boot without anyone logging in
    ts = shutil.which("tailscale")
    print("\n✓ Docker is installed and Miles can use it.")
    if not ts:
        print("\nTailscale isn't installed. Install it from tailscale.com/download/linux, then run: sudo tailscale up")
    print("\nNext: log out and back in (or restart) so Docker access takes effect, then start Miles and open the "
          "setup link it prints.")
