#!/bin/bash
# Bartendro party hotspot: the Pi's built-in Wi-Fi is always an open network named after the bot,
# for the bot's own tablet. Every web address opens the menu; nothing is routed to the internet.
# Home Wi-Fi (internet time, updates, SSH) goes on a USB Wi-Fi adapter when one is plugged in;
# without one, SSH in over the hotspot (join it, then ssh <user>@10.42.0.1) or Ethernet.
# Plan: docs/plans/2026-12-12-offline-party-network-and-clock.md. Run once, as root, on the Pi:
#
#   sudo deploy/pi/setup-hotspot.sh            # set up, hotspot from every boot (safe to run again)
#   sudo deploy/pi/setup-hotspot.sh --no-boot  # set up, but start it only by hand (testing)
#   sudo deploy/pi/setup-hotspot.sh --remove   # undo: the built-in Wi-Fi joins known networks again
#
# By hand:  sudo nmcli connection up bartendro-hotspot   (and "down")
#
# What it does:
# - NetworkManager connection "bartendro-hotspot": access point on the built-in Wi-Fi (by its
#   hardware address: a USB adapter can take the name wlan0), open (no password - security comes
#   before any public release), 10.42.0.1/24; NetworkManager's own dnsmasq hands out addresses.
#   It connects by itself at boot.
# - Wi-Fi networks the Pi knows (like the one Raspberry Pi Imager sets up) are barred from the
#   built-in Wi-Fi and untied from any wlanN name, so they connect on a USB Wi-Fi adapter when one
#   is plugged in, with their saved password. One tied to another adapter's address is left alone.
# - Warns if, once the hotspot is up, there'd be no other way in (no Ethernet link, no adapter
#   with a known network): then only the hotspot itself, ssh <user>@10.42.0.1.
# - dnsmasq drop-in: every name resolves to the bot, so any address (bartendro.com...) opens the menu.
# - NetworkManager dispatcher script: while the hotspot is up, port 80 on it goes to the web app
#   (8080), so devices' "is there internet?" checks reach the app, which gives the internet's
#   answers (no "sign in to network" banner on the bot's tablet); and nothing is routed between
#   the hotspot and any other network the Pi is on (NetworkManager's shared mode would).
set -euo pipefail

NAME=bartendro-hotspot
ADDRESS=10.42.0.1
PORT=8080
WAIT=30
CONFIG=/etc/bartendro/bartendro.toml
DNSMASQ=/etc/NetworkManager/dnsmasq-shared.d/bartendro.conf
DISPATCHER=/etc/NetworkManager/dispatcher.d/90-bartendro-hotspot
# The boot-time fallback of the first version (hotspot only when no known Wi-Fi), removed now
OLD_FALLBACK=/usr/local/sbin/bartendro-network-fallback
OLD_UNIT=/etc/systemd/system/bartendro-network.service

[ "$(id -u)" = 0 ] || { echo "run as root (sudo $0)" >&2; exit 1; }

