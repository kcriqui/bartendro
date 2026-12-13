# Plan: parties without internet - hotspot, captive menu, and the right time

Approved 2026-12-12. Part of milestone 5 (kiosk, boot, hotspot). Security (a Wi-Fi password and an
admin login) comes before any public release; for now the bots are used with friends.

> **Changed 2026-12-12:** guests use the tablet the bot comes with, not their own phones. So
> the hotspot doesn't send devices to a sign-in popup any more: the bot answers their internet
> checks as the real internet would (no "Sign in to ..." banner on the tablet), and nothing is
> routed from the hotspot to any other network. The tablet opens the menu from a home-screen
> icon ("Add to Home screen" from http://10.42.0.1/; Fire tablet tested, iPad should work the
> same). Typing a name works too, but Silk tries https first and gives up, so it needs
> `http://` typed out. Sections below are kept as first planned; "QR codes" is no longer needed.
>
> **Changed 2026-12-13:** no fallback any more: the built-in Wi-Fi is the hotspot from every boot,
> and home Wi-Fi goes on a USB Wi-Fi adapter when one is plugged in (`deploy/pi/setup-hotspot.sh`).
> The web app starts at boot too (`deploy/pi/install-service.sh`). The router's clock chip is not
> usable for now (unreliable battery holder).

## Goal

At a party there's usually no Wi-Fi with internet. The bot should then:

1. put up its own Wi-Fi network, so guests can join it and order;
2. open the menu on any phone that joins, with nothing to type;
3. know the date and time, so the event log, the pour log's per-day counts and party stats say
   what happened when.

At home (a known Wi-Fi network in range) nothing changes: the Pi joins it as today.

## What already works offline

- The web app loads nothing from the internet (no fonts or scripts from other sites).
- Pours, pump timing, retries and status polls use `time.monotonic()`, so a wrong or jumping clock
  doesn't affect them. The router's busy wait (`hw/router.py`) uses the wall clock, but ignores
  any wait longer than its own 17.5 s window, so a clock correction can't make it wait for hours.
- Pi OS restores the last saved time at boot (`fake-hwclock`: saved hourly and at shutdown).
  Without internet the clock starts where it stopped: wrong by however long the bot was off.

## Time

Sources, best first:

1. **Internet time (NTP)** when the Pi has internet: as today.
2. **The router's battery-backed clock.** The 15-port router has a DS1307 (U3 in
   `hardware/router/Router.sch`) on the Pi's own I2C bus (RPI_SDA / RPI_SCL, shared with the
   router's ATmega at 0x04). It answers at 0x68. The firmware never used it, and it doesn't need
   to: Pi OS has a kernel driver (`dtoverlay=i2c-rtc,ds1307` in `/boot/firmware/config.txt`).
   On the desk router (2026-12-12) its "clock halt" bit is set and it reads 2000-01-01: it has
   never been started, or has no coin cell. Check the battery holder (J20) first.
   **Not usable for now (2026-12-13):** the J20 holder makes unreliable contact and the chip
   loses its time at every power-off (see `docs/project-notes.md`). The tablet's clock is the
   offline source until that's fixed.
