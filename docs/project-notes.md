# Project notes

Decisions and findings that aren't obvious from the code. Plans live in [plans/](plans/); goal
and milestones in [roadmap.md](roadmap.md); code map in [architecture.md](architecture.md); recipe
rules in [recipes.md](recipes.md); workflow in [development.md](development.md); hosting a demo in
[hosting.md](hosting.md).

## Touchscreen for the 15-pump bots (2026-10-01)

**No longer needed (2026-12-15):** guests and Admin use tablets and phones on the bot's hotspot,
which works well, so the bots get no screen of their own. Kept below in case that changes.

Kevin plans to buy the **Waveshare 10.1" capacitive touch display with aluminium case** (1280x800,
bonded glass, HDMI + USB-C; Amazon ASIN B0C2V6J4F9, $115.99). He prefers HDMI + USB touch over
DSI/GPIO displays. On a Pi 3B+/4: HDMI for video, the display's USB-C port to a Pi USB-A port for
touch (the Pi can't send video over USB-C); power the display separately.

Architecture: one web app; a Chromium kiosk on localhost AND phones over WiFi at the same time.
The server owns the state machine / pour lock (one drink at a time); the WebSocket pushes pour
status to every screen. Why: the WiFi web UI was always unreliable on the old bots, so the local
screen must not depend on WiFi. Kiosk setup belongs to milestone 5. No login for
guests; Admin has an optional password since 2026-12-30. The hosted demo is open.

**DSI alternatives looked at (2026-10-23, SparkFun):** Kevin won't go beyond a Pi 4, which rules
out the **Raspberry Pi Touch Display 2 - 10"** (1200x1920 portrait, DSI, $96.95): Pi 5 / Compute
Module only. The rest of Raspberry Pi's line works on every Pi with a DSI port (all but the Zero):
- **Touch Display 2 - 7"** (720x1280 portrait, $84.95): the best DSI option for a Pi 4 - one ribbon
  for video + touch, first-party support, sharp; rotate to landscape in the OS (touch follows) or
  use it upright. But 7" is under the 8"+ Kevin wanted for the 15-pump bots, it has no case, and it
  takes power from the Pi header's 5 V + GND pins - check that the router board's header cable
  leaves room (router uses I2C + serial, status LED BCM 23/24/25; no electrical clash).
- Touch Display 2 - 5" (720x1280, $53.95): too small for a big menu; fine for a 3-pump bot.
- Original 7" Raspberry Pi LCD (800x480, $88.30): old and low-res - skip.
Decision: the **Waveshare 10.1" HDMI/USB stays the choice for the 15-pump bots** (only 8"+ option
that works on a Pi 4); a Touch Display 2 7" (or 5") is the pick if a small 3-pump bot ever gets a screen.

## Mini-router (3-port) vs 15-port router firmware (2026-10-01)

