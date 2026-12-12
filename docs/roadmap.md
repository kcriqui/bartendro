# Roadmap

## Goal

Replace the Python 2 Pi software (`ui/`) with a maintainable Python 3 app, keeping the original
router board, peristaltic dispensers and AVR firmware (`firmware/`, unchanged). Target bots:
2 full Bartendros (15 dispensers each), plus 2-3 small 3-pump bots ("margaritabot",
"manhattanbot") on the 3-port mini-router. **Pi 3B+ or Pi 4 only.** Raspberry Pi OS Bookworm,
Python 3.11: keep the code 3.11-compatible. One codebase, per-bot config.

## Milestones

1. **Hardware layer + `bartendro-hw` CLI** - code done 2026-10-01, tested only in the simulator
   and against the firmware's pack7.c (500 packets identical). Next: run it on a real bot
   ([pi-setup.md](pi-setup.md), "What to check on real hardware") and fix what turns up.
2. **Database** - done 2026-10-01: SQLAlchemy 2 + Alembic on SQLite, importer for old
   `bartendro.db` files (`--no-logs --no-settings` = recipes + bottles only), per-bot TOML config,
   `bartendro-db` CLI ([project-notes.md](project-notes.md#bot-database-2026-10-02)).
3. **Web app** - done 2026-10-01/02, simulator only: FastAPI + Jinja + plain JS, WebSocket status,
   original Bartendro look, menus by category, parties, admin editor, simulator page, pulsed pours
   ([architecture.md](architecture.md#web-app)). Not done yet: old-db upload in the UI,
   liquid-level calibration page, "feeling lucky" / shotbot UI / turbo options.
4. **Recipe database** - done 2026-10-01: `src/bartendro/data/classics.toml`, 62 drinks
   ([recipes.md](recipes.md)).
5. **Install script / systemd service, NetworkManager hotspot, Chromium kiosk** - not started.
   Includes SD-card protection and the kiosk for the Waveshare 10.1" screen
   ([project-notes.md](project-notes.md#pi-model-and-performance-2026-10-02)).

Then: small-pour tuning with real pumps and a scale ([recipes.md](recipes.md#small-pours)), per-pump
dispenser LEDs ([project-notes.md](project-notes.md#dispenser-leds-2026-10-31)), and the UI ideas in
[../Davids-ideas.md](../Davids-ideas.md).
