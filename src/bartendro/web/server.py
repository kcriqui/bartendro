"""bartendro-web: run the bot's web app.

Examples:
    bartendro-web                    # hardware and database from the config file, port 8080
    bartendro-web --sim 15           # no hardware: 15 simulated dispensers (try it on a PC)
    bartendro-web --sim 3 --db test.db --port 8000
"""

from __future__ import annotations

import argparse
import logging
import shutil
import signal
import sqlite3
import sys
import threading
from pathlib import Path

from .. import config as config_mod
from .. import eventlog, journal
from ..bot import Bot
from ..db import copy_database, open_db
from ..hw.connect import ConnectError, open_driver
from ..hw.driver import DriverError
from ..hw.power import Watcher as PowerWatcher
from ..hw.router import RouterError
from ..hw.turn_off import on_a_pi, turn_off

log = logging.getLogger("bartendro")


def pumps_to_use(sim: int | None, hw) -> tuple[int, int, int | None]:
    """(pumps to simulate or 0 for the hardware, router ports, pumps that must be found), from
    --sim and the [hardware] part of the config. `--sim N` is a bot of its own: the config
    found may be the real bot's (/etc/bartendro), and its pump count and router size would put
    a simulated copy on the same computer in ERROR ("found 15 of 2 pumps"). Simulated pumps
    are always all found, so their number isn't checked."""
    if sim:
        return sim, max(hw.ports, sim), None
    return (hw.simulate if sim is None else 0), hw.ports, hw.dispensers


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bartendro-web", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="bot config file (default: $BARTENDRO_CONFIG, ./bartendro.toml, "
                                     "/etc/bartendro/bartendro.toml)")
    ap.add_argument("--db", help="database file (default: [database] path from the config)")
    ap.add_argument("--sim", type=int, metavar="N", help="simulate N dispensers instead of the hardware")
    ap.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all)")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--showcase", action="store_true",
                    help="start from a fresh showcase database (bundled drinks, 15 bottles, a demo party) "
                         "at --db, replacing what's there - for demo copies")
    ap.add_argument("--start-from", metavar="FILE",
                    help="start from a fresh copy of FILE (a bot database, plus the uploads folder next "
                         "to it: party logos) at --db, replacing what's there - for demo copies of a real bot")
    ap.add_argument("--banner", default="", help="a line shown on every page, e.g. 'Demo: simulated pumps'")
    ap.add_argument("--no-uploads", action="store_true", help="switch off party logo uploads")
    ap.add_argument("--dev", action="store_true", help="development: pick up template edits without a restart")
    ap.add_argument("--sim-view-only", action="store_true",
                    help="the /sim page can watch the simulated pumps but not jam them (for a public copy)")
    ap.add_argument("--access-log", metavar="FILE", help="write one JSON line per request to FILE (hosted demo)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    hw = cfg.hardware
    simulate, ports, expected = pumps_to_use(args.sim, hw)
    db_path = args.db or cfg.database_path()
    if args.showcase and args.start_from:
        print("error: use --showcase or --start-from, not both", file=sys.stderr)
        return 2
    if args.showcase:
        from .. import showcase
        sessions = showcase.build(db_path)
    elif args.start_from:
        if not Path(args.start_from).is_file():
            print(f"error: {args.start_from} does not exist", file=sys.stderr)
            return 2
        try:
            copy_database(args.start_from, db_path)  # it may be a bot's database in use
        except (OSError, sqlite3.Error) as e:
            print(f"error: cannot copy {args.start_from}: {e}", file=sys.stderr)
            return 2
        uploads = Path(args.start_from).resolve().parent / "uploads"
        if uploads.is_dir():
            shutil.copytree(uploads, Path(db_path).resolve().parent / "uploads", dirs_exist_ok=True)
        sessions = open_db(db_path)  # brings the copy's schema up to date
    else:
        sessions = open_db(db_path)
    log.info("%s: database %s", cfg.name, db_path)
    event_log = eventlog.setup(Path(db_path).resolve().parent / eventlog.FILE_NAME)

    import uvicorn

    from . import create_app
    try:
        with open_driver(device=hw.serial_device or None, i2c_bus=hw.i2c_bus, simulate=simulate,
                         status_led=hw.status_led, ports=ports) as driver:
            log.info("found %d dispenser(s)%s", driver.count(), " (simulated)" if simulate else "")
            # fewer than the config's: bot.start() looks once more, then leaves the missing ones out
            # (a pump on every router port) or refuses to pour (see Bot._check_pumps)
            bot = Bot(driver, sessions, expected_dispensers=expected, note_replaced=not simulate)
            bot.start()
            power = None
            if not simulate:
                power = PowerWatcher(busy=lambda: bot.status()["busy"], event_log=event_log)
                if power.start():
                    log.info("watching the Pi's power (under-voltage) flags")
                else:
                    power = None
            app = create_app(bot, cfg.name, banner=args.banner, allow_uploads=not args.no_uploads,
                             reload_templates=args.dev,
                             access_log=Path(args.access_log) if args.access_log else None,
                             sim_controls=not args.sim_view_only, event_log=event_log, power=power,
                             system_log=not simulate and journal.available(),
                             turn_off=turn_off if not simulate and on_a_pi() else None)
            # When a signal stops uvicorn it shuts down, then sends itself the same signal again.
            # Left at its default, SIGTERM would end us right there, before the pumps are looked
            # after and the hardware is closed.
            if threading.current_thread() is threading.main_thread():
                signal.signal(signal.SIGTERM, lambda *_: None)
            try:
                uvicorn.run(app, host=args.host, port=args.port, proxy_headers=True, forwarded_allow_ips="*",
                            log_level="debug" if args.verbose else "info", timeout_graceful_shutdown=5)
            except KeyboardInterrupt:
                pass  # Ctrl-C
            finally:
                bot.shutdown()  # waits for a pour in progress; systemd gives the service 30 s
    except (ConnectError, RouterError, DriverError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
