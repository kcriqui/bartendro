"""Admin > Parties: a party's look (title, colours, logo, robot, LED sign) and its drink list."""

from __future__ import annotations

import secrets
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload
from starlette.datastructures import UploadFile

from ..db.menu import by_category, makeable_drinks
from ..db.models import Drink, Party, PartyDrink
from .site import ESSENTIALS, SiteDep, field, one_line
from .theme import DEFAULTS as THEME_DEFAULTS
from .theme import valid as valid_color

LOGO_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}
MAX_LOGO_BYTES = 2_000_000
ROBOTS = {"": "Bartendro party robot", "bar2d2": "Bar2D2 (astromech dome on a Dalek)"}  # Party.robot
MARQUEE_MAX = 200

router = APIRouter()


@router.get("/admin/parties")
def admin_parties(request: Request, site: SiteDep):
    with site.sessions() as s:
        parties = s.scalars(select(Party).order_by(func.lower(Party.name))).all()
        return site.page(request, "admin/parties.html", parties=parties)


@router.get("/admin/party/{party_id}")
def admin_party(request: Request, party_id: str, site: SiteDep):
    with site.sessions() as s:
        if party_id == "new":
            party = Party(name="", title="", welcome="", drinks=[])
        else:
            party = s.get(Party, int(party_id))
        if party is None:
            return RedirectResponse("/admin/parties", status_code=303)
        listed = {pd.drink_id: pd for pd in party.drinks}
        all_drinks = s.scalars(select(Drink).options(selectinload(Drink.items))
                               .where(Drink.enabled)).all()
        can = {d.id for d in makeable_drinks(s, dispenser_count=site.bot.dispenser_count)}
        colors = {key: getattr(party, f"color_{key}") or default for key, default in THEME_DEFAULTS.items()}
        return site.page(request, "admin/party.html", p=party, listed=listed, can=can, colors=colors,
                         robots=ROBOTS, max_favorites=ESSENTIALS,
                         sections=by_category(list(all_drinks), every_section=False))


@router.post("/admin/party/{party_id}")
async def save_party(request: Request, party_id: str, site: SiteDep):
    form = await request.form()
    with site.sessions() as s:
        party = Party(drinks=[]) if party_id == "new" else s.get(Party, int(party_id))
        if party is None:
            return RedirectResponse("/admin/parties", status_code=303)
        party.name = field(form, "name") or "Party"
        party.title = field(form, "title")
        party.welcome = field(form, "welcome")
        robot = str(form.get("robot", ""))
        party.robot = robot if robot in ROBOTS else ""
        party.marquee = one_line(form.get("marquee", ""))[:MARQUEE_MAX]
        for key, default in THEME_DEFAULTS.items():  # "" = the original Bartendro colour
            color = valid_color(str(form.get(f"color_{key}", "")))
            setattr(party, f"color_{key}", "" if color in ("", default) else color)

        logo = form.get("logo")
        new_logo = isinstance(logo, UploadFile) and bool(logo.filename)
        if form.get("remove_logo"):
            party.logo = ""
        elif new_logo and not site.allow_uploads:
            return JSONResponse({"error": "logo uploads are switched off on this bot"}, status_code=400)
        elif new_logo:
            suffix = Path(logo.filename).suffix.lower()
            data = await logo.read()
            if suffix not in LOGO_TYPES or len(data) > MAX_LOGO_BYTES:
                return JSONResponse({"error": f"logo must be {', '.join(sorted(LOGO_TYPES))} "
                                              f"and under {MAX_LOGO_BYTES // 1_000_000} MB"}, status_code=400)
            name = f"logo-{secrets.token_hex(6)}{suffix}"  # a name of our own: nothing from the upload
            (site.uploads / name).write_bytes(data)
            party.logo = name

        chosen = [int(i) for i in form.getlist("drink")]
        featured = {int(i) for i in form.getlist("featured")}

        def position(drink_id: int) -> int:
            try:
                return int(form.get(f"pos{drink_id}") or 0)
            except ValueError:
                return 0
        s.add(party)
        party.drinks.clear()
        s.flush()  # delete the old rows first: (party, drink) is unique
        party.drinks = [PartyDrink(drink_id=i, featured=i in featured, position=position(i))
                        for i in chosen]
        s.commit()
        return RedirectResponse(f"/admin/party/{party.id}?saved=1", status_code=303)


@router.post("/admin/party/{party_id}/{action}")
def party_action(party_id: int, action: str, site: SiteDep):
    """The buttons on the parties list: activate, deactivate, duplicate, delete."""
    with site.sessions() as s:
        party = s.get(Party, party_id)
        if party is None:
            return RedirectResponse("/admin/parties", status_code=303)
        if action == "activate":  # at most one party is active
            for other in s.scalars(select(Party).where(Party.active)):
                other.active = False
            party.active = True
        elif action == "deactivate":
            party.active = False
        elif action == "duplicate":
            colors = {f"color_{key}": getattr(party, f"color_{key}") for key in THEME_DEFAULTS}
            copy = Party(name=f"{party.name} (copy)", title=party.title, welcome=party.welcome,
                         logo=party.logo, robot=party.robot, marquee=party.marquee, **colors,
                         drinks=[PartyDrink(drink_id=pd.drink_id, featured=pd.featured, position=pd.position)
                                 for pd in party.drinks])
            s.add(copy)
        elif action == "delete":
            s.delete(party)
        else:
            return JSONResponse({"error": f"unknown action {action}"}, status_code=400)
        s.commit()
    return RedirectResponse("/admin/parties", status_code=303)
