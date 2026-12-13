#!/bin/bash
# Bartendro party hotspot: when no known Wi-Fi is in range at boot, the Pi's built-in Wi-Fi becomes
# an open network named after the bot, for the bot's own tablet. Every web address opens the menu;
# nothing is routed to the internet.
# Plan: docs/plans/2026-12-12-offline-party-network-and-clock.md. Run once, as root, on the Pi:
#
#   sudo deploy/pi/setup-hotspot.sh            # set up (safe to run again)
#   sudo deploy/pi/setup-hotspot.sh --no-boot  # set up, but never start it at boot (testing)
#   sudo deploy/pi/setup-hotspot.sh --remove   # undo
#
# Try it without losing the Pi (over SSH, its Wi-Fi is the hotspot meanwhile): the hotspot for 3
# minutes, then back to the home Wi-Fi:
#   sudo systemd-run --on-active=1 sh -c 'nmcli connection up bartendro-hotspot; sleep 180; nmcli connection down bartendro-hotspot' 
#
# Then, by hand:  sudo nmcli connection up bartendro-hotspot   (and "down" to go back to Wi-Fi)
#
# What it installs:
# - NetworkManager connection "bartendro-hotspot": access point on the built-in Wi-Fi, open (no
#   password - security comes before any public release), 10.42.0.1/24; NetworkManager's own
#   dnsmasq hands out addresses.
# - dnsmasq drop-in: every name resolves to the bot, so any address (bartendro.com...) opens the menu.
# - NetworkManager dispatcher script: while the hotspot is up, port 80 on it goes to the web app
#   (8080), so devices' "is there internet?" checks reach the app, which gives the internet's
#   answers (no "sign in to network" banner on the bot's tablet); and nothing is routed between
#   the hotspot and any other network the Pi is on (NetworkManager's shared mode would).
# - bartendro-network.service: at boot, waits up to 30 s for a known Wi-Fi network; if none
#   connects, starts the hotspot.
set -euo pipefail

NAME=bartendro-hotspot
ADDRESS=10.42.0.1
PORT=8080
WAIT=30
CONFIG=/etc/bartendro/bartendro.toml
DNSMASQ=/etc/NetworkManager/dnsmasq-shared.d/bartendro.conf
DISPATCHER=/etc/NetworkManager/dispatcher.d/90-bartendro-hotspot
FALLBACK=/usr/local/sbin/bartendro-network-fallback
UNIT=/etc/systemd/system/bartendro-network.service

[ "$(id -u)" = 0 ] || { echo "run as root (sudo $0)" >&2; exit 1; }

if [ "${1:-}" = "--remove" ]; then
    systemctl disable --now bartendro-network.service 2>/dev/null || true
    nmcli connection down "$NAME" 2>/dev/null || true
    nmcli connection delete "$NAME" 2>/dev/null || true
    rm -f "$DNSMASQ" "$DISPATCHER" "$FALLBACK" "$UNIT"
    nft delete table ip bartendro 2>/dev/null || true
    systemctl daemon-reload
    echo "hotspot removed"
    exit 0
fi

# The built-in Wi-Fi (brcmfmac), by hardware address: a USB adapter can take the name wlan0.
DEVICE=""
for d in /sys/class/net/*; do
    if [ -e "$d/phy80211" ] && [ "$(basename "$(readlink -f "$d/device/driver")")" = brcmfmac ]; then
        DEVICE=$(basename "$d")
    fi
done
[ -n "$DEVICE" ] || { echo "no built-in Wi-Fi (brcmfmac) found" >&2; exit 1; }
MAC=$(cat "/sys/class/net/$DEVICE/address")

# The network's name: the bot's name from its config file.
SSID=$(python3 - "$CONFIG" <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], "rb") as f:
        print(str(tomllib.load(f).get("name", "Bartendro"))[:32])
except OSError:
    print("Bartendro")
EOF
)

command -v nft >/dev/null || { apt-get update -q && apt-get install -y -q nftables; }

# The connection (recreated, so a changed name or address takes effect).
nmcli connection delete "$NAME" >/dev/null 2>&1 || true
nmcli connection add type wifi con-name "$NAME" ifname "$DEVICE" ssid "$SSID" \
    802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 \
    802-11-wireless.mac-address "$MAC" \
    ipv4.method shared ipv4.addresses "$ADDRESS/24" ipv6.method disabled \
    connection.autoconnect no >/dev/null

mkdir -p "$(dirname "$DNSMASQ")"
cat > "$DNSMASQ" <<EOF
# Bartendro hotspot: every name is the bot, so any address opens the menu.
address=/#/$ADDRESS
EOF

cat > "$DISPATCHER" <<EOF
#!/bin/sh
# Bartendro: while the hotspot is up, port 80 on it goes to the web app ($PORT), and nothing is
# routed between it and other networks.
[ "\$CONNECTION_ID" = "$NAME" ] || exit 0
case "\$2" in
    up)
        nft delete table ip bartendro 2>/dev/null
        nft -f - <<NFT
table ip bartendro {
    chain prerouting {
        type nat hook prerouting priority dstnat;
        iifname "\$DEVICE_IFACE" tcp dport 80 redirect to :$PORT
    }
    chain forward {
        # NetworkManager's shared mode routes the hotspot to whatever else the Pi is on (it
        # masquerades): drop all of that, before its own rules - the hotspot reaches the bot only
        type filter hook forward priority filter - 10;
        iifname "\$DEVICE_IFACE" counter drop
        oifname "\$DEVICE_IFACE" counter drop
    }
}
NFT
        ;;
    down) nft delete table ip bartendro 2>/dev/null ;;
esac
exit 0
EOF
chmod 755 "$DISPATCHER"

cat > "$FALLBACK" <<EOF
#!/bin/sh
# Bartendro: at boot, wait up to $WAIT s for a known Wi-Fi network on $DEVICE; else start the hotspot.
i=0
while [ \$i -lt $WAIT ]; do
    state=\$(nmcli -t -f GENERAL.STATE device show "$DEVICE" 2>/dev/null | cut -d: -f2)
    case "\$state" in 100*) logger -t bartendro "Wi-Fi connected: no hotspot"; exit 0 ;; esac
    sleep 1
    i=\$((i + 1))
done
logger -t bartendro "no known Wi-Fi after $WAIT s: starting the hotspot"
nmcli connection up "$NAME"
EOF
chmod 755 "$FALLBACK"

cat > "$UNIT" <<EOF
[Unit]
Description=Bartendro: start the party hotspot when no known Wi-Fi is in range
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Type=oneshot
ExecStart=$FALLBACK

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
if [ "${1:-}" = "--no-boot" ]; then
    systemctl disable bartendro-network.service >/dev/null 2>&1 || true
    echo "not started at boot (--no-boot)"
else
    systemctl enable bartendro-network.service >/dev/null
fi

echo "hotspot \"$SSID\" on $DEVICE ($MAC), $ADDRESS"
[ "${1:-}" = "--no-boot" ] || echo "starts at boot when no known Wi-Fi connects in $WAIT s"
echo "now: sudo nmcli connection up $NAME    back: sudo nmcli connection down $NAME"
