# Raspberry Pi setup (Pi 3B+ / Pi 4, Raspberry Pi OS Lite 64-bit)

For the Python 3 rewrite (`src/bartendro`). Pi 3B+ and Pi 4 are the supported boards.
Raspberry Pi OS Lite (64-bit) is enough: guests order on a tablet, so the bot needs no screen
or desktop. Set up on both Bookworm (Python 3.11, a Pi 4) and Trixie (the current release, Python
3.13, a Pi 3B+, 2026-12-15); the steps are the same.

## 0. The SD card

Use a current **Raspberry Pi Imager** from raspberrypi.com (the AppImage on Linux). An old one -
Linux Mint's own package, 1.8.5 - writes Trixie but silently skips the settings below: the Pi boots
with no user, SSH or Wi-Fi and never shows up on the network. To check a card before booting it, look
at `user-data` and `network-config` on its `bootfs` partition: your user name and network should be
in them, not just commented-out examples.

- Device: your Pi model. OS: Raspberry Pi OS (other) > **Raspberry Pi OS Lite (64-bit)**.
- Settings (Imager asks "use OS customisation?" - Edit settings):
  - **Hostname:** the bot's name, unique on your network (two Pis both called `bartendro` clash
    on `bartendro.local`).
  - **User `bartendro`** with a password you choose. The app runs as this user.
  - **Wi-Fi:** your home network, for the first boot (the hotspot script later moves it off the
    built-in Wi-Fi onto a USB Wi-Fi adapter: see "Party hotspot"). Or use Ethernet.
  - Locale: your time zone and keyboard.
  - **SSH:** on, public-key only, with your public key pasted in.
- First boot takes a few minutes (it expands the card and applies the settings). Then
  `ssh bartendro@<hostname>.local`, and `sudo apt update && sudo apt full-upgrade -y && sudo reboot`.
  `sudo` asks for the password you chose.

## 1. Serial port to the router board

The router is wired to the Pi's GPIO UART (pins 8/10). On the 3B+ and 4 that UART is
taken by Bluetooth by default, leaving only the "mini UART", whose speed depends on the
CPU clock. Give the good UART (PL011) back to the GPIO pins:

```
sudo raspi-config nonint do_serial_hw 0     # serial hardware on
sudo raspi-config nonint do_serial_cons 1   # no login console on it
echo 'dtoverlay=disable-bt' | sudo tee -a /boot/firmware/config.txt
sudo systemctl disable hciuart 2>/dev/null || true   # Bluetooth's serial helper, if there is one
```

After a reboot `/dev/serial0` points to `/dev/ttyAMA0`; `bartendro-hw` uses
`/dev/serial0` by default (override with `--device`).

## 2. I2C to the router board

```
sudo raspi-config nonint do_i2c 0
```

The router answers at address 4 on bus 1. Check with `i2cdetect -y -a 1 0x04 0x04` (from
`i2c-tools`; it should show `04`). A plain `i2cdetect -y 1` can't show it: by default it only scans
0x08-0x77.

## 2b. The router's clock (15-port router)

The router has a DS1307 battery-backed clock on the Pi's I2C bus (0x68), so the bot knows the
time at a party without internet. **Not usable for now (2026-12-13):** on the desk router the coin
cell holder (J20) makes unreliable contact and the chip loses its time at power-off, so the bot
relies on the tablet's clock instead. With a reliable holder, fit a coin cell in J20, then:

```
echo 'dtoverlay=i2c-rtc,ds1307' | sudo tee -a /boot/firmware/config.txt
sudo reboot
# once the Pi has internet time (timedatectl: "System clock synchronized: yes"):
sudo hwclock -w        # set the clock chip (a never-set chip is halted: this starts it)
timedatectl            # "RTC time" now matches
```

