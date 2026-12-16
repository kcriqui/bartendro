# Architecture and code map

How the Python 3 app is built. Port old logic faithfully; when changing behaviour, say so in a
comment (e.g. "discovery retries are now bounded").

## Code map (`src/bartendro/`)

**Hardware (`hw/`)**
- `protocol.py` - packet format, CRC16, 7-bit packing; must match `firmware/common/packet.h` and
  `pack7.c` byte for byte.
- `router.py` - smbus2, I2C bus 1, address 4. Never resets within 17.5 s of the last reset (the
  15-port router runs at 1 MHz and blocks ~16 s after one; see
  [project-notes.md](project-notes.md#15-port-router-on-real-hardware-2026-12-12)). `state.py` - a
  small file in /tmp shared by the web app and `bartendro-hw`: last reset time + last discovery.
  `status_led.py` - gpiozero, BCM 24/23/25 = board pins
  18/16/22.
- `driver.py` - port of `ui/bartendro/router/driver.py` plus the pour loop of
  `mixer._dispense_recipe` (amounts under 20 ml go at half speed, except in "matched" pours).
  **Pour mixing** (2026-10-31, new): `pour_schedule()` plans when each pump runs - "matched"
  (default since 2026-12-12) starts every pump at once, the longest at the cap and each other at
  the PWM duty (`SPEED_CURVE`, measured dry; `MIN_SPEED` 128 - pumps stall below ~112) that makes
  it finish with the longest; one too small to slow down that far runs at 128 and starts late.
  Bursts slower than 192 start at full speed for 0.2 s, then drop (`set_motor_speed`: the firmware
  keeps the tick target). A speed change reaching a pump after its burst ended would start it
  with no target, so bursts must be >= 30 ticks to be kicked, a late slow-down is skipped, and
  kicked pumps are stopped at the end of the pour. Option `pump_max_speed` (192) caps every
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
  one: the firmware ignores (but ACKs) a dispense while its motor runs. Some firmware commands are ported
  but unused (comm_test, LED patterns, flush_saved_tick_count, set_liquid_level_thresholds) - keep.
  **Firmware versions** (2026-12-12): discovery asks every dispenser (`Dispenser.version`; the
  old app asked #1 only); v2 (V2 boards, pre-2014) ACKs GET_VERSION but never answers. Same
  commands otherwise. Reverse (Empty line) is refused / hidden on v2, as the old app hid it.
  `driver.version` follows #1 (status LED colours, bartendro-hw). The saved discovery keeps
  [port, id, version].
  **Retries** (2026-12-12): every command goes through `_exchange` (up to `RETRIES` = 3 tries;
  each failed try logged at DEBUG, running out of tries at ERROR). Commands that start a motor go
  through `_send_start`: resent only if the dispenser said our packet arrived garbled, or (tick
  dispenses) it says its motor isn't running - a timed run can't be asked, so it isn't resent
  after a lost ACK. Pattern segments aren't repeated (they'd be added twice). LED broadcasts
  (no ACK) are sent twice. `driver.stats` counts packets, retries, failures and their reasons.
- `simulator.py` - fake router + dispensers speaking the real protocol. `connect.py` - open the
  hardware or the simulator; on hardware, `Driver.connect()` reuses the dispensers the last
  discovery found if they all answer a ping (no reset), else discovers. `bartendro-hw discover`
  and the Reset button always discover.

**Database (`db/`)**
- `models.py` (tables), `migrations/` (Alembic, no alembic.ini; run via `db.upgrade()`),
  `importer.py` (old bartendro.db -> new, read-only, keeps ids), `options.py` (typed settings;
  password hashed - `check_password` is unused while there's no login), `recipes.py` (loads
  classics.toml), `menu.py` (what can be made; parts -> ml with strength / tartness;
  `one_bottle_away`, `suggest_bottles` beam search; `display_name` for guest names).
- Recipes are in parts, scaled to the glass size at pour time, like the old app.
  A recipe's mix is all parts or all ml / cl / oz (ml count as parts), never both: the drink
  editor and the recipe loader refuse a mix (`recipes.mixes_parts_and_ml`). Counted units (dash,
  leaf, fill) aren't part of the mix and go with either. New editor rows default to parts.
- `db.generation()` goes up on every commit (SQLAlchemy after_commit event).

**Bot (`bot.py`)** - port of mixer.py + fsm.py. One action at a time (a lock; `BusyError`), drink ->
dispenser plan, shots, test dispense, pump runs, clean (all / left #5-#11 / right #1-#4,#12-#15 on a
15-pump bot, or one pump), levels, CURRENT_SENSE / ERROR states + reset. `background=True` runs the
pumping in a thread; listeners get status / pour events.

**Web (`web/`)** - `create_app(bot)`: pages, JSON API under `/api`, WebSocket `/ws`. `server.py` =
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
lost at reboot; the event log is kept. While any flag is set since the Pi started, every Admin page
shows a yellow "Power" warning. Not on simulated pumps or the hosted demo.

**System log (`journal.py`, 2026-12-15)** - Admin > Log > "the Pi's system log" shows the Pi's
journal (`journalctl`) without a laptop: pick a boot (this one, the previous one...), all lines or
warnings and errors only, the last 500 lines newest first with the time since start-up (the clock
may only be set later in the boot), and a download of the whole boot. Earlier boots need the
persistent journal (docs/pi-setup.md). The service gets `SupplementaryGroups=systemd-journal` to
read it. Only on real hardware: not on simulated pumps or the hosted demo. Like the rest of Admin
it has no login, so anyone on the bot's Wi-Fi can read it (it shows device names and addresses).

**Simulator page (`/sim`, 2026-10-31)** - only when the pumps are simulated (`--sim N`): the
dispensers 3 wide (Kevin's bots are 3 x 5, `SIM_COLUMNS`) with their LEDs animated using the
firmware's own patterns and timing (copied from `firmware/dispenser/led.c` into `static/sim.js`),
rotors turning while pumping, ml for the current run and in total (ticks / the pump's
calibration), and the liquid level. Open it in a second window next to the menu: the "Sim" link in
the top bar (shown only when simulating) opens it in a window of its own. Fed by the WebSocket
`/ws/sim` (state sent when it changes, at most every 0.1 s). Controls: **Jam** (the pump stalls
when it runs, like a blocked tube: current sense, blinking red, the bot asks for a reset) and
level buttons (Full / Low / Out; only used with "use liquid level sensors" on).
`--sim-view-only` hides them and refuses `/api/sim/...` (for a public copy; the hosted demo keeps them). The simulator
(`hw/simulator.py`) behaves like the firmware here: a stalled dispenser ignores motor and LED
commands until the router's reset restarts it.

**Other:** `config.py` (per-bot TOML, `docs/bartendro.example.toml`), `cli.py` (`bartendro-hw`),
`dbcli.py` (`bartendro-db`), `showcase.py` (bundled drinks + 15 bottles + a demo party for
`--showcase`).

**Scripts:** `render_old_ui.py` (renders the original Python 2 templates to build/old-ui),
`trace_robot.py` (partyrobot.png -> `_robot.html`), `check_demo_log.py` / `demo-log-summary.js`
(demo logs, see [hosting.md](hosting.md)). `scripts/user_button.py`, `restartd.conf`,
`start_bartendro.sh` are the original project's (Python 2) - not part of the rewrite.

## Web app

- **Stack:** FastAPI + Jinja templates + ~400 lines of plain JS. No htmx or CDN: the bot's hotspot
  has no internet. WebSocket pushes pour status to every screen. **No login** (Kevin's call): anyone
  on the bot's WiFi can use admin. Kiosk on localhost and phones at the same time.
- **Look:** the original Bartendro theme by default (colours from `ui/content/static/css/bartendro.css`,
  logo and robot images).
- **Menu:** "Our Favorites" (2 rows of 2) + a button per category (`/menu/<section>`) + All drinks.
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

## Speed and cores (2026-10-02)

- Guest pages ~6 ms on Kevin's Ryzen 9 7945HX (was ~37 ms). A Pi 4 is maybe 8-10x slower than that
  PC. The makeable-drinks list is cached until the next commit (`db.generation()`) or 60 s;
  templates are read once unless `--dev` (checking them per request was ~60% of the time on the NAS
  share); responses are gzipped (menu pages ~35-40 KB -> ~10 KB).
- **Admin pages on a Pi 3B+ (2026-12-15):** drinks are loaded with their ingredients in a few
  queries (`menu.load_drinks`), not several per drink, and the bottle plan's search is remembered
  per set of recipes (`menu._best_bottles`). Drink editor 0.59 -> 0.18 s, Drinks 0.51 -> 0.31,
  Dispensers 0.31 -> 0.21, Plan 1.6 -> 0.17 (the first time after a recipe change still 1.5).
- **One process, about one core, by design.** uvicorn runs one worker; page requests use a small
  thread pool and pours run in a background thread, but Python runs one thread at a time and the
  work is mostly waiting on the serial / I2C link. Several processes would break the pour lock,
  the shared status, the WebSocket broadcast and the cache, and could fight over the serial port.
  On a Pi 4 the other cores go to Chromium (kiosk), the hotspot and the OS. If heavy computing ever
  appears, move it to a separate worker process, not the one that owns the pumps.
- Not worth doing before measuring on a Pi: making the ~32 KB inline robot SVG a cached file;
  caching "what can be made" on admin pages.

## Schema changes

Edit `models.py`, then `bartendro-db --db scratch.db revision -m "..."`, review the generated file
(add `server_default` for new NOT NULL columns), rename it to `000N_<name>.py` with revision
"000N" like the others, and bump the latest-version checks in `tests/test_db.py`
(test_upgrade_keeps_data, test_dbcli). `test_migrations_match_models` fails until the migration
exists; `test_upgrade_keeps_data` checks a populated db survives. Migrations run with foreign keys
off in one transaction (`db/migrations/env.py`) - batch mode drops and recreates tables, which
otherwise breaks or cascade-deletes referencing rows. New options need no migration (missing keys
read as their default, `db/options.py`); options with a fixed list of values go in `CHOICES`
(shown as a drop-down on Admin > Options). Enum columns store values
(`values_callable`); keep `str` + `Enum` (not `StrEnum`: `str()` of the members differs).
