"""What the pages and API handlers share: the bot, the database, the templates, the menu cache
and the settings create_app() was given, in one `Site`.

A handler gets it by asking for a `site: SiteDep` parameter (FastAPI fills it in):

    @router.get("/shots")
    def shots(request: Request, site: SiteDep):
        with site.sessions() as s:
            ...
            return site.page(request, "shots.html", dispensers=dispensers)

Also here: small helpers more than one group of handlers uses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import logging.handlers
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Request, WebSocket, WebSocketDisconnect
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection

from .. import __version__
from ..bot import Bot, BusyError, CantPourError, valid_ticks_per_ml
from ..build import build_label
from ..db import generation, options
from ..db.menu import categories_of, display_name, makeable_drinks, uses
from ..db.models import Drink, Ingredient, Party
from ..hw.driver import MAX_TICKS_PER_ML, MIN_TICKS_PER_ML, TICKS_PER_ML
from ..hw.power import Watcher as PowerWatcher
from .theme import theme_css

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
ML_PER_OZ = 29.57  # the old UI used 30
PREVIEW_COOKIE = "preview_party"
ESSENTIALS = 6     # drinks in "Our Favorites": 3 rows of 2 in portrait, 2 rows of 3 in landscape
MENU_CACHE_SECONDS = 60  # also catch changes made by another process (bartendro-db)
PAGE_FILES = ("style.css", "app.js", "led-font.js")  # what every page loads from static/


# ---------------------------------------------------------------------- small helpers

def guest_event(event: dict) -> dict:
    """A status or pour event with names as guests see them (display_name): what's being poured
    and the by-hand checklist ([ingredient, ml, text] lists)."""
    event = dict(event)
    for key in ("name", "pouring"):
        if isinstance(event.get(key), str):
            event[key] = display_name(event[key])
    for key in ("before", "after"):
        if isinstance(event.get(key), list):
            event[key] = [[display_name(h[0]), *h[1:]] if isinstance(h, list) and h else h for h in event[key]]
    return event


def slugify(name: str) -> str:
    """"Liqueurs & Wine" -> "liqueurs-wine", for a menu section's address."""
    return "-".join("".join(c if c.isalnum() else " " for c in name.lower()).split())


def field(form, key: str) -> str:
    """A form field's text, without the spaces around it ("" if the form has no such field)."""
    return str(form.get(key, "")).strip()


def one_line(text) -> str:
    """Text with every run of spaces, tabs and line breaks squeezed to one space."""
    return " ".join(str(text).split())


def party_number(text: str | None) -> int | None:
    """A ?party= value (or the cookie that remembers it) as a party id, 0 for "no party"; None
    if it isn't one. Plain digits only, and no longer than an id can be: str.isdigit() is also
    true for "²", which int() refuses, and SQLite can't take a number past 64 bits."""
    if text and text.isascii() and text.isdigit() and len(text) <= 9:
        return int(text)
    return None


def static_version(*files: str) -> int:
    """A number that changes when any of these files in static/ does. Pages put it after the
    file names (?v=...), so a tablet that cached the old files loads the new ones after an update."""
    return max(int((HERE / "static" / f).stat().st_mtime) for f in files)


def ticks_per_ml_from_page(value) -> float | None:
    """A pump's calibration from a page: None for none, or a number a pump can really have."""
    try:
        per_ml = float(value) if value not in (None, "") else 0.0
    except ValueError:
        raise CantPourError(f"ticks/ml must be a number, not {value!r}") from None
    if not per_ml:
        return None
    if not valid_ticks_per_ml(per_ml):
        raise CantPourError(f"ticks/ml must be {MIN_TICKS_PER_ML:g}-{MAX_TICKS_PER_ML:g} "
                            f"(the pumps do about {TICKS_PER_ML}), not {per_ml:g}")
    return per_ml


def drinks_using(makeable: list[Drink], ingredient: Ingredient) -> list[tuple[int, str]]:
    """(id, name) of the drinks on the menu that use this bottle, by name."""
    return sorted(((d.id, d.name) for d in makeable if uses(d, ingredient)), key=lambda t: t[1].lower())


async def until_closed(websocket: WebSocket) -> None:
    """Returns when the socket is closed, by the browser or by the server shutting down. The
    handlers only send; without this they noticed a closed socket at their next send, and with
    nothing to send they kept the server from stopping at all."""
    with suppress(WebSocketDisconnect, RuntimeError):
        while (await websocket.receive())["type"] != "websocket.disconnect":
            pass


def access_logger(path: Path | None):
    """record(ip, method, request, status, start) writing JSON lines to `path`, or None."""
    if path is None:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=5,
                                                       encoding="utf-8")
    except OSError as e:
        log.warning("access log %s: %s - not logging requests", path, e)
        return None
    logger = logging.getLogger("bartendro.access")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    def record(ip: str, method: str, conn, status: int, start: float) -> None:
        url = conn.url
        logger.info(json.dumps({
            "t": datetime.now(UTC).isoformat(timespec="seconds"), "ip": ip, "m": method,
            "path": (url.path + ("?" + url.query if url.query else ""))[:300], "status": status,
            "ms": round((time.monotonic() - start) * 1000), "ua": conn.headers.get("user-agent", "")[:200]}))
    return record


# ------------------------------------------------------------------------------ Site