Source unchanged since 2013. Not yet tried by us on a mini-router; the small bots (margaritabot, ...) use the mini-router. Short version is also in
[pi-setup.md](pi-setup.md#mini-router-3-port-board).

**Same on both:** I2C address 4; commands select (<15), RESET 255, SYNC_ON 251 / SYNC_OFF 252
(neither implements PING 253 / COUNT 254); reset = 5 sync pulses, 10 ms reset pulse, 2 s wait; the
Pi's TX goes to all dispensers, only dispenser->Pi RX is switched. The Python code needs no changes
(`--ports 3`).

**Differences** (the mini-router never got the Aug 2013 router rewrite, Ray Lee's
partyrobotics/bartendro#77, commits e9ef45f/d7578c6):
- Ports 0-2 only (0=PD4, 1=PD3, 2=PD0). Selecting 3-14 is accepted but relays nothing.
- **Those pins match only the first board (February 2013: jacks on PD3 and PD4).** The June 2013 schematic, the one in
  `hardware/`, has the three jacks on PD3, PD5 and PD7: the same pins as ports 0-2 of the 15-port firmware. So that
  board needs a `router-*.hex` image; with `mini-router.hex` only one jack (J2, as port 1) would work.
  (From the schematic and the board file, 2026-12-30; not tried on a board.)
- **An empty jack can give one stray `00` byte** with routers built from the August 2013 source or later: its input floats, and
  this code passes its level on. `discover` logs "short reply, retrying" and takes 0.5 s longer; nothing else. The June 2013 image
  didn't do it on the same router (seen 2026-12-30).
- Echo: the router copies current pin levels on any pin change ("always echo"). The mini-router
  compares against a cached level per pin (pcint16/19/20) that only updates while that port is
  selected, so it can go stale -> missed edge -> inverted/garbled bytes.
- Startup: the router's setup() initialises the output lines from the inputs (dabf672). The
  mini-router never sets PB0 (TX to Pi): it starts LOW (a break) with cache 0 while idle is high,
  so the first reply after a reset can be garbled. discover()'s 3-identical-bytes check and 5
  retries should absorb it.
- The mini-router enables the pull-up on PB1 (Pi RX input; its comment wrongly says "B1 high").
- The pre-2013 ui driver had a "mini-router mapping hack" rotating ids for 3 dispensers, removed
  in b6773ea when the mini-router firmware was added. Confirm physical port 0 with `discover`.

If a mini-router bot shows "inconsistent, retrying", short replies, lost ACKs or is_dispensing
noise that the 15-port router doesn't, suspect the echo scheme first. Fix: port router.c's
echo_dispenser()/echo_rpi() and the startup line init (~20 lines, 3-entry pin table); needs
avr-gcc + an AVR ISP programmer, so only if testing shows problems. Kevin's board may not even run
the repo's version of the firmware.

**The RGB LED on the board isn't the firmware's on either router.** The Pi drives it, on both boards from the same pins:
GPIO24 red, GPIO25 green, GPIO23 blue, each through a transistor. The router chip has no connection to it.
`hw/status_led.py` shows the bot's state with it, like the old app.

## 15-port router on real hardware (2026-12-12)

First test on a real bot: Pi 4, 15-port router, two V3 dispenser boards (firmware v4) on ports 0
and 1. Two findings, both handled in software because many routers in the field can't be changed.

**The router runs at 1 MHz, not 8 MHz.** `firmware/router/Makefile` has no `fuses` target (the
dispenser's sets lfuse 0xE2), so the ATmega168 keeps its factory CKDIV8 fuse and every firmware
delay is 8x longer. Measured: the reset pulse reaches the dispensers 0.90 s after the reset command
(~0.11 s expected), and a second reset sent 3 s later took 13.7 s (the router's blocking "wait 2 s
for dispensers to start up" lasts ~16 s, and a reset received meanwhile is acted on only
afterwards - re-selecting port 0 and restarting the dispensers in the middle of whatever comes
next). Assume any 15-port router may behave like this. (Not every one does: the programming
scripts some owners use write the router's low fuse to 0xE2, i.e. 8 MHz. An older router, measured
2026-12-30 in a 15-pump bot, does run at 8 MHz: reset pulse after 0.12 s, a second reset 3.5 s later
acted on at once, no failed back-to-back I2C writes. The desk router was
read with a programmer the same day: factory fuses 62 / DF / F9 and the 2013 image. Its fuses were then set to
8 MHz, so the measurements here are from before that; how to fix another one:
[programming-boards.md](programming-boards.md#a-slow-1-mhz-router-set-its-fuses).) Both router builds in circulation (2013-06-01,
and a 2021 rebuild of this repo's `router.c`) are compiled for 8 MHz with the same delays: 1 ms,
3 x 10 ms, 2 x 1000 ms. At 1 MHz those predict exactly what the desk router does: the reset pulse
after ~0.9 s (100 ms of sync blinks + the 10 ms pulse, x8) and ~16 s busy (2 x 1000 ms, x8). So the
slow router is its fuse, left at the factory setting when the board was made, not the program. `RouterSelect.reset()` waits 1.2 s for the
pulse and never sends a reset within 17.5 s of the last one (`ROUTER_BUSY_TIME`, shared across
processes through `hw/state.py`). Since 2026-12-30 each reset is timed by how soon a dispenser
restarts (`Driver._watch_reset`), and after one that shows an 8 MHz router the wait is 3.5 s: on the
15-pump bot, finding the pumps again went from 17 s to 3.5 s. Resets are only really needed after a pump stall (a stalled
dispenser ignores everything until it restarts) and to find dispensers again without a power
cycle, so `Driver.connect()` reuses the last discovery when the dispensers still answer a ping;
before that, every `bartendro-hw` command and web app start reset the router.

**"???" gets garbled.** The router relays dispenser -> Pi bit by bit in pin-change interrupts. In
discovery the old code sent "???" in one burst; each reply overlapped the next '?' and came back
wrong (`10 08 88` for id 0x10, framing errors on the Pi's UART), every time. One '?' at a time
gives clean replies (`10 10 10`). The 1 MHz clock is the likely reason the relay can't keep up
with both directions at once. Packet-mode traffic is half duplex and was fine (pings, versions).

**I2C speed (tested 2026-12-13).** The router's I2C slave runs on its 1 MHz clock, below what the
Pi's default 100 kHz bus strictly needs (the ATmega wants its clock at least 16x the bus clock).
Port-select writes, no motors, 2 dispensers:

| Bus | Writes back to back | With a gap of 0.25 ms or more | App-style (select, 10 ms, ping) |
|---|---|---|---|
| 100 kHz | ~50% fail (every second one: I/O error) | 0 of 400 fail | 0 I2C errors in 400 |
| 50 kHz | 0.3-0.7% fail | - | 0 |
| 25 kHz | 1% fail | - | 0 |
| 10 kHz | 0 of 2000 fail | 0 | 0 |

After a write the router needs a fraction of a millisecond before it accepts the next one. The
app (like the original software) pauses 10 ms after each select and retries a failed write once,
so the default 100 kHz is fine and stays. The 0.5-1% of pings that failed in the app-style test
did so at every bus speed: they're serial relay errors, not I2C. (To try another speed without a
reboot: `sudo dtparam i2c_arm_baudrate=N`, then unbind and bind `fe804000.i2c` in
`/sys/bus/platform/drivers/i2c-bcm2835/`.)

**The router's clock chip.** The 15-port router has a DS1307 battery-backed clock (U3) on the
Pi's I2C bus (RPI_SDA / RPI_SCL, beside the ATmega at 0x04); it answers at 0x68. The firmware
never used it; Pi OS can, with the `i2c-rtc,ds1307` overlay. On the desk router its clock-halt
bit was set and it read 2000-01-01 (never started, or no coin cell in J20). See the offline plan
in `docs/plans/`. **Not usable for now (2026-12-13):** with a CR1220 fitted, the wiring checked
against the DS1307 datasheet and 3.3 V on VBAT (pin 3), it still lost its time over every power-off
(restarting in the datasheet's power-on state). The J20 holder's contact is unreliable. A fix
would be a better holder or a soldered-tab cell; the datasheet also warns that dips below -0.3 V
while on battery can lose the time, which a 24 V cut-off could cause.

**Packet errors and retries.** `bartendro-hw commtest` (no motors) repeats pings, version and
level reads. Desk baseline, 2 dispensers, 1 try each: pings fail ~0.25%, exchanges with a reply
packet 3-8%, both directions (replies with CRC errors; the dispenser reporting our packet garbled).
Turning the sync line off made no real difference. With the driver's 3 tries: 0 of 1200 failed
(58 retries in 1258 packets, none needed a third try). Repeat in a full 15-pump bot: 15 dispensers
on the shared lines may change the rate.

The sync line is also clocked 8x slower than designed (dispenser LED animations run slower) - the
old software had the same, so it is how these bots have always looked.

## Bot database (2026-10-02)

`build/bartendro.db` (on the NAS, git-ignored) is the database for Kevin's bots: the recipes and
bottles from `lunarville-bartendro.db` (an old-style bot database; no logs, no settings) plus the
bundled drinks. Built by `build/merge_lunarville.py`. Kevin's choices: for same-name drinks keep
Lunarville's recipe (Black Russian, Cape Cod, Whiskey Sour, Greyhound, Cosmopolitan, Kamikaze,
Fuzzy Navel, Amaretto Sour, Hairy Navel, White Russian, Screwdriver; Tequila Sunrise was identical)
except Manhattan (web version). "Empty" bottles became empty pumps (#3, #15); "Tequia, Anejo"
renamed Anejo Tequila; Patron Citronge and Pierre Ferrand dry curacao are brands of Triple Sec,
the Bourbon variants brands of Whiskey, "Lime Juice, Persian" a brand of Lime Juice.
Settings are the defaults except drink_size = 100 ml (as at Lunarville; its taster was 20).
Old default database (`ui/bartendro.db.default`): 59 of its 83 drinks are identical in Lunarville and
9 more are there renamed / reworked (Lunarville renamed drinks "Margarita, SND" style and buries
retired ones with a "zzz" prefix - so compare by description and recipe, not just name). The 6
it really lacked were added from the default db (`build/add_default_missing.py`): Top Shelf
Margarita, Authentic Margarita, Dirty Sanchez, Baileys only!, White Catalan, Barcelona Mudslide
(+ Ratafia). 216 drinks (200 after the cleanup below).
Renamed to Kevin's "Tequila, Anejo" style (`build/rename_and_parties.py`, backup
`build/bartendro.before-rename.db`); merged duplicates that showed up: Reposado Tequila ->
Tequila, Reposado, Rum - Dark -> Rum, Dark, Bitters - Angostura -> Bitters, Angostura. Left as is:
juices/syrups/purees ("Lime Juice, Persian" style already), liqueurs, Kevin's z/zzz names ("z(na) " was removed: the 11 drinks are all in the Non-alcoholic
section now). Deleted (Kevin): the 8 "Z Shot of ..." drinks (the Shots page does that) and 8
retired zzz drinks (4 identical to live ones, "zzz delete me", the old Margarita, Lemon /
Pomegranate and Manhattan, Jack's). The last two lost their prefix: "Cosmopolitan, Count Drac's"
(still switched off) and "Cucumber Gin & Pim's" (on). 200 drinks, and
the near-duplicates
Corpse Reviver #2 / No. 2 and Rum, Light / Rum, White (not asked). Typos fixed later (Kevin): Margarita, Pineapple / Reposado,
Daiquiri, Santa Ana.

Parties in the bot database (both inactive): Halloween (from the showcase) and **Yurtville Weekend**
(a summer party): US Forest Service
colours (green #1f4d2b, brown #5b3a1e, yellow), logo `deploy/uploads/yurtville.svg` (banjo + lasers +
redwoods, drawn for this project; also in build/uploads), no drink list yet = every drink.

## Party robot artwork (2026-10-02)

Kevin's reference picture of the happy party robot: [images/happy-robot.avif](images/happy-robot.avif)
(the same drawing as the Kickstarter page's robot). The robot on the menus is traced from the repo's
own copy, `ui/content/static/images/partyrobot.png`, by `scripts/trace_robot.py` - a hand-drawn
copy wasn't close enough. It sits big behind the menus (40% opacity, outlines lighter than the
colours); party colours repaint it: tray <- frame colour, drink and dots <- button colour.

## Bar2D2 party (2026-10-02)

Kevin's third party theme: **Bar2D2**, a robot that's a cross between R2-D2 and a Dalek - astromech
dome with radar eye and blue panels, Dalek eyestalk, ear lamps, slatted shoulders and skirt, with
peristaltic pumps (all the same size, spaced like a Dalek's bumps - the count doesn't matter) where the
bumps are. Like the party robot it balances a tray with a 3D martini glass (the party robot's orange,
#f3a96c) - on the Dalek's plunger - and has bubbles, chunky outlines, a smile and a lean. The other arm
is an olive pick. Drawn by hand as SVG: `src/bartendro/web/templates/_bar2d2.html`.
Party settings: robot = bar2d2, R2 colours (frame/buttons #2a5db0, headings #1f3f7a, pour #d8402f), and
instead of a banner image an **LED sign** - a scrolling rainbow dot-matrix with settable text, default
"My Name is Bar2D2, I think I love you ;)". Both are per-party settings any party can use (Admin >
Parties: "Robot behind the menus", "LED sign text"; migration 0007).
LED sign font (2026-10-02): **9x15 bold**, one of the public-domain X11 misc-fixed bitmap fonts as
shipped for LED panels by https://github.com/hzeller/rpi-rgb-led-matrix (fonts/9x15B.bdf), one LED per
font pixel on the 16-row board (`static/led-font.js`). Kevin picked it from a side-by-side of 7x14,
8x13, 9x15 (regular + bold) and Helvetica 12 (scratch: build/fonts/compare.html, bdf2json.py). Tried
before and rejected: canvas text (strokes too thick), the Adafruit GFX 5x7 (boring), 5x7 doubled with
Scale2x (too smoothed). Pixel Operator (CC0, 16 px) wasn't reachable to try.

## Pi model and performance (2026-10-02)

Measured on Kevin's PC (Ryzen 9 7945HX), after the speed-up in 6dc26c6: guest pages ~6 ms, ~100 MB
for the Python app; pages are gzipped to ~10-12 KB. Estimates below are rough (Python on a Pi 4 is
maybe 8-10x slower than that PC, a Pi 3B+ another 2-3x) - measure on the real boards.

**Measured 2026-12-15** (same SD card in both, simulated pumps, on the Pi itself), Pi 3B+ / Pi 4:
guest menu 0.04 / 0.02 s, drink editor 0.18 / 0.09, Drinks list 0.31 / 0.17, Dispensers 0.21 / 0.11,
Plan 0.17 / 0.09 (first time 1.5 / 0.78). The Pi 4 is about twice as fast; the **Pi 3B+ is the
choice**: fast enough, and the bots need no screen, so the kiosk estimates below no longer matter.

- **Pi 4, 2 GB** - recommended for the 15-pump bots with the Waveshare 10" kiosk: the Chromium
  kiosk takes 300-500 MB; menu pages maybe ~50-60 ms. 1 GB works if the kiosk is the only thing
  running (minimal desktop or bare kiosk, zram instead of swap on the SD card).
- **Pi 3B+, 1 GB** - fine as a server only (phones over the hotspot): maybe ~100-150 ms per page,
  ~100 MB app + hotspot. Good for the 3-pump bots (margaritabot...). Marginal for the kiosk:
  Chromium plus the weak GPU at 1280x800 - expect ~1 s page changes and jank, most likely in the
  animated LED sign and the faded robot background layered under it. If a Pi 3B+ must drive the
  screen, milestone 5 could add a "light kiosk" mode: Cog/WPE WebKit or a pared-down Chromium,
  the LED sign at a lower frame rate, no robot background on that screen.
- Pumping speed is set by the router/I2C, not the Pi.
- SD card (both): power cuts are the risk, not wear - good A1/A2 card, SQLite in WAL mode, logs
  in RAM, no swap on the card, ideally a read-only root with the database on a small data
  partition, and a database backup at start-up (milestone 5 install script).
- To check on real hardware: page timings (small benchmark script), Chromium memory over an
  evening, steady frame rate of the LED sign.

## Accessory ports on the 15-port router (2026-12-30)

J18 and J19 ("Accessory 1 / 2", from the board file) are RJ45 jacks wired straight to the Pi's SPI bus, not to the router chip:
1 = 24 V, 2 = 5 V, 3 = not connected, 4 = MISO, 5 = MOSI, 6 = SCLK, 7 = CE0 (port 1) or CE1 (port 2), 8 = ground. Added in January
2013; no Bartendro software in this repo's history uses them. The 3-port router has none. They could drive an SPI LED strip for the
bot itself, with its own supply from the 24 V. Data lines are 3.3 V only. Don't plug in network equipment (24 V on pin 1) or a dispenser.

## Dispenser LEDs (2026-10-31)

Each dispenser has an RGB LED driven by its own firmware (`firmware/dispenser/led.c`), with five
built-in patterns: idle (red -> green -> blue, ~1 s each), pouring (red <-> blue), drink done (green
pulse), clean (purple / orange), stalled (fast red blink, set by the dispenser itself). Animation
steps come from the router's sync line: one step per 10 toggles of 1.15 ms = ~12 ms
(8x longer on a 1 MHz router; the comment in `defs.h` says 1.024, but the timer counts 9, not 8). The router makes that
clock itself; the Pi only switches it on and off (off at power-on). So the LEDs go on fading after the Pi has shut
down, and no LED command, not even "off", shows until the clock runs: when
the app stops it starts the red-to-blue "pouring" fade and stops the clock at blue. Steady blue is also what the
dispensers show at power-on until the app finds them.

Like the old app, we send every LED command to all dispensers at once, so during a pour all 15
show "pouring", even the ones not in the drink. What the firmware also allows (no reflashing):
- **Per-dispenser commands**: a dispenser acts on packets for everyone or for its own id, and the
  LED commands work either way. So the pumps in the drink could show "pouring" and the rest stay
  idle or go dark, and each pump could turn green when its share is done.
- **Custom patterns**: `pattern_define` / `pattern_add_segment` / `pattern_finish` (in
  `hw/driver.py`, unused) replace a built-in pattern's colours on one dispenser - party colours.
  Only 32 segments per dispenser until it restarts (they can't be freed), and lost on a restart,
  so set them once after discovery (and again after a Reset).
- Per-dispenser commands don't resync the sync line, so those dispensers' fades may drift out of
  step. Sending "done" mid-pour adds one packet to the pour loop - time it on a real bot.

- **Movement across the bot** (2026-12-30, not tried): give each pump the same pattern starting at a different point,
  then start them together: waves, chases, a rainbow running along the pumps. There are 4 patterns the Pi can start
  (idle, pouring, done, clean), so a custom one takes the place of one of those until the power is off. A router
  reset doesn't clear them. All four LEDs of a pump always show the same color.
- **Any color at any moment** isn't possible with this firmware: it has no "show this color" command
  ([firmware plan](plans/2026-12-12-router-and-dispenser-firmware.md), step 2).

Kevin was interested ("could we make the active dispensers look different while dispensing?"); the
simulator page (`/sim`) came first so it can be built and seen without hardware. Not started.
