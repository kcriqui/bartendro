"""FastAPI web app: drink menu, shots and admin pages, a JSON API the pages call, and a
WebSocket that pushes the bot's status and pour events to every open screen (the bot's own
touchscreen and phones alike). No login, unless an admin password is set (auth.py): then Admin needs one.

create_app() takes a ready Bot, so tests and the server share the same code; server.py opens
the hardware (or the simulator) and runs it.

Where things are:
    site.py           what every handler shares: the bot, the database, the templates, the drinks kept in memory
    guest.py          the pages guests use: menu, drink, shots
    admin.py          Admin: dispensers, ingredients, options, logs
    admin_drinks.py   Admin > Drinks and the drink editor
    admin_parties.py  Admin > Parties
    auth.py           the optional admin password: AdminOnly, the login page
    api.py            the JSON API the pages' buttons call, and the /ws status socket
    simpage.py        the /sim page (simulated pumps only)
    theme.py          a party's colours as CSS
    server.py         the bartendro-web command
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__, eventlog
from ..bot import Bot, BusyError, CantPourError
from ..hw.power import Watcher as PowerWatcher
from . import admin, admin_drinks, admin_parties, api, auth, guest, simpage
from .site import HERE, Site, access_logger, guest_event

__all__ = ["create_app", "guest_event"]


def create_app(bot: Bot, bot_name: str = "Bartendro", uploads: Path | None = None,
               banner: str = "", allow_uploads: bool = True, reload_templates: bool = False,
               access_log: Path | None = None, sim_controls: bool = True,
               event_log: Path | None = None, power: PowerWatcher | None = None,
               system_log: bool = False, turn_off: Callable[[bool], None] | None = None) -> FastAPI:
    """`uploads`: folder for party logos (default: "uploads" next to the database).
    `banner`: a line shown on every page (the hosted demo bot: "simulated pumps").
    `allow_uploads=False`: no logo uploads, and no setting an admin password from the web page (a
    copy that's open to the internet).
    `reload_templates`: pick up template edits without a restart (development; otherwise every
    request checks every template file for changes - slow, especially on a network share).
    `access_log`: write one JSON line per request / WebSocket to this file (the hosted demo:
    scripts/check_demo_log.py reads it to spot trouble). Rotated at 5 MB, 5 old files kept.
    `event_log`: the bot's event log (shown on the admin Log page; default: next to the database).
    `sim_controls=False`: the /sim page (simulated pumps only) can watch but not jam pumps or
    change levels (the public demo, where visitors share one bot).
    `turn_off(restart)`: shuts the Pi down or restarts it (hw/turn_off.py). Left out, Admin has no
    buttons for it and the API refuses: every simulated copy, the public demo above all."""
    def beside_database(name: str) -> Path:
        return Path(bot.sessions.kw["bind"].url.database).resolve().parent / name

    if uploads is None:
        uploads = beside_database("uploads")
    uploads.mkdir(parents=True, exist_ok=True)
    if event_log is None:
        event_log = beside_database(eventlog.FILE_NAME)
    site = Site(bot, bot_name, uploads, event_log, banner=banner, allow_uploads=allow_uploads,
                reload_templates=reload_templates, sim_controls=sim_controls, power=power,
                system_log=system_log, record=access_logger(access_log), turn_off=turn_off)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """While the app runs, every event from the bot and the power watch goes to every open /ws socket."""
        loop = asyncio.get_running_loop()

        def broadcast(event: dict) -> None:
            event = guest_event(event)
            for events in list(site.clients):
                events.put_nowait(event)

        def from_bot(event: dict) -> None:  # called from the bot's worker threads
            loop.call_soon_threadsafe(broadcast, event)

        bot.subscribe(from_bot)
        if power is not None:
            power.on_change = lambda status: from_bot({"type": "power", **status})
        yield
        bot.unsubscribe(from_bot)
        if power is not None:
            power.on_change = None

    app = FastAPI(title="Bartendro", version=__version__, lifespan=lifespan)
    app.state.site = site
    # Pages to phones over the bot's WiFi. Level 4, not the default 9: on a Pi 3B+ that takes 3 ms
    # of a menu page instead of 12, for a page 2% bigger.
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=4)

    if site.record is not None:
        @app.middleware("http")
        async def log_requests(request: Request, call_next):
            start = time.monotonic()
            response = await call_next(request)
            ip = request.client.host if request.client else ""
            if not (ip == "127.0.0.1" and request.url.path == "/api/status"):  # the health check
                site.record(ip, request.method, request, response.status_code, start)
            return response

    @app.exception_handler(BusyError)
    async def busy(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=409)

    @app.exception_handler(CantPourError)
    async def cant_pour(_request, exc):
        return JSONResponse({"error": str(exc)}, status_code=400)

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.mount("/uploads", StaticFiles(directory=uploads), name="uploads")
    for pages in (guest, auth, admin, admin_drinks, admin_parties, api, simpage):
        app.include_router(pages.router)
    app.include_router(api.admin_router)

    if site.sim is not None:
        site.sim_view = simpage.SimView(site)
        bot.subscribe(site.sim_view.pour_started)
    return app
