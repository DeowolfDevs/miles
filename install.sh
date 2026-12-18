#!/usr/bin/env bash
# M.I.L.E.S. installer for a new Ubuntu (or Debian-based) server.
#
#   curl -fsSL https://raw.githubusercontent.com/DeowolfDevs/miles/main/install.sh | sudo bash
#
# Run it with sudo from the account Miles should run as (not as root itself). It:
#   1. installs Tailscale (if missing) and signs this server in
#   2. installs Docker (for the optional photo and document apps)
#   3. downloads the latest Miles, installs it for your account and starts it at boot
#   4. shows a QR code: scan it with a phone that has Tailscale on, and finish setup there
set -euo pipefail

say()  { printf '\n\033[1;32m==>\033[0m %s\n' "$*"; }
die()  { printf '\n\033[1;31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run it with sudo:  curl -fsSL https://raw.githubusercontent.com/DeowolfDevs/miles/main/install.sh | sudo bash"
USER_NAME="${SUDO_USER:-}"
[ -n "$USER_NAME" ] && [ "$USER_NAME" != "root" ] || die "Run it with sudo from your normal account (not as root itself), so Miles runs as you."
command -v apt-get >/dev/null || die "This installer is for Ubuntu or other Debian-based systems."
[ "$(uname -m)" = "x86_64" ] || die "Miles's ready-made build is for 64-bit Intel/AMD (x86_64). This is $(uname -m)."
USER_ID="$(id -u "$USER_NAME")"
USER_HOME="$(getent passwd "$USER_NAME" | cut -d: -f6)"
as_user() { sudo -u "$USER_NAME" env HOME="$USER_HOME" XDG_RUNTIME_DIR="/run/user/$USER_ID" "$@"; }

say "Installing what Miles needs (Docker, QR codes)…"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q curl ca-certificates qrencode docker.io docker-compose-v2
systemctl enable --now docker
usermod -aG docker "$USER_NAME"

if ! command -v tailscale >/dev/null; then
  say "Installing Tailscale (the private network your phones use to reach Miles)…"
  curl -fsSL https://tailscale.com/install.sh | sh
fi
if ! tailscale ip -4 >/dev/null 2>&1; then
  say "Sign this server in to Tailscale: open the link below on your phone or computer."
  tailscale up
fi
TS_IP="$(tailscale ip -4 | head -1)"

say "Downloading the latest Miles…"
BIN_DIR="$USER_HOME/.local/share/miles/bin"
as_user mkdir -p "$BIN_DIR"
TMP="$(mktemp)"
curl -fL --progress-bar -o "$TMP" https://github.com/DeowolfDevs/miles/releases/latest/download/miles-linux
install -o "$USER_NAME" -m 0755 "$TMP" "$BIN_DIR/miles"
rm -f "$TMP"

say "Starting Miles for $USER_NAME (and at every boot)…"
loginctl enable-linger "$USER_NAME"
# Miles's background service needs Docker access (only for the optional photo/document apps). Restarting the
# user's service manager gives it that now, but on a computer with a desktop it also ends the desktop session,
# so only do it when nobody is logged in at a screen. Otherwise Docker access arrives at the next login/reboot.
GRAPHICAL=""
for s in $(loginctl list-sessions --no-legend 2>/dev/null | awk -v u="$USER_NAME" '$3 == u {print $1}'); do
  case "$(loginctl show-session "$s" -p Type --value 2>/dev/null)" in x11|wayland|mir) GRAPHICAL=1 ;; esac
done
if [ -z "$GRAPHICAL" ]; then
  systemctl restart "user@$USER_ID.service" 2>/dev/null || systemctl start "user@$USER_ID.service"
else
  systemctl start "user@$USER_ID.service" 2>/dev/null || true
  NEED_RELOGIN=1
fi
for _ in $(seq 1 20); do [ -S "/run/user/$USER_ID/bus" ] && break; sleep 1; done
as_user "$BIN_DIR/miles" service-install

LINK="$(as_user "$BIN_DIR/miles" setup-link | grep -m1 -o "http://$TS_IP:[0-9]*/?k=[A-Za-z0-9_-]*" || true)"
[ -n "$LINK" ] || die "Miles started but no setup link was found. Run:  $BIN_DIR/miles setup-link"

say "Almost done! Finish setting up Miles on your phone:"
echo "  1. Make sure Tailscale is on on your phone (same account as this server)."
echo "  2. Scan this code with the phone's camera:"
echo
qrencode -t ANSIUTF8 -m 2 "$LINK"
echo "  Or open this link on any device on your Tailscale:"
echo "  $LINK"
echo
echo "  Keep it private: it opens Miles's settings. Lost it? Run:  $BIN_DIR/miles setup-link"
if [ -n "${NEED_RELOGIN:-}" ]; then
  echo
  echo "  Note: log out and back in (or restart) sometime before installing the optional photo and document apps,"
  echo "  so Miles can use Docker. Everything else works now."
fi