The kernel then owns 0x68 (`i2cdetect -y -a 1 0x04 0x68` shows `04` and `UU`); the router and
the clock share the bus without trouble. A halted or never-set chip is ignored at boot ("hctosys:
unable to read the hardware clock") and the Pi keeps its saved time.

## 3. Install

```
sudo apt install -y python3-venv python3-gpiozero python3-lgpio git i2c-tools
sudo usermod -aG dialout,i2c,gpio $USER     # then log out and in again
git clone https://github.com/kcriqui/bartendro.git
cd bartendro && git checkout modernize
python3 -m venv --system-site-packages .venv   # system packages = gpiozero/lgpio from apt
.venv/bin/pip install -e .
```

On a new OS release (Trixie's Python 3.13, say), run the tests once on the Pi itself - a few
minutes on a Pi 3B+, simulated pumps only:

```
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
```

## 4. First test (milestone 1)

```
.venv/bin/bartendro-hw -v discover      # finds dispensers, pings each one
.venv/bin/bartendro-hw flash            # all dispenser LEDs cycle together
.venv/bin/bartendro-hw status-led green # case LED
.venv/bin/bartendro-hw level            # liquid level sensors
.venv/bin/bartendro-hw pour 1 30        # 30 ml from dispenser #1 (asks first)
.venv/bin/bartendro-hw run 1 2000       # run pump #1 for 2 s (prime a line)
.venv/bin/bartendro-hw run 1 2000 --reverse
```

`bartendro-hw --sim 15 discover` runs the same commands against simulated dispensers
(useful on a PC). The old Python 2 server (`ui/`) must not run at the same time - it holds
the serial port.

## 5. Bot config and database

```
sudo mkdir -p /etc/bartendro /var/lib/bartendro && sudo chown $USER /var/lib/bartendro
sudo cp docs/bartendro.example.toml /etc/bartendro/bartendro.toml   # then edit: name, ports, ...
.venv/bin/bartendro-db upgrade          # creates /var/lib/bartendro/bartendro.db
```

Set `dispensers` in the config to the number of pumps the bot has. What happens when one doesn't
answer (a loose cable, a broken board) depends on the router:

- **A pump on every jack** (`dispensers` = `ports`): pumps are numbered by jack. The bot carries on
  without the missing one: the others keep their numbers and bottles, drinks only it can pour are
  off the menu, and a "Pump #5 out" tag links to the details in Admin. Fix or swap it, press Reset.
- **Jacks left empty** (`dispensers` smaller than `ports`): pumps are numbered in the order they are
  found, and nothing says which one is missing. Every pump after it would pour from the next bottle
  along, so the bot refuses to pour until a Reset finds them all.

If a pump fails while pouring, the bot stops with an error. Press Reset: it looks for the pumps
again and carries on without the broken one. If a broken pump still answers, unplug it first.

**Replacing a pump:** switch the power off (never plug a dispenser in or out with it on), swap it,
switch on. The bot pours right away, using the average calibration of its other pumps for the new
one. Admin > Dispensers shows "Replaced" on that pump until you calibrate it or press "Keep this
setting". The old pump's calibration and speeds are written to the log (Admin > Log).

Back the database up with `.venv/bin/bartendro-db backup /some/where/bartendro.db`, also while the
bot is running. Don't copy the file itself: its last changes may still be in `bartendro.db-wal`.

To keep the drinks and dispenser setup from an old bot, copy its `bartendro.db` off the old SD
card. It's in the `ui/` folder of the old checkout (e.g. `/home/<user>/bartendro/ui/bartendro.db`;
the old start script used `/home/robert/bartendro/ui`). Then:

```
.venv/bin/bartendro-db import /path/to/old/bartendro.db   # the old file is only read
.venv/bin/bartendro-db show                               # dispensers + drinks it can make
```

The import lists anything it skipped or changed. Old custom drinks ("customizable margarita")
and the wanted-drinks list are not carried over. The old admin password isn't either: Admin starts
open, and Admin > Options (or `bartendro-db set-password`) sets a password if you want one.

## 6. Web app

```
.venv/bin/bartendro-web            # http://<pi address>:8080 from a phone or tablet
```

It uses the config file for the hardware and database. The old Python 2 server must not run
at the same time. To start it at every boot instead (a systemd service, running as you from this
checkout):

```
sudo deploy/pi/install-service.sh           # install and start now (remove: --remove)
systemctl status bartendro-web              # running?
journalctl -u bartendro-web -f              # its log
sudo systemctl restart bartendro-web        # after a git pull or a config change
```

If the router or dispensers don't answer at start-up (24 V still off), it tries again every 15 s.

**Switching the bot off:** Admin > Dispensers > Power > Shut down, wait 30 s, then switch the power
off. The pumps' lights turn steady blue when the app stops, a few seconds before the Pi is ready. Steady blue
means the power is on but the app isn't running: don't plug pumps in or out. `install-service.sh` lets the app's user run `systemctl poweroff` and `systemctl reboot` as root
for this (`/etc/sudoers.d/bartendro-web`); on a Pi set up before 2026-12-19, run the script again.

**Trying a full bot without one:** a second copy with 15 simulated pumps can run beside the real app,
on port 8081, with a throwaway copy of its database. It never opens the router. From the checkout:

```
mkdir -p /tmp/bartendro-demo
.venv/bin/bartendro-web --sim 15 --start-from /var/lib/bartendro/bartendro.db \
    --db /tmp/bartendro-demo/demo.db --port 8081 --banner 'Demo: simulated pumps'   # Ctrl-C stops it
```

### Party hotspot

The Pi's built-in Wi-Fi is always the bot's own open network, named after the bot (`name` in
the config), for the tablet the bot comes with. Home Wi-Fi (internet time, `git pull`, SSH) goes
on a USB Wi-Fi adapter. See [the plan](plans/2026-12-12-offline-party-network-and-clock.md).

**Keep a way in first.** Once the hotspot is up, the built-in Wi-Fi no longer joins your home
network, so you reach the Pi over Ethernet or a USB Wi-Fi adapter (or the hotspot itself). Before
running the script, plug in the adapter (one with an in-kernel driver - an RT5370 worked, an
RTL8811AU has no driver in kernel 6.12) or an Ethernet cable. The script moves your home network
onto the adapter (saved password and all) and says which ways in are left, or warns if there's
none. Reboot, then SSH in again (`<hostname>.local` finds the Pi's new address).

```
sudo deploy/pi/setup-hotspot.sh            # hotspot from every boot
sudo deploy/pi/setup-hotspot.sh --no-boot  # testing: only by hand, built-in Wi-Fi left as it was
sudo deploy/pi/setup-hotspot.sh --remove   # undo: the built-in Wi-Fi joins known networks again
sudo nmcli connection up bartendro-hotspot # now (down: off) - cuts off SSH over the built-in Wi-Fi
```

- Known Wi-Fi networks (like the one Raspberry Pi Imager sets up) are barred from the built-in
  Wi-Fi and connect on a USB adapter whenever one is plugged in. Everything goes by hardware
  address: with an adapter in, `wlan0` and `wlan1` can swap from one boot to the next (seen on the
  Pi 3B+).
- A network the adapter doesn't know yet: `sudo nmcli --ask device wifi connect <network> ifname
  wlan1` (you type the password; the adapter may be `wlan0` if it took that name first). With no
  adapter and no Ethernet, SSH in over the hotspot: join it, then `ssh <user>@10.42.0.1`.

- Every name resolves to the bot, port 80 on the hotspot goes to the web app (8080), and the web
  app answers devices' internet checks (`/generate_204` etc.) as the real internet would, so the
  tablet shows a normal connection, no "Sign in to ..." banner.
- Nothing is routed between the hotspot and any other network the Pi is on (NetworkManager's
  shared mode would: the script's firewall table drops it).
- Typed names like `bartendro.com` open the menu only with `http://` in front (browsers try
  https first and give up), so set up the tablet (below) instead.

### The party tablet

Guests order on a tablet that comes with the bot, not on their own phones. Join the bot's
network (or your Wi-Fi, for a bot at home), then one of:

- **Fully Kiosk Browser (Android, recommended):** a normal Google Play install on stock Android;
  on a Fire tablet (no Google Play), the APK from its website (allow apps from unknown sources
  when asked). Start URL `http://10.42.0.1/`; Device Management > Keep Screen On; launch on boot.
  Locking guests in (kiosk mode) is a paid Plus feature - or use Android's own app pinning
  (Settings > Security > App pinning) on stock Android. If the menu looks inverted, turn off any
  "dark mode" in Fully's web content settings or the tablet's dark theme (the page asks for
  light only, but some web views ignore it).
- **A home-screen icon (any Android browser, iPad):** open `http://10.42.0.1/` and "Add to Home
  screen" (Silk / Chrome menu; Safari: Share > Add to Home Screen). Add it from the hotspot
  address, not bartendro.local. On an iPad it opens full screen; on Android it opens with the
  browser's address bar (full screen from a home-screen icon needs https - not worth it, decided
  2026-12-12). On an iPad, Guided Access (Settings > Accessibility) locks it to the menu, and
  Display & Brightness > Auto-Lock > Never keeps the screen on.

