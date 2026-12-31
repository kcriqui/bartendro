# Architecture and code map

How the Python 3 app is built. Port old logic faithfully; when changing behaviour, say so in a
comment (e.g. "discovery retries are now bounded").

## Code map (`src/bartendro/`)

**Hardware (`hw/`)**
- `protocol.py` - packet format, CRC16, 7-bit packing; must match `firmware/common/packet.h` and
  `pack7.c` byte for byte.
- `router.py` - smbus2, I2C bus 1, address 4. Never resets within 17.5 s of the last reset
  (some 15-port routers run at 1 MHz and block ~16 s after one), or 3.5 s if that reset showed the
  router to be fast (`Driver._watch_reset` times how soon a dispenser restarts; see
  [project-notes.md](project-notes.md#15-port-router-on-real-hardware-2026-12-12)). `state.py` - a
  small file in /tmp shared by the web app and `bartendro-hw`: last reset time + last discovery.
  `status_led.py` - gpiozero, BCM 24/23/25 = board pins
  18/16/22.
- `driver.py` - port of `ui/bartendro/router/driver.py` plus the pour loop of
  `mixer._dispense_recipe` (amounts under 20 ml go at half speed, except in "matched" pours).
  How a pour reads in the code: `pour_jobs()` turns ml into ticks per pump, `pour_schedule()`
  plans the bursts, and `Driver.pour_ml()` loops over a `_Pour` (the bursts still to start, the
  pumps running, the slow-downs due) until every pump has stopped. `measure_speeds()` is one
  `_start_speed_step` / `_time_speed_step` pair per speed.
  **Pour mixing** (2026-10-31, new): `pour_schedule()` plans when each pump runs - "matched"
  (default since 2026-12-12) starts every pump at once, the longest at the cap and each other at
  the PWM duty (`SPEED_CURVE`, measured dry; `MIN_SPEED` 128 - pumps stall below ~112) that makes
  it finish with the longest; one too small to slow down that far runs at 128 and starts late.
  Bursts slower than 192 start at full speed for 0.2 s, then drop (`set_motor_speed`: the firmware
  keeps the tick target). A speed change reaching a pump after its burst ended would start it
  with no target, so bursts must be >= 30 ticks to be kicked, a late slow-down is skipped (by
  the clock just before it is sent), it is sent once with a 0.1 s wait for its ACK (a retry
  seconds later is what arrived after the burst), and a slowed pump is told to stop as soon as
  its burst is over. Option `pump_max_speed` (192) caps every
  drink and shot pump; priming and cleaning stay at full speed. **Pump speeds** (2026-12-12):
  cleaning (option `calibrate_when_cleaning`, on) runs `driver.measure_speeds()` instead of 10 s
  at full speed - every pump at once, ~3 s at each of 255/192/160/128, timed from the status polls
  (the midpoint of the last "running" and first "stopped"); the bot blends each result 50/50 with
  the stored one (`dispenser.speeds`, JSON {duty: ticks/s}; migration 0008) and logs a change of
  more than 30%. Pours use each pump's own curve (`pump_rate`), else `SPEED_CURVE` x
  `pump_ticks_per_second`. Admin > Dispensers shows each curve. "pulsed" splits the shorter pours
  into up to N bursts (option `pour_pulses`, 6) spread over the longest pour, "together" starts
  them late so all finish at once, "off" = the old app (all start at once, so the smallest pours
  finish first and the top of the glass is the longest pour - usually the booze). Timed with
  option `pump_ticks_per_second` (27: measured 26-29 dry, 2026-12-12). A pump's next burst waits for its last
  one: the firmware ignores (but ACKs) a dispense while it counts itself as dispensing. Some firmware commands are ported
  but unused (comm_test, LED patterns, flush_saved_tick_count, set_liquid_level_thresholds) - keep.
  **Firmware versions** (2026-12-12): discovery asks every dispenser (`Dispenser.version`; the
  old app asked #1 only); v2 (V2 boards, pre-2014) ACKs GET_VERSION but never answers. Same
  commands otherwise. Reverse (Empty line) is refused / hidden on v2, as the old app hid it.
  `driver.version` follows #1 (status LED colours, bartendro-hw). The saved discovery keeps
  [port, id, version].
  **Replaced pumps** (2026-12-30): `Bot._note_replaced()`, at the end of every pump check, compares
  each pump's id with the last one seen on its number (`dispenser.pump_id`, migration 0009). A new
  id: the old calibration and speeds are dropped (written to the log), the average `ticks_per_ml`
  of the bot's other calibrated pumps is used, and `dispenser.replaced` shows a note on Admin >
  Dispensers until a new value is saved or "Keep this setting" is pressed. It never stops pours. A
  pump that only moved here from another number keeps its own values. Skipped for simulated pumps,
  and when pumps are numbered in the order found and not all of the expected ones are there.
  **Retries** (2026-12-12): every command goes through `_exchange` (up to `RETRIES` = 3 tries;
  each failed try logged at DEBUG, running out of tries at ERROR). Commands that start a motor go
  through `_send_start`: resent only if the dispenser said our packet arrived garbled, or (tick
  dispenses) it says it isn't dispensing while a burst that had arrived would still be going.
  The wait for a start command's ACK is 0.1 s, so the question is asked ~0.15 s after the send;
  only a burst under ~6 ticks can be over by then, and it is not sent again (counted in
  `stats["start unsure"]`): until 2026-12-15 the wait was 2 s and a short burst whose ACK was
  lost was poured twice. A timed run can't be asked, so it isn't resent
  after a lost ACK. Pattern segments aren't repeated (they'd be added twice). LED broadcasts
  (no ACK) are sent twice. `driver.stats` counts packets, retries, failures and their reasons.
  **A pour cut short** (2026-12-15; a stall, a start command that failed): nothing more is
  started and the pumps already running finish the bursts they are on (`_let_finish`), as in the
  old app; then the error is reported. They can't just be stopped: the firmware has no cancel,
  and a dispenser stopped part-way keeps counting itself as dispensing, through the router's
  reset, and pours wrong amounts until its power is cycled (see the simulator notes below).
  A pump that stops answering is given up after 10 s (`STATUS_SILENCE_GIVE_UP`, 2026-12-30; it
  held the pour up until its 120 s ran out). Same in `measure_speeds`; a pump too slow to finish a step has its count run off at full
  speed. Only a pour out of time (120 s) or an interrupt stops pumps part-way.
  `Driver.stuck()` lists dispensers in that state.
  **Checks after every discovery and at start-up** (`Bot._check_pumps`, 2026-12-15): a stuck
  dispenser puts the bot in ERROR with what to do; no pours until a Reset finds things right.
  Fewer dispensers than `[hardware] dispensers` in the bot's config (after one more discovery):
  if that is also the number of router ports, they are numbered by port (`Driver.number_by_port`)
  and **the bot runs without the missing ones** (2026-12-30): `Bot.pumps` (the numbers that
  answer) is what menus, shots, cleaning, priming and level checks use, `Bot.missing` what the
  pages show. A second Reset with the same pumps missing doesn't look twice. Otherwise pumps are
  numbered in the order found, a missing one would shift every later pump to the next bottle, and
  the bot goes to ERROR. Same when no pump answers at all. Two dispensers with one id both count
  as missing. The app can't tell that a dispenser is plugged into another one's port. Without `dispensers` in the config the count isn't
  checked. Discovery asks a port again if even one byte came back. It then drops
  whatever gives no firmware version and doesn't ACK a ping: an empty jack can echo the id query's
  `?` and pass for a dispenser with id 3F (seen on a real bot, 2026-12-30).
  **Only a Reset clears ERROR / CURRENT_SENSE** (`Bot._fault`, 2026-12-15): cleaning, running a
  pump, a test pour and a level check are allowed on a bot that needs a reset, and afterwards it
  says so again (they used to end in READY). `bartendro-web --sim N` is a bot of its own: N
  pumps, no count checked, whatever the config file found says about the real bot.
- `simulator.py` - fake router + dispensers speaking the real protocol, modelled on the firmware
  source (see "The simulator follows the firmware" below). `connect.py` - open the
  hardware or the simulator; on hardware, `Driver.connect()` reuses the dispensers the last
  discovery found if they all answer a ping (no reset), else discovers. `bartendro-hw discover`
  and the Reset button always discover.

**Database (`db/`)**
- `models.py` (tables), `migrations/` (Alembic, no alembic.ini; run via `db.upgrade()`),
  `importer.py` (old bartendro.db -> new, read-only, keeps ids), `options.py` (typed settings;
  the admin password hashed), `recipes.py` (loads
  classics.toml), `menu.py` (what can be made; parts -> ml with strength / tartness;
  `one_bottle_away`, `suggest_bottles` beam search; `display_name` for guest names).
- Recipes are in parts, scaled to the glass size at pour time, like the old app.
  A recipe's mix is all parts or all ml / cl / oz (ml count as parts), never both: the drink
  editor and the recipe loader refuse a mix (`recipes.mixes_parts_and_ml`). Counted units (dash,
  leaf, fill) aren't part of the mix and go with either. New editor rows default to parts.
- `db.Changes` (the bot has one, `bot.changes`) tells when the database has changed:
  `version()` is SQLite's own count of the commits that changed the file (`PRAGMA data_version`),
  by this program or another (`bartendro-db load-recipes` while the bot runs). A pour-log row
  is the one write that doesn't count: SQLite leaves out the commits of the connection that
  asks, so the bot writes the pour log through `changes.quiet()`, a session on that connection.

**Bot (`bot.py`)** - port of mixer.py + fsm.py. One action at a time (a lock; `BusyError`), drink ->
dispenser plan, shots, test dispense, pump runs, clean (all / left #5-#11 / right #1-#4,#12-#15 on a
15-pump bot, or one pump), levels, CURRENT_SENSE / ERROR states + reset. `background=True` runs the
pumping in a thread; listeners get status / pour events. Planning is in two parts: `plan_pour(drink,
stock, options)` works a plan out and reads nothing; `Bot.plan_drink` reads the drink, the bottles
(`menu.stock`) and the options from the database (5 queries) and calls it. A pour always goes
through `plan_drink`; only the drink page's amounts are worked out from what the web app keeps.

**Web (`web/`)** - `create_app(bot)` in `__init__.py` only puts the app together; the pages are in
one module per group, each an `APIRouter` (split up 2026-12-15, same URLs):
- `site.py` - `Site`: what every page shares (the bot, the database, the templates, the open
  screens, the party being shown, the drinks kept in memory) and the small helpers. Handlers get
  it as `site: SiteDep`. `site.kept()` gives a `Kept`: every drink with its ingredients and menu
  sections, what's on the pumps and on hand, the options, and the drinks on the menu now - read
  once and used by guest and admin pages alike until the database changes (see Speed below).
- `guest.py` - menu, drink page, shots, the "is this the internet?" answers for the hotspot.
- `admin.py` - dispensers, on hand, ingredients, options, logs. `admin_drinks.py` - drink list and
  editor, loading recipes, the bottle plan. `admin_parties.py` - parties and their logos.
- `api.py` - JSON API under `/api` and WebSocket `/ws`. `simpage.py` - the simulator page `/sim`
  and `/ws/sim` (only mounted with simulated pumps).

`server.py` =
`bartendro-web [--sim N] [--sim-view-only] [--dev] [--start-from FILE] [--access-log FILE] [--showcase] [--banner ...]
[--no-uploads]`, port 8080. `templates/`, `static/` (style.css, app.js, led-font.js), `theme.py`
(party colours -> CSS variables; logos in `<db dir>/uploads`).

**Event log (`eventlog.py`, 2026-12-12)** - `bartendro-web` keeps `bartendro-events.log` next to
the database: everything logged at INFO or above under `bartendro` (state changes, each pour with
its packet and retry counts, discoveries, resets, errors with tracebacks); rotated at 500 KB, 3
old files kept. Admin Log page: "Errors and events", newest first, an errors-only filter, and
`/admin/events.log` downloads the whole log. For looking into a bot that misbehaved at a party.

**Power watch (`hw/power.py`, 2026-12-15)** - on a real Pi, `bartendro-web` reads the firmware's
power flags (`vcgencmd get_throttled`; the kernel's `rpi_volt` sensor if there's no vcgencmd) every
5 s and logs each change to the event log: under-voltage, CPU speed capped, throttled, temperature
limit, when each starts (with "while pouring" if a pour was running), ends, or happened between two
reads, and at start anything that already happened since boot. The system journal is in memory and
lost at reboot; the event log is kept. Since 2026-12-21 every page, guests' too,
has a "Low power" tag at the top ("Running slow" if it's throttled for another reason) while the Pi is
slowed down and for a minute after: dips of a few seconds come in runs. It opens the box on the Admin pages:
what is wrong now or since the Pi started, what to check, and "Low voltage on 2 of the last 7 days",
read from the event log at start-up because a restart clears the Pi's own flags. Both change live (a
`power` event on `/ws`); neither stops a pour. Heat alone shows in Admin only. Not on simulated pumps
or the hosted demo.

**Shut down and Restart (`hw/turn_off.py`, 2026-12-19)** - Admin > Dispensers > Power, on a real Pi
only: cutting the power while something is being saved can damage the SD card. `Bot.close()` refuses
while a pump is in use, then lets nothing new start; every open screen gets a `turning_off` event (a
pop-up with no button, closed by the status sent when the bot is back); then `sudo systemctl
poweroff` or `reboot`, and systemd stops the app as usual. If the Pi refuses, the bot carries on.
`install-service.sh` adds a sudo rule for exactly those two commands. Simulated copies and the
hosted demo never get the buttons, and their API answers 404. Like the rest of Admin there is no
login: anyone on the bot's Wi-Fi can press them.

**System log (`journal.py`, 2026-12-15)** - Admin > Log > "the Pi's system log" shows the Pi's
journal (`journalctl`) without a laptop: pick a boot (this one, the previous one...), all lines or
warnings and errors only, the last 500 lines newest first with the time since start-up (the clock
may only be set later in the boot), and a download of the whole boot. Earlier boots need the
persistent journal (docs/pi-setup.md). The service gets `SupplementaryGroups=systemd-journal` to
read it. Only on real hardware: not on simulated pumps or the hosted demo. Like the rest of Admin
it is open to anyone on the bot's Wi-Fi unless an admin password is set (it shows device names and
addresses).

**Admin password (`web/auth.py`, 2026-12-30)** - optional; a bot starts without one and Admin is open.
Set, change or (both fields empty) remove it under Admin > Options, or with `bartendro-db set-password`,
which is also the way back in when it's forgotten. With one set, `/admin/...` and the API calls its
buttons make need a login; the menu, drinks, shots, the status socket and the error pop-up's Reset
never do. A login lasts 12 hours on that screen; changing the password logs out every other one.
Handlers are behind it by their router: `dependencies=[AdminOnly]` in the admin files, `admin_router`
in `api.py`. `tests/test_auth.py` lists every open address, so a new one fails there until it's
decided. Wrong guesses go in the event log and take a second each, one at a time. There's no
HTTPS on the bot's Wi-Fi, so the password can be overheard there: use one that's used nowhere else.
With `--no-uploads` (a public copy) the page doesn't offer it, or a visitor could lock the others out.

**Simulator page (`/sim`, 2026-10-31)** - only when the pumps are simulated (`--sim N`): the
dispensers 3 wide (Kevin's bots are 3 x 5, `SIM_COLUMNS`) with their LEDs animated using the
firmware's own patterns and timing (copied from `firmware/dispenser/led.c` into `static/sim.js`),
rotors turning while pumping, ml for the current run and in total (ticks / the pump's
calibration), and the liquid level. Open it in a second window next to the menu: the "Sim" link in
the top bar (shown only when simulating) opens it in a window of its own. Fed by the WebSocket
`/ws/sim` (state sent when it changes, at most every 0.1 s). Controls: **Jam** (the pump stalls
when it runs, like a blocked tube: current sense, blinking red, the bot asks for a reset) and
level buttons (Full / Low / Out; only used with "use liquid level sensors" on).
`--sim-view-only` hides them and refuses `/api/sim/...` (for a public copy; the hosted demo keeps them).

**The simulator follows the firmware (`hw/simulator.py`, rewritten 2026-12-15)** from
`firmware/dispenser/dispenser.c`, `common/serial.c` and `router/router.c`, function by function,
after a code review found the old model differed from the firmware exactly where the driver was
wrong. `tests/test_simulator.py` pins each behaviour to the firmware code it comes from. If the
simulator and the firmware disagree, the firmware is right. What a driver change has to live with:
- **"Dispensing" is a flag, not the motor.** A tick dispense sets the flag and a target; only
  reaching the target, or a stall of that pump, clears them. Speed 0 stops the motor and leaves
  both. While the flag is set a new dispense is ACKed and ignored.
- **The router's reset is not a restart.** It clears the stall flag, sets the direction to
  forward, stops the motor and goes back to the id phase. The flag, target and tick counter stay.
  Only a power cycle clears them (`SimDispenser.power_cycle()`).
- **A speed command on an idle pump runs it with no target**, until told to stop, and
  `is_dispensing` answers "no" all the while. On a pump stopped mid-count it finishes the old count.
- **Packets:** every ACK is sent twice; after a reply the dispenser takes the next byte it hears
  as the Pi's ACK; a timed run (`TIME_DISPENSE`) blocks the dispenser until it ends; the liquid
  level is only measured when asked; a dispenser with id 0 or 255 says nothing at all.
- **Time:** bytes take 1.04 ms each (9600 baud), a read waits for its timeout, port selection and
  the reset pulse take as long as on the bot. `SimBus.time_scale` speeds all of it up together
  with the pumps (tests use 10-1000), so "which comes first" stays as on real hardware. At high
  scales Python's own time counts for more than on the bot: timing tests use 1-10.
- Pumps turn at 27 ticks/s at full speed and follow the measured duty curve (nothing below ~100).
- `SimBus.fault` lets a test lose a packet or its reply.
- Not modelled: garbled bytes, motor inertia, the debug text interface's commands, custom LED
  patterns, a reset sent while the router is still busy with the last one.

`tests/test_findings.py` holds pump faults that are known and not fixed yet, as tests that are
expected to fail (strict: fixing one means removing its mark).

**Other:** `config.py` (per-bot TOML, `docs/bartendro.example.toml`), `cli.py` (`bartendro-hw`),
`dbcli.py` (`bartendro-db`), `showcase.py` (bundled drinks + 15 bottles + a demo party for
`--showcase`).

**Scripts:** `render_old_ui.py` (renders the original Python 2 templates to build/old-ui),
`trace_robot.py` (partyrobot.png -> `_robot.html`), `check_demo_log.py` / `demo-log-summary.js`
(demo logs, see [hosting.md](hosting.md)). `scripts/user_button.py`, `restartd.conf`,
`start_bartendro.sh` are the original project's (Python 2) - not part of the rewrite.

## Web app

- **The server decides amounts** (2026-12-15): a drink can be at most twice its normal size
  (`bot.MAX_SIZE_FACTOR`, what the drink page's "+" reaches); shots and test pours are always the
  option's size (`/api/shot` and `/api/dispenser/N/test` take no amount); a pump's ticks/ml must
  be 1-10 (`driver.MIN_/MAX_TICKS_PER_ML`), checked where it is saved, ignored with a warning if
  an older value is out of range, and refused by the driver as the last stop. Before, one typo
  in the ticks/ml box or one hand-made request poured a litre.
- **Pop-ups** (`app.js`): the "Pouring..." pop-up has no button, so a status that says the bot is
  no longer pouring closes it (the page gets one whenever its WebSocket reconnects). Before, a
  phone that slept or lost Wi-Fi mid-pour kept it until the page was reloaded.
  `tests/test_app_js.py` runs the real app.js in Node against a stub page (skipped without Node).
- **Stopping the service** (2026-12-15): `/ws` and `/ws/sim` watch for their socket closing
  (`until_closed` in `web/site.py`); they only send, and with nothing to send they used to keep uvicorn from
  ever finishing its shutdown, so every restart on the Pi ran into systemd's 30 s and was killed.
  After uvicorn has shut down, `Bot.shutdown()` refuses new actions, gives a pour in progress
  20 s to end and be logged, then tells every motor to stop and sets the dispensers' LEDs to steady blue
  (since 2026-12-30; `Bot._start` starts the idle fade again). A pour still running after that is
  left alone: its counts end by themselves, and stopping a pump part-way would leave it stuck.
  `server.py` takes over SIGTERM for this (uvicorn re-sends the signal that stopped it, which
  would end the process before any of it ran). `tests/test_shutdown.py` stops the real server.
- **Start-up** (`Bot._start`): pumps still on a count get 20 s to finish (a copy that was killed
  mid-pour), then every motor is told to stop (one left running with no count would run for
  ever: real dispensers aren't reset at start-up when they still answer), then the pump checks
  above.

- **Stack:** FastAPI + Jinja templates + ~400 lines of plain JS. No htmx or CDN: the bot's hotspot
  has no internet. WebSocket pushes pour status to every screen. No login for guests; Admin has an
  optional password (above). Kiosk on localhost and phones at the same time.
- **Look:** the original Bartendro theme by default (colours from `ui/content/static/css/bartendro.css`,
  logo and robot images).
- **Corner of every page:** the Bartendro logo, and the build date and time under the party name
  (`build.py`: the last commit in a clone, the image's BUILD file in the demo) until there are release
  numbers. A party's own logo is the home screen's banner.
- **Menu:** "Our Favorites" (six: 3 rows of 2 in portrait, 2 rows of 3 in landscape; each card is one button,
  `_drinks.html`, also used by the category pages; shots look the same in green) + a button per category (`/menu/<section>`) + All drinks.
  A drink with several spirits is in each spirit's section (Long Island: Vodka, Tequila, Rum, Gin);
  spirits are recognised by name (`menu.SPIRIT_WORDS`), not ABV - old dbs have wrong ABVs.
- **Guest names:** guests see "Tommy's Margarita" for "Margarita, Tommy's" (`menu.display_name`, the
  `guest` template filter, `web.guest_event` for pour messages); admin keeps the real names and
  menus sort by them ([recipes.md](recipes.md#names)).
- **Parties** (Admin > Parties): theme colours, title, welcome line, optional banner image, drink
  list (one active at a time; preview with `?party=<id>`), robot (`Party.robot`) and LED sign
  (`Party.marquee`).
- **Menu art:** the party's banner on top (if any) and the robot big and faded behind the menus
  (below the banner), on the menu, section and shots pages (shots: on the right).
  - `templates/_robot.html` - the original `partyrobot.png` traced to inline SVG by
    `scripts/trace_robot.py` (re-run it, don't hand-edit). Coloured by `--robot`, `--robot-tray`,
    `--robot-drink`, `--robot-dots`; a party's colours set them (tray <- frame, drink + dots <-
    button; `web/theme.py`).
  - `templates/_bar2d2.html` - the Bar2D2 robot, hand-drawn SVG, `--b2-*` colours.
  - `templates/_robot_bg.html` picks one per party (`ROBOTS` in web: "" = party robot, "bar2d2").
  - LED sign: rainbow dot-matrix text scrolling at the top of the menu, drawn on a canvas by app.js
    `ledSign` (16 LED rows, dark LEDs cached, redraws only when the text moves) with the 9x15 bold
    font in `static/led-font.js`.
  - Reference pictures: `docs/images/`. Party banner files: `deploy/uploads/` (copied by
    `--start-from`).
- **Drink page:** Size, Strength and (on drinks with a sweet or tart ingredient) Sweet / Tart
  buttons, Taster (shown by default) and Pour. Every pour - drinks, tasters, shots - first shows a
  "Place cup under spout" pop-up with a big OK (app.js `placeCup`), listing any by-hand steps
  that come before the pour.
- **Admin:** drink editor with live preview and a floating Save / Back / Duplicate / Delete bar
  (`.action-bar`, sticky; nothing above it may set overflow, so the robot backdrop clips itself), dispenser cards that
  save on change (bottle, Empty line / Prime / Test / Clean, each with a confirm; "N drink(s)"
  opens the drinks that use the bottle; ticks/ml only shows when set), on-hand list, "one step
  away", bottle planner, parties, options, pour log. The Drinks and Ingredients lists sort by
  any column (app.js `sortableTable`); Drinks has a "Can make now" filter.
- **Static files** load with `?v=<newest file time>` so a tablet doesn't keep old copies after an
  update.
- **Crawlers:** `/robots.txt` disallows everything and every page has `noindex, nofollow`
  (2026-10-06, after ClaudeBot crawled the public demo's admin pages).
- **Access log:** `--access-log FILE` writes one JSON line per request / WebSocket (rotated 5 MB x
  5); the container's own health check isn't logged.

**Level test** (2026-12-30, `/admin/levels`): the page asks `/api/levels/read` for a new set of readings about
every 1.5 s while it is on screen. `Bot.read_levels()` changes no bottle's level and not the bot's state, and lets go of the bot's
lock after every pump, so someone ordering a drink meanwhile isn't told the bot is busy.

## Speed and cores (2026-10-02)

- Guest pages ~6 ms on Kevin's Ryzen 9 7945HX (was ~37 ms). A Pi 4 is maybe 8-10x slower than that
  PC. Templates are read once unless `--dev` (checking them per request was ~60% of the time on the
  NAS share); responses are gzipped (menu pages ~35-40 KB -> ~10 KB).
- **Admin pages on a Pi 3B+ (2026-12-15):** drinks are loaded with their ingredients in a few
  queries (`menu.load_drinks`), not several per drink, and the bottle plan's search is remembered
  per set of recipes (`menu._best_bottles`). Drink editor 0.59 -> 0.18 s, Drinks 0.51 -> 0.31,
  Dispensers 0.31 -> 0.21, Plan 1.6 -> 0.17 (the first time after a recipe change still 1.5).
- **Page times on a Pi 3B+ (2026-12-16).** A read through SQLAlchemy costs 1.3-2.7 ms there
  (SQLite itself 0.03 ms), and pages made 28-78 of them; another database would not have helped,
  fewer reads did. What was done, with the same pages and answers as before (checked by running
  old and new code through 16,000 requests on two databases):
  - `Site.kept()`: the drinks, bottles and options are read once and kept until
    `bot.changes.version()` changes, the bot finds a different number of dispensers, or 10
    minutes pass (`KEEP_AT_MOST`). The version is asked for before reading and the reading has
    its own session, so what is kept is never older than its version. The kept drinks are
    shared and their session is closed: pages read them, never change them; an editing page
    loads its own copy. Before, the menu's list was read again after every pour (the pour-log
    commit) and every 60 s, and the admin pages read all the drinks on every load.
  - `options.get_all` is one query (was one per option, half a simple page's time);
    `menu.stock` reads the bottles and what's on hand in two.
  - The drink page carries its first amounts (`Bartendro.drinkPage({...})`) instead of fetching
    `/api/drink/<id>/plan` once loaded; + and - still ask, and that answer comes from what is kept.
    Pages are sent with `Cache-Control: no-store`, so Back loads them again instead of showing a
    saved copy with old amounts.
  - `menu._best_bottles` works on whole numbers with a bit per ingredient and scores a bigger
    set from the set it grew from (15 pumps: 10.8 s -> 0.7 s; a test holds it to the plain version).
  - gzip level 4 instead of 9 (3 ms a menu page instead of 12; pages 3-8% bigger); the bundled
    recipes' count on Admin > Drinks is read again only when the file changes.

  Median ms, old -> new: home 51 -> 21 (after a pour or a quiet minute 185 -> 21), drink page
  with its amounts 212 -> 14, a + or - tap 154 -> 8, Shots 74 -> 20, Dispensers 232 -> 79,
  Drinks 305 -> 67, drink editor 179 -> 32, party editor 254 -> 37, Plan 178 -> 25. The first
  page after a change in Admin still reads everything again (about 0.18 s).
- **What a screen itself spends** (the part the numbers above leave out): the last line of every
  Admin page, "This page: waited N ms for the bot, on screen after N ms", opens into the same
  for the last 8 pages that tab opened, the menu's included. It is the browser's own clock
  (app.js `pageTimes`, Navigation and Paint Timing; nothing is sent to the bot): every page notes
  its times in the tab's sessionStorage and only the Admin pages show them. "Tap" is finger
  down until the page was asked for (the press is noted on the page before); "on screen" minus
  "waited" is the screen's own work. A browser too old to report its first drawing (before
  2017) gets the first frame after the page loaded instead.
- **One process, about one core, by design.** uvicorn runs one worker; page requests use a small
  thread pool and pours run in a background thread, but Python runs one thread at a time and the
  work is mostly waiting on the serial / I2C link. Several processes would break the pour lock,
  the shared status, the WebSocket broadcast and the cache, and could fight over the serial port.
  The other cores go to the hotspot and the OS. If heavy computing ever
  appears, move it to a separate worker process, not the one that owns the pumps.
- Not worth doing before measuring on a Pi: making the ~32 KB inline robot SVG a cached file.

## Schema changes

Edit `models.py`, then `bartendro-db --db scratch.db revision -m "..."`, review the generated file
(add `server_default` for new NOT NULL columns), rename it to `000N_<name>.py` with revision
"000N" like the others, and bump the latest-version checks in `tests/test_db.py`
(test_upgrade_keeps_data, test_dbcli). `test_migrations_match_models` fails until the migration
exists; `test_upgrade_keeps_data` checks a populated db survives. Migrations run with foreign keys
off in one transaction (`db/migrations/env.py`) - batch mode drops and recreates tables, which
otherwise breaks or cascade-deletes referencing rows. Enforcement is switched back on afterwards
and checked (until 2026-12-15 the "on" was ignored, the app ran without it, and deleting a
poured drink left `pour_log` / `party_drink` rows pointing at nothing, which stopped the next
start). Rows like that are repaired at start by their reference's ON DELETE rule, with a
warning in the log; only a reference a migration itself breaks stops the upgrade.
**The database file** is in SQLite's write-ahead-log mode (`db.upgrade` switches it; 2026-12-15):
readers and the writer don't block each other. Before, a page loading as a pour ended could lock
the pour-log commit out for 5 s and put the bot in ERROR. The last commits are in
`<file>-wal` until SQLite folds them in, so **never copy a database by copying the file**: use
`bartendro-db backup DEST` (or `db.copy_database`; `--start-from` uses it), which gives one
plain file. `db.remove_database` deletes the side files too. A pour that can't be logged is
logged as an error and still counts as poured. New options need no migration (missing keys
read as their default, `db/options.py`); options with a fixed list of values go in `CHOICES`
(shown as a drop-down on Admin > Options). Enum columns store values
(`values_callable`); keep `str` + `Enum` (not `StrEnum`: `str()` of the members differs).
