"""The pages guests use: the menu, a menu section, a drink, shots. Also what phones and tablets
fetch on their own: the "is this the internet?" checks, the home-screen icon, robots.txt."""

from __future__ import annotations

import random

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from ..bot import MAX_SIZE_FACTOR, CantPourError
from ..db.menu import by_category, sort_key
from ..db.models import Dispenser, Kind
from .site import SiteDep, drink_plan, slugify

SIZE_STEP_ML = 30  # drink size +/- buttons (old size_increment)

router = APIRouter()


# ------------------------------------------------------------------ the menu

@router.get("/")
def menu(request: Request, site: SiteDep):
    kept = site.kept()
    with site.sessions() as s:
        drinks, essentials = site.guest_drinks(kept, s, request)
        sections = [(name, slugify(name), len(ds))
                    for name, ds in by_category(drinks, sections=kept.sections).items()]
        # "All drinks" counts each drink once even if it's in several sections
        return site.page(request, "menu.html", essentials=essentials, sections=sections, total=len(drinks))


@router.get("/menu/{slug}")
def menu_section(request: Request, slug: str, site: SiteDep):
    kept = site.kept()
    with site.sessions() as s:
        drinks, _ = site.guest_drinks(kept, s, request)
        if slug == "all":
            title, chosen = "All drinks", sorted(drinks, key=sort_key)
        else:
            sections = by_category(drinks, sections=kept.sections)
            title = next((n for n in sections if slugify(n) == slug), None)
            if title is None:
                return RedirectResponse("/", status_code=303)
            chosen = sections[title]
        return site.page(request, "category.html", title=title, drinks=chosen)


@router.get("/lucky")
def lucky(request: Request, site: SiteDep):
    """"I'm feeling lucky!": the page of a random drink from the menu. (The old app poured it at
    once; here the guest sees what it is first, and puts a cup under the spout.)"""
    kept = site.kept()
    if kept.opts["show_feeling_lucky"]:
        with site.sessions() as s:
            drinks, _ = site.guest_drinks(kept, s, request)
            if drinks:
                return RedirectResponse(f"/drink/{random.choice(drinks).id}", status_code=303)
    return RedirectResponse("/", status_code=303)


@router.get("/drink/{drink_id}")
def drink_page(request: Request, drink_id: int, site: SiteDep):
    kept = site.kept()
    drink = kept.drinks.get(drink_id)
    if drink is None:
        return RedirectResponse("/", status_code=303)
    size = drink.size_ml or int(kept.opts["drink_size"])
    # sweeter / tarter only does something with a sweet or tart ingredient in the mix
    tart_or_sweet = any(i.parts is not None and i.ingredient.kind in (Kind.TART, Kind.SWEET)
                        for i in drink.items)
    # The amounts the page opens with go in the page itself: what it would otherwise fetch from
    # /api/drink/<id>/plan as soon as it has loaded (a second request, 0.15 s on a Pi 3B+).
    try:
        first_plan = drink_plan(kept, drink_id, size)
    except CantPourError as e:
        first_plan = {"error": str(e)}
    return site.page(request, "drink.html", drink=drink, size=size, size_step=SIZE_STEP_ML,
                     tart_or_sweet=tart_or_sweet, first_plan=first_plan,
                     max_size=size * MAX_SIZE_FACTOR, taster=int(kept.opts["taster_size"]))


@router.get("/shots")
def shots(request: Request, site: SiteDep):
    if not site.kept().opts["use_shotbot_ui"]:  # switched off in Admin > Options
        return RedirectResponse("/", status_code=303)
    with site.sessions() as s:
        dispensers = s.scalars(select(Dispenser).options(joinedload(Dispenser.ingredient)).where(
            Dispenser.number.in_(site.bot.pumps), Dispenser.ingredient_id.is_not(None))
            .order_by(Dispenser.number)).all()
        return site.page(request, "shots.html", dispensers=dispensers,
                         shot_size=int(site.kept().opts["shot_size"]))


# ------------------------------------------------- "is this the internet?" checks
#
# Party hotspot (deploy/pi/setup-hotspot.sh): devices check for internet by fetching one of
# these over plain HTTP (the hotspot's DNS sends every name here). The bot gives the answer
# the real internet would, so the bot's own tablet treats the hotspot as a normal network: no
# "sign in to network" banner. (Redirecting to the menu instead would make guests' phones open
# it by themselves - not wanted: guests use the tablet the bot comes with.)

@router.get("/generate_204")  # Android (and Fire OS)
@router.get("/gen_204")
def internet_check_android():
    return Response(status_code=204)


@router.get("/hotspot-detect.html", response_class=HTMLResponse)  # Apple
@router.get("/library/test/success.html", response_class=HTMLResponse)
def internet_check_apple():
    return "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"


@router.get("/connecttest.txt", response_class=PlainTextResponse)  # Windows
def internet_check_windows():
    return "Microsoft Connect Test"


@router.get("/ncsi.txt", response_class=PlainTextResponse)
def internet_check_windows_old():
    return "Microsoft NCSI"


@router.get("/success.txt", response_class=PlainTextResponse)  # Firefox
def internet_check_firefox():
    return "success\n"


@router.get("/canonical.html", response_class=HTMLResponse)
def internet_check_firefox_page():
    return '<meta http-equiv="refresh" content="0;url=https://support.mozilla.org/kb/captive-portal"/>'


# ------------------------------------------------------- for browsers and crawlers

@router.get("/manifest.webmanifest")
def manifest(site: SiteDep):
    """For "Add to Home screen" on the bot's tablet: an app icon that opens the menu full
    screen (Apple tablets read the apple-* tags in base.html instead)."""
    icons = [{"src": f"/static/img/app-icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"}
             for n in (192, 512)]
    return JSONResponse({"name": site.bot_name, "short_name": site.bot_name[:12], "start_url": "/",
                         "scope": "/", "display": "fullscreen", "background_color": "#ffffff",
                         "theme_color": "#dadada", "icons": icons},
                        media_type="application/manifest+json")


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    """Keep search engines and AI crawlers out: the hosted demo is public (they crawled its
    admin pages), and a bot has no business being indexed anyway."""
    return "User-agent: *\nDisallow: /\n"