# The built-in Wi-Fi (brcmfmac), by hardware address: a USB adapter can take the name wlan0.
DEVICE=""
for d in /sys/class/net/*; do
    if [ -e "$d/phy80211" ] && [ "$(basename "$(readlink -f "$d/device/driver")")" = brcmfmac ]; then
        DEVICE=$(basename "$d")
    fi
done
[ -n "$DEVICE" ] || { echo "no built-in Wi-Fi (brcmfmac) found" >&2; exit 1; }
# Its permanent address: ".../address" is the one in use, and NetworkManager gives an idle Wi-Fi
# device a random one while it scans. A profile tied to that would never start.
MAC=$(tr a-f A-F < "/sys/class/net/$DEVICE/phy80211/macaddress")

# The other ways in: USB Wi-Fi adapters, and Ethernet ports with a cable in (link up). Virtual
# devices (no "device" link: docker, bridges) don't count.
ADAPTERS=""
ETHERNET=""
for d in /sys/class/net/*; do
    n=$(basename "$d")
    [ "$n" = "$DEVICE" ] || [ ! -e "$d/device" ] && continue
    if [ -e "$d/phy80211" ]; then
        ADAPTERS="$ADAPTERS $n"
    elif [ "$(cat "$d/type" 2>/dev/null)" = 1 ] && [ "$(cat "$d/carrier" 2>/dev/null)" = 1 ]; then
        ETHERNET="$ETHERNET $n"
    fi
done
ADAPTERS=${ADAPTERS# }
ETHERNET=${ETHERNET# }

# Wi-Fi client connections, one per line: name, tied-to MAC, tied-to device, barred MACs
# (separated by \x1f: a tab would merge empty fields in "read")
wifi_clients() {
    nmcli -t -f NAME,TYPE connection show | sed -n 's/:802-11-wireless$//p' | while read -r c; do
        [ "$c" = "$NAME" ] && continue
        [ "$(nmcli -g 802-11-wireless.mode connection show "$c")" = ap ] && continue
        printf '%s\x1f%s\x1f%s\x1f%s\n' "$c" \
            "$(nmcli -g 802-11-wireless.mac-address connection show "$c" | tr -d '\\' | tr a-f A-F)" \
            "$(nmcli -g connection.interface-name connection show "$c")" \
            "$(nmcli -g 802-11-wireless.mac-address-blacklist connection show "$c" | tr -d '\\' | tr a-f A-F)"
    done
}

if [ "${1:-}" = "--remove" ]; then
    systemctl disable --now bartendro-network.service 2>/dev/null || true
    nmcli connection down "$NAME" 2>/dev/null || true
    nmcli connection delete "$NAME" 2>/dev/null || true
    rm -f "$DNSMASQ" "$DISPATCHER" "$OLD_FALLBACK" "$OLD_UNIT"
    nft delete table ip bartendro 2>/dev/null || true
    systemctl daemon-reload
    wifi_clients | while IFS=$'\x1f' read -r c mac ifname barred; do
        if [ "$mac" = "$MAC" ] || [ "$ifname" = "$DEVICE" ]; then
            nmcli connection modify "$c" connection.autoconnect yes && echo "\"$c\" connects by itself again"
        elif [[ "$barred" == *"$MAC"* ]]; then
            nmcli connection modify "$c" -802-11-wireless.mac-address-blacklist "$MAC" && echo "\"$c\" may use the built-in Wi-Fi again"
        fi
    done
    echo "hotspot removed"
    exit 0
fi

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

# nft: the firewall table below. dnsmasq: NetworkManager's shared mode hands out addresses with it
# (in Bookworm Lite; Trixie Lite may not have it).
missing=""
command -v nft >/dev/null || missing="$missing nftables"
command -v dnsmasq >/dev/null || missing="$missing dnsmasq-base"
[ -z "$missing" ] || { apt-get update -q && apt-get install -y -q $missing; }

# The connection (recreated, so a changed name or address takes effect). Tied to the built-in Wi-Fi
# by hardware address only: wlan0 and wlan1 can swap from one boot to the next.
nmcli connection delete "$NAME" >/dev/null 2>&1 || true
nmcli connection add type wifi con-name "$NAME" ifname "*" ssid "$SSID" \
    802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 \
    802-11-wireless.mac-address "$MAC" \
    ipv4.method shared ipv4.addresses "$ADDRESS/24" ipv6.method disabled \
    connection.autoconnect no connection.autoconnect-priority 100 >/dev/null

# Known Wi-Fi networks off the built-in Wi-Fi (it's the hotspot's) - not when testing by hand.
# KNOWN: how many of them can still connect (on an adapter).
KNOWN=0
if [ "${1:-}" != "--no-boot" ]; then
    while IFS=$'\x1f' read -r c mac ifname barred; do
        if [ -n "$mac" ] && [ "$mac" != "$MAC" ]; then
            echo "\"$c\" stays as it is (tied to another adapter's hardware address)"
            [ -z "$ADAPTERS" ] || KNOWN=$((KNOWN + 1))
            continue
        fi
        # Untie it from the built-in Wi-Fi and from any wlanN name, and bar it from the built-in one
        # by hardware address: it then connects on whatever adapter is plugged in, now or later.
        changes=(connection.interface-name "" 802-11-wireless.mac-address "")
        if [ "$mac" = "$MAC" ] || [ "$ifname" = "$DEVICE" ]; then changes+=(connection.autoconnect yes); fi
        [[ "$barred" == *"$MAC"* ]] || changes+=(+802-11-wireless.mac-address-blacklist "$MAC")
        nmcli connection modify "$c" "${changes[@]}"
        if [ -n "$ADAPTERS" ]; then
            echo "\"$c\" uses the USB Wi-Fi adapter ($ADAPTERS), from the next boot at the latest"
            KNOWN=$((KNOWN + 1))
        else
            echo "\"$c\" may no longer use the built-in Wi-Fi: it connects when a USB Wi-Fi adapter is plugged in"
        fi
    done < <(wifi_clients)
fi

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

# The first version's boot-time fallback, if it's there.
if [ -e "$OLD_UNIT" ]; then
    systemctl disable bartendro-network.service >/dev/null 2>&1 || true
    rm -f "$OLD_FALLBACK" "$OLD_UNIT"
    systemctl daemon-reload
fi

if [ "${1:-}" = "--no-boot" ]; then
    echo "not started at boot (--no-boot)"
else
    nmcli connection modify "$NAME" connection.autoconnect yes
fi

echo "hotspot \"$SSID\" on $DEVICE ($MAC), $ADDRESS"

# Will there still be a way in once the hotspot is up?
if [ "${1:-}" != "--no-boot" ]; then
    user=${SUDO_USER:-<user>}
    if [ -n "$ETHERNET" ]; then
        echo "other way in: Ethernet ($ETHERNET)"
    fi
    if [ -n "$ADAPTERS" ] && [ "$KNOWN" -gt 0 ]; then
        echo "other way in: USB Wi-Fi ($ADAPTERS)"
    elif [ -n "$ADAPTERS" ]; then
        echo "warning: the USB Wi-Fi adapter ($ADAPTERS) knows no network yet. Connect it now:" >&2
        echo "  sudo nmcli --ask device wifi connect <network> ifname ${ADAPTERS%% *}" >&2
    fi
    if [ -z "$ETHERNET" ] && { [ -z "$ADAPTERS" ] || [ "$KNOWN" = 0 ]; }; then
        echo "warning: no Ethernet link and no USB Wi-Fi adapter on a known network. Once the hotspot" >&2
        echo "  is up (next boot), the only way in is the hotspot itself: join \"$SSID\", then" >&2
        echo "  ssh $user@$ADDRESS. Plug in a USB Wi-Fi adapter or Ethernet first to keep a back channel." >&2
    fi
fi
[ "${1:-}" = "--no-boot" ] || echo "it starts at boot (or now: sudo nmcli connection up $NAME - this cuts off anything
  connected through the built-in Wi-Fi, an SSH session included)"