Keep the tablet plugged in: a screen that never sleeps empties a Fire tablet in a few hours.

## Mini-router (3-port board)

The 3-port mini-router (`hardware/minirouter`, `firmware/mini-router`) talks to the Pi exactly
like the 15-port router (same I2C address and commands), so everything above applies. Pass
`--ports 3` so discovery only scans the ports it has:

```
.venv/bin/bartendro-hw --ports 3 -v discover
```

- Port numbering depends on the board's age and its firmware
  ([project-notes.md](project-notes.md#mini-router-3-port-vs-15-port-router-firmware-2026-10-01)): plug one dispenser in, run
  `discover`, note the port it reports. If only one of the three jacks works, suspect the wrong image.
- Its firmware still uses the pre-August-2013 way of relaying dispenser replies (only on a change
  against a remembered pin level), and it doesn't set the reply line at power-up. Expect a few
  "inconsistent, retrying" lines on the first port after a reset; discovery retries them. If
  replies stay garbled, lost ACKs or "is_dispensing ... failed" warnings show up on a mini-router
  but not on the 15-port router, suspect this firmware: the 15-port router's relaying code can be
  ported to it (needs avr-gcc and an AVR programmer).

## What to check on real hardware

- All dispensers found, in port order; no "ID CONFLICT" lines. Other `bartendro-hw` commands
  reuse what `discover` found (no reset) if the dispensers still answer. A `discover` soon
  after the last reset first waits ("router still busy"): 3.5 s, or 17.5 s on a slow (1 MHz) router, see
  [project-notes.md](project-notes.md#15-port-router-on-real-hardware-2026-12-12). Checked
  2026-12-12 on a 15-port router with 2 dispensers.
- `commtest` (no motors): how many exchanges the router garbles (`--retries 3` = what the app
  sees). Desk baseline 2026-12-12: ~3% raw, 0% with retries. In a full bot, run it with all 15
  dispensers connected.
- `flash`: every dispenser LED changes pattern at the same moment (router sync line).
- Status LED colours: the old code swaps green/blue when the dispensers report firmware
  v3+. If `status-led green` shows blue, note the firmware version from `discover`.
- `pour 1 60` into a measuring cup: the old calibration is 2.78 ticks/ml.
- `level` gives values above 120 for full bottles (low <= 120, out <= 75).
- **Level sensors:** Admin > Dispensers > Level test shows every sensor's reading live, whether the "use liquid
  level sensors" option is on or not. Dip a pump's level hose in a glass of water: the reading of a working sensor
  goes up with the depth. "Write in the log" keeps the readings with a note. Sensors differ in what they
  read dry, so check them all before switching the option on.
- **Reset after a stall** (2026-10-31): Reset now restarts the dispensers through the router and
  finds them again, like the old app. Before that fix our Reset only sent `led_idle`, which a
  stalled dispenser ignores (the firmware ignores motor and LED commands until it restarts), so
  the pump would have stayed dead. Check: block a tube (or hold the rotor) during a test pour,
  see the dispenser blink red and the screen ask for a reset, press Reset, pour again.
- A stall shows up within one polling round (~0.1 s plus a few ms per running pump): since
  pulsed pours (2026-10-31) the pour loop checks every running pump each round. The old code
  waited for one pump at a time, so a stall on a later pump showed only after the earlier ones.
- **Splashing** (option "pump max speed", default 192 = PWM duty; 255 = full speed, the old
  app): pour a tall drink into a glass with liquid and lower it until it doesn't splash. Matched
  pours slow the smaller ingredients down to 128; check those pumps still turn with liquid in the
  lines (a pump that doesn't finish makes the pour time out and stop every pump).
- **Pump speeds**: cleaning measures each pump at 255/192/160/128 (Admin > Dispensers shows
  them). Dry desk runs 2026-12-12, 3 runs x 2 pumps: 26-29 ticks/s at 255, 17-19 at 192, 14-16 at
  160, 9-11 at 128, each point repeating within ~5%. Clean with water in a full bot and compare;
  a pump whose speed jumps between cleanings gets a warning in the event log. Then pour a
  layered-looking drink (juice + spirit) into a clear glass with each pour mixing mode, and taste
  the top.
- Pulsed pours stop and start the motors several times per drink: listen for stutter, check the
  totals still match a scale (each burst is whole ticks; the last burst takes the remainder).

## When the web app won't start

Everything here works over SSH (`ssh <user>@<bot>.local`; a phone SSH app with your key will do).
There's deliberately no web console: it would stop with the app, and it would open the Pi to
anyone on the party Wi-Fi.

1. **Why did it stop?** Started by hand: the error is in that terminal. As a service (once the
   install script sets one up): `journalctl -u bartendro-web -n 100`.
2. **What happened before?** The event log next to the database, `bartendro-events.log` (plus
   `.1`-`.3`, older): pours, discoveries, resets and errors with tracebacks, kept across restarts.
   `grep -E "WARNING|ERROR" bartendro-events.log | tail -50` shows just the trouble.
3. **Is the hardware answering?** Without the web app (stop it first: only one program can use
   the serial port):

       .venv/bin/bartendro-hw discover    # finds the dispensers (waits out a recent router reset)
       .venv/bin/bartendro-hw commtest    # garbled packets per dispenser; no motors
       .venv/bin/bartendro-hw level

   No dispensers found: check `i2cdetect -y -a 1 0x04 0x04` (in /usr/sbin) shows the router,
   and the router's power.
4. **Power:** `vcgencmd get_throttled` should say `throttled=0x0`. Anything else means the Pi's
   supply sagged (under-voltage) or it overheated. The web app watches this too: a "Low power"
   tag on every page while it lasts, a Power box on the Admin pages, and each event in Admin > Log, kept
   across reboots.
5. **Still stuck:** start it by hand with `--verbose` to see every exchange with the hardware.
6. **A Pi that sometimes doesn't boot:** keep the system journal on the SD card (it's in memory by
   default, lost at every reboot), then after a failed boot read it with `journalctl -b -1`
   (`journalctl --list-boots` lists them), or in Admin > Log > "the Pi's system log" from a tablet:

       sudo mkdir -p /etc/systemd/journald.conf.d /var/log/journal
       printf "[Journal]\nStorage=persistent\nSystemMaxUse=50M\n" |
           sudo tee /etc/systemd/journald.conf.d/bartendro-persistent.conf
       sudo systemd-tmpfiles --create --prefix /var/log/journal
       sudo systemctl restart systemd-journald

   It only shows boots that got as far as Linux: a failure in the Pi's firmware or at power-on
   leaves nothing (watch the green LED). Undo it (delete the file and `/var/log/journal`) once the
   card is made read-only for parties.