3. **The guests' phones.** Phones get the time from the cell network. Each page load sends the
   phone's clock (`Date.now()`) to `POST /api/clock`. The bot sets its clock from it when the
   Pi isn't synced to internet time (`timedatectl`: "System clock synchronized: no") and the
   difference is over a minute; first phone per boot wins, later ones are ignored unless they
   differ by more than 5 minutes (one phone with a wrong clock can't keep fighting). Setting the
   clock goes through `timedatectl set-time` (systemd-timedated), allowed for the bartendro user
   by a polkit rule; timedated also writes the RTC when there is one.
4. **`fake-hwclock`** as the floor: never go back before its saved time. If the RTC reads a date
   before that (a halted DS1307 restarts at 2000-01-01), keep fake-hwclock's time.

Every clock change is a line in the event log ("clock set from a phone: was ..., now ..."), so a
log that spans the change still reads correctly.

To check on the Pi:

- Whether the ds1307 kernel driver sets the system time at boot from a valid RTC (and refuses a
  halted one), and whether Pi OS keeps the RTC updated after an NTP sync (the kernel's "11-minute
  mode") or we need `hwclock -w` after a sync.
- Whether `fake-hwclock` and the RTC overlay can coexist (Pi OS docs suggest removing
  fake-hwclock with an RTC; keeping it as the floor above may need a small boot script instead).
- The DS1307 runs on 5 V with the bus's pull-ups. It already shares the bus with the ATmega, so
  this should be fine, but check that reading it doesn't disturb router port selection.

Bots without a working RTC (no coin cell, or a router without the chip) still get the time from
the first phone. The 3-port mini-router's board file also has a DS1307
(`hardware/minirouter/MiniRouter.brd`); not yet checked whether it's on the Pi's bus too.

## Hotspot

NetworkManager is already on Pi OS Bookworm.

- A connection profile "bartendro-hotspot": access point, 2.4 GHz, SSID = the bot's name from
  the config (`name`), **open** (no password, for now), `ipv4.method shared` (NetworkManager runs
  dnsmasq for DHCP), address 10.42.0.1/24, autoconnect off.
- **Fallback at boot** (`bartendro-network.service`, after NetworkManager): wait up to 30 s for a
  known Wi-Fi connection; if none comes up, `nmcli connection up bartendro-hotspot`. The bot
  stays a hotspot until it reboots or the admin switches back (Admin page: "Join Wi-Fi" /
  "Start hotspot").
- Ethernet, when plugged in, keeps working alongside either (development).

## The menu opens by itself (captive portal)

- **DNS:** a dnsmasq drop-in for NetworkManager's shared mode
  (`/etc/NetworkManager/dnsmasq-shared.d/bartendro.conf`: `address=/#/10.42.0.1`) answers every
  name with the bot's address.
- **Port 80:** phones check for internet with plain HTTP (Android: `/generate_204`, Apple:
  `/hotspot-detect.html`). The web app listens on 8080; on the hotspot, redirect port 80 to it
  (an nftables rule on the hotspot interface only) and answer those checks with a redirect to the
  menu. Phones then show their "sign in to network" popup, which opens the menu.
- The popup is a limited browser on some phones (iOS: it closes when you switch apps; WebSockets
  may not work). Test ordering inside it; if it falls short, the popup page shows a big "Open the
  menu" link for the real browser (`http://10.42.0.1/`, or any address, thanks to the DNS rule).
- `bartendro.local` (mDNS) keeps working at home.

## QR codes

- On the bot's own screen (idle) and on a printable Admin > Party page: one QR code to join the
  network (`WIFI:T:nopass;S:<name>;;`), one to open the menu (`http://10.42.0.1/`).
- Generated on the bot (no internet): a small pure-Python QR library (e.g. `segno`), or a bundled
  JavaScript one.

## Security (before public release, not now)

- WPA2 password on the hotspot (QR code still joins with one tap).
- Admin login (the password option exists: `login_password_hash`; enforce it on /admin and the
  admin API).
- The phone clock: any guest's phone can set it for now. Later: only within sane bounds (after
  the fake-hwclock floor, and not years past it).

## Steps

1. Coin cell in the router (J20)? Then enable the DS1307 overlay on the Pi and check the boot
   behaviour above. **Done 2026-12-12** on the desk bot (docs/pi-setup.md, 2b): the driver
   loads, ignores the halted chip at boot (no jump to 2000), `hwclock -w` started it, and the
   router still works beside it. Still to check: the time after a power-off without internet
   (`dmesg | grep rtc`: the kernel sets the system clock from it), and whether the RTC is kept
   in step after internet syncs (kernel 11-minute mode) or needs `hwclock -w` now and then.
   **Stopped 2026-12-13:** the time is lost over power-offs (unreliable battery holder); the
   kernel does rewrite the RTC within a minute of an internet sync. Shelved until the holder is fixed.
2. `POST /api/clock` + the page sending its clock + the polkit rule + event log lines. Tests with
   a fake `timedatectl`.
3. Hotspot profile, fallback service, captive DNS and port 80 redirect: a script in `deploy/`
   (also used by the install script, milestone 5), documented in `docs/pi-setup.md`.
   **Written 2026-12-12:** `deploy/pi/setup-hotspot.sh` (`--no-boot` for testing). Not yet run.
   Testing without a second network path: a 3-minute self-reverting hotspot (`systemd-run`, in
   the script's header); the desk RTL8811AU USB adapter has no driver in kernel 6.12.
4. Captive-portal check URLs in the web app; test on an Android phone and an iPhone.
   **Routes added 2026-12-12** (`/generate_204`, `/hotspot-detect.html`, ...). First try, a Fire
   10 tablet (Amazon's Android, no mobile data): joined easily, the "Sign in to Bartendro 15"
   popup showed the menu and worked, live updates (WebSocket) included; it re-checks
   `/generate_204` every few seconds while on the network. Still to try: a phone **with mobile
   data** (Android may send a normal browser's traffic over mobile data when the Wi-Fi has no
   internet, so only the popup - which is tied to the Wi-Fi - may reach the bot) and an iPhone.
5. QR codes on the idle screen and an Admin > Party page.
6. Party test: home Wi-Fi off, boot the bot, join from two phones, order, check the event log
   times.
