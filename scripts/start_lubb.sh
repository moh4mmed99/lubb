#!/usr/bin/env bash
# Runs LUBB on this PC as a server: the hub (backend, port 8000) and the web app (frontend, port 3000) start in
# the background and keep running when this window is closed, until Stop LUBB (or a restart or logout). The web
# app runs from a production build, made again only when its code has changed. Other PCs on the network open it
# at http://<this PC's address>:3000.
#
#   start_lubb.sh            start LUBB (the LUBB icon)
#   start_lubb.sh --stop     stop it (the Stop LUBB icon)
#   start_lubb.sh --install  once: put both icons on the desktop and in the app menu. Run from anywhere else
#                            (a USB stick), it first copies itself into ~/lubb/scripts/.
#
# Their messages: journalctl --user -u lubb-hub -u lubb-web -f
# LUBB_DIR: where LUBB is (default: the LUBB folder this script is in, else ~/lubb). HUB_PORT, WEB_PORT: the ports.
set -u

here=$(dirname "$(readlink -f "$0")")
if [ -n "${LUBB_DIR:-}" ]; then
  ROOT=$LUBB_DIR
elif [ -d "$here/../backend" ] && [ -d "$here/../frontend" ]; then
  ROOT=$(cd "$here/.." && pwd)
else
  ROOT=$HOME/lubb
fi
HUB_PORT=${HUB_PORT:-8000}
WEB_PORT=${WEB_PORT:-3000}
HUB_URL="http://127.0.0.1:$HUB_PORT" # the web app passes /api and /ws on to the hub

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
pause() { read -rp $'\nPress Enter to close. ' _; }
# Stops with a message, and keeps the window open so it can be read
fail() {
  printf '\n\033[1;31m%s\033[0m\n' "$*"
  pause
  exit 1
}
running() { systemctl --user is-active --quiet "$1"; }
listening() { [ -n "$(ss -Htln "sport = :$1")" ]; }

install_icons() {
  local script="$ROOT/scripts/start_lubb.sh" apps="$HOME/.local/share/applications" desktop
  [ -d "$ROOT/backend" ] && [ -d "$ROOT/frontend" ] || fail "LUBB isn't in $ROOT. If it's somewhere else: LUBB_DIR=<its folder> bash $0 --install"
  if [ "$(readlink -f "$0")" != "$(readlink -f "$script")" ]; then
    mkdir -p "$ROOT/scripts" && cp "$0" "$script" || fail "Couldn't copy the script into $ROOT/scripts."
  fi
  chmod +x "$script"
  desktop=$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")
  mkdir -p "$apps"
  launcher() { # file, name, Arabic name, what it does, in Arabic, option, icon
    cat > "$apps/$1.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=$2
Name[ar]=$3
Comment=$4
Comment[ar]=$5
Exec="$script"$6
Icon=$7
Terminal=true
Categories=Office;
EOF
    chmod +x "$apps/$1.desktop"
    if [ -d "$desktop" ]; then
      cp "$apps/$1.desktop" "$desktop/"
      gio set "$desktop/$1.desktop" metadata::trusted true 2>/dev/null # Ubuntu: launch it without asking first
    fi
  }
  launcher lubb "LUBB" "لُبّ" "Start LUBB: the hub and the web app" "تشغيل نظام لُبّ" "" audio-input-microphone
  launcher lubb-stop "Stop LUBB" "إيقاف لُبّ" "Stop the LUBB hub and web app" "إيقاف نظام لُبّ" " --stop" process-stop
  echo "Installed: $script"
  echo "Icons LUBB and Stop LUBB: on the desktop ($desktop) and in the app menu."
}

# Where other PCs open LUBB: this PC's network addresses (not Docker's or other virtual ones)
addresses() {
  echo "  On this PC:      http://localhost:$WEB_PORT"
  ip -4 -o addr show scope global | awk '$2 !~ /^(docker|br-|veth|virbr)/ { sub("/.*", "", $4); print $4 }' |
    while read -r ip; do echo "  From other PCs:  http://$ip:$WEB_PORT"; done
  if grep -qs '^ENABLED=yes' /etc/ufw/ufw.conf; then
    echo "  (This PC's firewall is on. If another PC can't open it, run once here: sudo ufw allow $WEB_PORT/tcp)"
  fi
}