class Site:
    """One per app. The arguments are create_app()'s (see there); `record` is the access log's
    writer, or None."""

    def __init__(self, bot: Bot, bot_name: str, uploads: Path, event_log: Path, banner: str = "",
                 allow_uploads: bool = True, reload_templates: bool = False, sim_controls: bool = True,
                 power: PowerWatcher | None = None, system_log: bool = False, record=None):
        self.bot = bot
        self.sessions = bot.sessions
        self.sim = getattr(bot.driver, "sim", None)  # the SimBus when the pumps are simulated
        self.sim_view = None                         # simpage.SimView, when they are
        self.bot_name = bot_name
        self.uploads = uploads
        self.event_log = event_log
        self.banner = banner
        self.build = build_label()  # asked once: the running code is what was there at the start
        self.allow_uploads = allow_uploads
        self.sim_controls = sim_controls
        self.power = power
        self.system_log = system_log
        self.record = record
        self.clients: set[asyncio.Queue] = set()  # one queue of events per open /ws socket
        self.templates = Jinja2Templates(directory=HERE / "templates")
        self.templates.env.auto_reload = reload_templates
        self.templates.env.filters["guest"] = display_name  # "Margarita, Pineapple" -> "Pineapple Margarita"
        self._menu_cache: dict = {"key": None}

    # ---------------------------------------------------------------------- pages

    def page(self, request: Request, name: str, **ctx):
        """The template `name` as a response, with what base.html needs on every page added to
        `ctx`. Also remembers a party preview (?party=<id>) in a cookie, or forgets it (?party=0)."""
        with self.sessions() as s:
            opts = options.get_all(s)
            party = self.current_party(request, s)
            metric = opts["metric"]

            def amount(ml: float) -> str:
                return f"{ml:.0f} ml" if metric else f"{ml / ML_PER_OZ:.1f} oz"
            path = request.url.path
            nav = "admin" if path.startswith("/admin") else "shots" if path.startswith("/shots") else "drinks"
            response = self.templates.TemplateResponse(request, name, {
                "v": static_version(*PAGE_FILES), "bot_name": self.bot_name,
                "status": guest_event(self.bot.status()), "opts": opts, "amount": amount,
                "version": __version__, "build": self.build, "nav": nav, "party": party, "theme_css": theme_css(party),
                "banner": self.banner, "allow_uploads": self.allow_uploads, "sim": self.sim is not None,
                "power": self.power.status() if self.power else None, **ctx})
        preview = party_number(request.query_params.get("party"))
        if preview:
            response.set_cookie(PREVIEW_COOKIE, str(preview), max_age=3600)
        elif preview == 0:
            response.delete_cookie(PREVIEW_COOKIE)
        return response

    def current_party(self, request: Request, s: Session) -> Party | None:
        """The party being previewed (?party=<id>, remembered in a cookie; 0 = none), else the
        active one."""
        preview = party_number(request.query_params.get("party", request.cookies.get(PREVIEW_COOKIE)))
        if preview is not None:
            return s.get(Party, preview) if preview else None
        return s.scalar(select(Party).where(Party.active))

    # ----------------------------------------------------------------------- menu

    def makeable_now(self, s: Session) -> list[Drink]:
        """makeable_drinks, worked out again only after a database change (db.generation) or
        MENU_CACHE_SECONDS: it reads every drink and is most of a menu page's time. Everything
        the guest pages read is loaded here, so the drinks still work once `s` is closed."""
        cache = self._menu_cache
        key = (generation(), self.bot.dispenser_count)
        if cache["key"] != key or time.monotonic() - cache["at"] > MENU_CACHE_SECONDS:
            drinks = makeable_drinks(s, dispenser_count=self.bot.dispenser_count)
            for d in drinks:
                categories_of(d)
                for item in d.items:
                    item.ingredient.name  # noqa: B018 - loads it now, while the session is open
            cache.update(key=key, at=time.monotonic(), drinks=drinks)
        return list(cache["drinks"])

    def guest_drinks(self, s: Session, request: Request) -> tuple[list[Drink], list[Drink]]:
        """(drinks guests can order now, the featured ones for "Our Favorites"). With a party
        drink list: only those, featured = the party's picks in its order."""
        drinks = self.makeable_now(s)
        party = self.current_party(request, s)
        if party is not None and party.drinks:
            listed = {pd.drink_id: pd for pd in party.drinks}
            drinks = [d for d in drinks if d.id in listed]
            featured = sorted((d for d in drinks if listed[d.id].featured), key=lambda d: listed[d.id].position)
            return drinks, featured[:ESSENTIALS]
        return drinks, [d for d in drinks if d.popular][:ESSENTIALS]

    # ------------------------------------------------------------------------ bot

    def recheck_soon(self) -> None:
        """After the bottles changed: have the bot pick its resting state again (READY, or
        "nothing can be made") for the new menu. Skipped while it is busy."""
        if not self.bot.status()["busy"]:
            with suppress(BusyError):
                self.bot.check_levels(background=True)

    def log_socket(self, websocket: WebSocket) -> None:
        """A WebSocket that was just accepted, in the access log."""
        if self.record is not None:
            ip = websocket.client.host if websocket.client else ""
            self.record(ip, "WS", websocket, 101, time.monotonic())


async def _site(conn: HTTPConnection) -> Site:
    return conn.app.state.site


SiteDep = Annotated[Site, Depends(_site)]
