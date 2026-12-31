# Roadmap

## Goal

Replace the Python 2 Pi software (`ui/`) with a maintainable Python 3 app, keeping the original
router board, peristaltic dispensers and AVR firmware (`firmware/`; works with unmodified boards). Target bots:
2 full Bartendros (15 dispensers each), plus 2-3 small 3-pump bots ("margaritabot",
"manhattanbot") on the 3-port mini-router. **Pi 3B+ or Pi 4 only**, on Raspberry Pi
OS Bookworm (Python 3.11) or Trixie (3.13): keep the code 3.11-compatible. One codebase, per-bot config.

**A Pi 3B+ (1 GB) is the choice** now that guests use tablets and phones and the bot needs no
screen of its own (no Chromium kiosk on the Pi). On a Pi 4 (2026-12-15) the web app uses about
90 MB and the whole system (Bookworm Lite, hotspot, USB Wi-Fi) about 240 MB, idling at ~1% CPU.
Set up on a 3B+ with Trixie the same day: all tests pass, pages take 0.05-0.3 s, ~90 MB for
the app, 2 dispensers found. A Pi 4 is about twice as fast, but the 3B+ is fast enough. Still to check there: under-voltage with pumps running.

## Milestones

1. **Hardware layer + `bartendro-hw` CLI** - code done 2026-10-01, checked
   against the firmware's pack7.c (500 packets identical); since 2026-12-12 also on a real 15-port
   router with 2 dispensers, and since 2026-12-27 in a full 15-pump bot, calibrated and pouring water.
   Next: finish the checks there
   ([pi-setup.md](pi-setup.md), "What to check on real hardware") and fix what turns up.
2. **Database** - done 2026-10-01: SQLAlchemy 2 + Alembic on SQLite, importer for old
   `bartendro.db` files (`--no-logs --no-settings` = recipes + bottles only), per-bot TOML config,
   `bartendro-db` CLI ([project-notes.md](project-notes.md#bot-database-2026-10-02)).
3. **Web app** - done 2026-10-01/02: FastAPI + Jinja + plain JS, WebSocket status,
   original Bartendro look, menus by category, parties, admin editor, simulator page, pulsed pours
   ([architecture.md](architecture.md#web-app)). Not done yet: old-db upload in the UI,
   liquid-level calibration page. The old app's shotbot option switches the Shots page, "feeling lucky"
   opens a random drink (without pouring it), turbo mode is dropped.
4. **Recipe database** - done 2026-10-01: `src/bartendro/data/classics.toml`, 62 drinks
   ([recipes.md](recipes.md)).
5. **Install script / systemd service, NetworkManager hotspot** - started:
   the web app starts at boot (`deploy/pi/install-service.sh`, 2026-12-13) and the built-in Wi-Fi
   is the party hotspot from every boot (`deploy/pi/setup-hotspot.sh`). Parties without internet
   (hotspot, captive menu, the time from the tablet; the router's clock chip isn't usable yet): [plan](plans/2026-12-12-offline-party-network-and-clock.md).
   Includes SD-card protection ([project-notes.md](project-notes.md#pi-model-and-performance-2026-10-02)).
   Dropped 2026-12-15: a Chromium kiosk on a screen attached to the bot - guests and Admin use
   tablets and phones.
   Setting up a new SD card is documented ([pi-setup.md](pi-setup.md)), login user `bartendro`.
   To do: cut it down to Raspberry Pi Imager, then one script.

Then: small-pour tuning with real pumps and a scale ([recipes.md](recipes.md#small-pours)), per-pump
dispenser LEDs ([project-notes.md](project-notes.md#dispenser-leds-2026-10-31)), and the UI ideas in
[../Davids-ideas.md](../Davids-ideas.md).

## Long term: new router and dispenser firmware (optional)

The Python 3 app works with the boards exactly as they are - most bots can't be reflashed, so
that stays the baseline. For bots whose owners can reflash them (at least 4 so far), a firmware
rewrite could make them more reliable: some 15-port routers run at 1 MHz (CKDIV8 left set; fixable with a programmer alone) and the router
relays serial data bit by bit in interrupts, which garbles a few percent of packets and makes a
reset block it for ~16 s ([project-notes.md](project-notes.md#15-port-router-on-real-hardware-2026-12-12)).
Ideas: run the router at 8 MHz (fuses), relay through hardware instead of pin-change interrupts,
a non-blocking reset, faster status replies. The app must keep working with both old and new
firmware (detect the firmware version and adapt).
Plan: [plans/2026-12-12-router-and-dispenser-firmware.md](plans/2026-12-12-router-and-dispenser-firmware.md).