case "${1:-}" in
  --install)
    install_icons
    exit
    ;;
  --stop)
    if running lubb-hub || running lubb-web; then
      systemctl --user stop lubb-web lubb-hub
      say "LUBB has stopped."
    else
      say "LUBB wasn't running."
    fi
    pause
    exit
    ;;
esac

cd "$ROOT" 2>/dev/null || fail "LUBB isn't in $ROOT."
if running lubb-hub && running lubb-web; then
  say "LUBB is already running. Open it at:"
  addresses
  pause
  exit
fi

[ -x backend/venv/bin/uvicorn ] || fail "The hub isn't installed (no backend/venv): see the README, Getting started on Ubuntu, step 3."
env_file=()
if [ -f backend/.env ]; then
  env_file=(--env-file .env)
else
  say "No backend/.env, so the hub runs without the AI (README: Connecting the two PCs, step 4)."
fi
if [ ! -d frontend/node_modules ]; then
  say "Installing the web app (first start only)…"
  (cd frontend && npm install) || fail "npm install failed: see the messages above."
fi
for part in "lubb-hub:$HUB_PORT" "lubb-web:$WEB_PORT"; do
  port=${part#*:}
  ! running "${part%:*}" && listening "$port" &&
    fail "Port $port is taken by another program (LUBB started by hand, in a terminal?). Stop that first."
done

# Built again when the web app's code (or the hub's address) changed since the last build
needs_build() {
  [ -f frontend/.next/BUILD_ID ] || return 0
  [ "$(cat frontend/.next/lubb-hub-url 2>/dev/null)" = "$HUB_URL" ] || return 0
  [ -n "$(cd frontend && find app components lib i18n public package.json package-lock.json next.config.mjs \
    postcss.config.mjs jsconfig.json -newer .next/BUILD_ID -print -quit 2>/dev/null)" ]
}
if ! running lubb-web && needs_build; then
  say "Building the web app (only after an update, takes a minute or two)…"
  (cd frontend && HUB_URL=$HUB_URL npm run build) || fail "The build failed: see the messages above. It needs the internet (it downloads the fonts)."
  echo "$HUB_URL" > frontend/.next/lubb-hub-url
fi

# Each part runs as a background service of this user (systemd), restarted if it crashes
run() { # unit, folder, command…
  local unit=$1 dir=$2
  shift 2
  systemctl --user stop "$unit" 2>/dev/null # one caught between restarts after a crash
  systemctl --user reset-failed "$unit" 2>/dev/null
  systemd-run --user --quiet --collect --unit="$unit" --working-directory="$ROOT/$dir" --setenv=PATH="$PATH" \
    --setenv=HUB_URL="$HUB_URL" -p Restart=on-failure -p RestartSec=5 "$@"
}
# Waits until a part answers; if it fails to start, shows its last messages and stops LUBB
ready() { # unit, url, name
  for ((i = 0; i < 60; i++)); do
    curl -s -o /dev/null --max-time 30 "$2" && return 0
    running "$1" || break
    sleep 1
  done
  journalctl --user -u "$1" -n 25 --no-pager -o cat
  systemctl --user stop lubb-web lubb-hub 2>/dev/null
  fail "$3 didn't start: see its messages above."
}
if ! running lubb-hub; then
  say "Starting the hub (port $HUB_PORT)…"
  run lubb-hub backend "$ROOT/backend/venv/bin/uvicorn" app.main:app "${env_file[@]}" --port "$HUB_PORT"
fi
ready lubb-hub "$HUB_URL/api/health" "The hub"
if ! running lubb-web; then
  say "Starting the web app (port $WEB_PORT)…"
  run lubb-web frontend "$(command -v npm)" start -- --port "$WEB_PORT" --hostname 0.0.0.0
fi
ready lubb-web "http://127.0.0.1:$WEB_PORT" "The web app"

say "LUBB is running. Open it at:"
addresses
echo
echo "You can close this window: LUBB keeps running until Stop LUBB (or until this PC restarts or logs out)."
echo "Its messages: journalctl --user -u lubb-hub -u lubb-web -f"
pause
