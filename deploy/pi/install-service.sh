#!/bin/bash
# Bartendro: start the web app at boot (systemd service "bartendro-web"), as the user who runs
# this script, from this checkout's .venv. Run once, as root, on the Pi, after docs/pi-setup.md
# steps 1-5 (serial, I2C, install, config and database):
#
#   sudo deploy/pi/install-service.sh            # install, start now and at every boot (safe to run again)
#   sudo deploy/pi/install-service.sh --remove   # stop it and undo
#
# Then:   systemctl status bartendro-web     journalctl -u bartendro-web -f     sudo systemctl restart bartendro-web
#
# If the router or dispensers don't answer at start-up the app exits; systemd tries again every
# 15 s, for as long as it takes (e.g. the 24 V supply switched on after the Pi).
set -euo pipefail

UNIT=/etc/systemd/system/bartendro-web.service

[ "$(id -u)" = 0 ] || { echo "run as root (sudo $0)" >&2; exit 1; }

if [ "${1:-}" = "--remove" ]; then
    systemctl disable --now bartendro-web.service 2>/dev/null || true
    rm -f "$UNIT"
    systemctl daemon-reload
    echo "bartendro-web service removed"
    exit 0
fi

REPO=$(cd "$(dirname "$0")/../.." && pwd)
RUN_AS=${SUDO_USER:-}
[ -n "$RUN_AS" ] && [ "$RUN_AS" != root ] || { echo "run with sudo from your own account (the app runs as you)" >&2; exit 1; }
[ -x "$REPO/.venv/bin/bartendro-web" ] || { echo "no $REPO/.venv/bin/bartendro-web: see docs/pi-setup.md, step 3" >&2; exit 1; }
for group in dialout i2c gpio; do
    id -nG "$RUN_AS" | tr ' ' '\n' | grep -qx "$group" || echo "warning: $RUN_AS is not in group $group (docs/pi-setup.md, step 3)" >&2
done

# Stop the service's own copy first, so that anything still running after it was started by hand
# (the old start script's copy): it holds the serial port.
systemctl stop bartendro-web.service 2>/dev/null || true
pkill -u "$RUN_AS" -f "^[^ ]*python[^ ]* [^ ]*/bartendro-web" 2>/dev/null && echo "stopped a bartendro-web started by hand" || true

cat > "$UNIT" <<EOF
[Unit]
Description=Bartendro web app
After=network.target
StartLimitIntervalSec=0

[Service]
User=$RUN_AS
# read the system journal (Admin > Log > the Pi's system log)
SupplementaryGroups=systemd-journal
WorkingDirectory=$REPO
ExecStart=$REPO/.venv/bin/bartendro-web
Restart=always
RestartSec=15
# time to let a pour in progress finish (the app waits up to 20 s), stop the pumps and close
# the hardware connection
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable bartendro-web.service >/dev/null
systemctl restart bartendro-web.service
echo "bartendro-web: running as $RUN_AS from $REPO, starts at boot"
echo "log: journalctl -u bartendro-web -f"
