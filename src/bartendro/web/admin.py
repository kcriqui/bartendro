"""Admin: the dispensers page (what's on each pump, what's on hand), ingredients, options and
the logs. The drinks and the drink editor are in admin_drinks.py, parties in admin_parties.py."""

from __future__ import annotations

import json
from contextlib import suppress
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from sqlalchemy import func, select, update

from .. import eventlog, journal
from ..db import options
from ..db.menu import one_bottle_away
from ..db.models import Dispenser, Drink, Ingredient, Kind, PourLog, RecipeItem, utcnow
from .auth import AdminOnly
from .site import SiteDep, drinks_using, field, one_line, ticks_per_ml_from_page

# not on the Options page: the password has its own form, and the old app's other two do nothing here
HIDDEN_OPTIONS = {"login_password_hash", "login_name", "must_login_to_dispense"}

LABELS = {"use_shotbot_ui": "show the Shots page",
          "show_feeling_lucky": "show \"I'm feeling lucky!\" on the menu (opens a random drink)"}  # where the name alone doesn't say it

router = APIRouter(dependencies=[AdminOnly])


# ---------------------------------------------------------------- dispensers

@router.get("/admin")
def admin_dispensers(request: Request, site: SiteDep):
    bot = site.bot
    kept = site.kept()
    with site.sessions() as s:
        have = {d.number: d for d in s.scalars(select(Dispenser))}
        rows = [have.get(n) or Dispenser(number=n) for n in range(1, bot.dispenser_count + 1)]
        ingredients = s.scalars(select(Ingredient).where(~Ingredient.manual)
                                .order_by(Ingredient.name)).all()
        makeable = kept.menu
        makes = {d.number: drinks_using(makeable, d.ingredient) for d in rows if d.ingredient is not None}
        away = one_bottle_away(s, bot.pumps, drinks=kept.enabled)
        # the "on hand" list: never-pumped things, whatever is ticked, and what recipes count out
        hand_ids = set(s.scalars(select(RecipeItem.ingredient_id).where(RecipeItem.parts.is_(None))))
        by_hand = s.scalars(select(Ingredient).where(
            Ingredient.manual | Ingredient.on_hand | Ingredient.id.in_(hand_ids))
            .order_by(func.lower(Ingredient.name))).all()
        all_ingredients = s.scalars(select(Ingredient).order_by(func.lower(Ingredient.name))).all()
        # each pump's measured speeds as [(duty, ticks/s)], fastest first
        speeds = {d.number: sorted(((int(duty), rate) for duty, rate in json.loads(d.speeds).items()),
                                   reverse=True)
                  for d in rows if d.speeds}
        return site.page(request, "admin/dispensers.html", rows=rows, ingredients=ingredients,
                         n_makeable=len(makeable), away=away, by_hand=by_hand, makes=makes,
                         all_ingredients=all_ingredients, speeds=speeds, versions=bot.versions())


@router.get("/admin/levels")
def admin_levels(request: Request, site: SiteDep):
    """The level test: what every liquid level sensor reads, live, to see which ones work."""
    with site.sessions() as s:
        bottles = {d.number: d.ingredient.name for d in s.scalars(select(Dispenser)) if d.ingredient}
        return site.page(request, "admin/levels.html", bottles=bottles,
                         numbers=range(1, site.bot.dispenser_count + 1))


@router.post("/admin/on-hand")
async def save_on_hand(request: Request, site: SiteDep):
    form = await request.form()
    ticked = {int(i) for i in form.getlist("on_hand")}
    with site.sessions() as s:
        for ing_id in (int(i) for i in form.getlist("listed")):
            if ing := s.get(Ingredient, ing_id):
                ing.on_hand = ing_id in ticked
        add = one_line(form.get("add", ""))
        if add:
            ing = s.scalar(select(Ingredient).where(func.lower(Ingredient.name) == add.lower()))
            if ing is None:
                return JSONResponse({"error": f"no ingredient called {add!r}"}, status_code=400)
            ing.on_hand = True
        s.commit()
    return RedirectResponse("/admin#on-hand", status_code=303)


@router.post("/admin/dispensers")
async def save_dispensers(request: Request, site: SiteDep):
    form = await request.form()
    with site.sessions() as s:
        for n in range(1, site.bot.dispenser_count + 1):
            d = s.get(Dispenser, n) or Dispenser(number=n)
            s.add(d)
            ing = form.get(f"ingredient{n}", "")
            d.ingredient_id = int(ing) if ing else None
            per_ml = ticks_per_ml_from_page(field(form, f"cal{n}"))
            if per_ml != d.ticks_per_ml:
                d.ticks_per_ml, d.replaced = per_ml, False
        s.commit()
    site.recheck_soon()
    return RedirectResponse("/admin", status_code=303)


# --------------------------------------------------------------- ingredients

@router.get("/admin/ingredients")
def admin_ingredients(request: Request, site: SiteDep):
    with site.sessions() as s:
        ingredients = s.scalars(select(Ingredient).order_by(func.lower(Ingredient.name))).all()
        used = set(s.scalars(select(RecipeItem.ingredient_id))) | \
            set(s.scalars(select(Dispenser.ingredient_id)))
        return site.page(request, "admin/ingredients.html", ingredients=ingredients, used=used)


@router.get("/admin/ingredient/{ing_id}")
def admin_ingredient(request: Request, ing_id: str, site: SiteDep):
    with site.sessions() as s:
        if ing_id == "new":
            ing = Ingredient(name="", brand="", description="", abv=0, kind=Kind.OTHER, manual=False,
                             on_hand=False, alcoholic=False)
        else:
            ing = s.get(Ingredient, int(ing_id))
        if ing is None:
            return RedirectResponse("/admin/ingredients", status_code=303)
        generics = s.scalars(select(Ingredient).where(Ingredient.generic_id.is_(None))
                             .order_by(Ingredient.name)).all()
        return site.page(request, "admin/ingredient.html", ing=ing, kinds=list(Kind),
                         generics=[g for g in generics if g.id != ing.id])


@router.post("/admin/ingredient/{ing_id}")
async def save_ingredient(request: Request, ing_id: str, site: SiteDep):
    form = await request.form()
    with site.sessions() as s:
        if form.get("delete"):
            ing = s.get(Ingredient, int(ing_id)) if ing_id != "new" else None
            if ing is not None:
                if _in_use(s, ing):
                    return JSONResponse({"error": "still used by a drink or dispenser"}, status_code=400)
                for specific in ing.specifics:
                    specific.generic_id = None
                # shots of it stay in the stats, without the name
                s.execute(update(PourLog).where(PourLog.ingredient_id == ing.id).values(ingredient_id=None))
                s.delete(ing)
                s.commit()
            return RedirectResponse("/admin/ingredients", status_code=303)
        ing = Ingredient() if ing_id == "new" else s.get(Ingredient, int(ing_id))
        ing.name = field(form, "name") or "Unnamed"
        ing.brand = field(form, "brand")
        ing.description = field(form, "description")
        ing.abv = float(form.get("abv") or 0)
        ing.kind = Kind(form.get("kind", "other"))
        ing.manual = bool(form.get("manual"))
        ing.alcoholic = bool(form.get("alcoholic"))
        ing.on_hand = bool(form.get("on_hand"))
        generic = form.get("generic_id", "")
        ing.generic_id = int(generic) if generic and generic != str(ing.id) else None
        s.add(ing)
        s.commit()
    return RedirectResponse("/admin/ingredients", status_code=303)


def _in_use(s, ing: Ingredient) -> bool:
    """Is the ingredient in a recipe or on a dispenser?"""
    in_recipes = s.scalar(select(func.count()).select_from(RecipeItem)
                          .where(RecipeItem.ingredient_id == ing.id))
    on_pumps = s.scalar(select(func.count()).select_from(Dispenser)
                        .where(Dispenser.ingredient_id == ing.id))
    return bool(in_recipes or on_pumps)


# ------------------------------------------------------------------- options

@router.get("/admin/options")
def admin_options(request: Request, site: SiteDep, saved: str = ""):
    """`saved`: how changing the password went (auth.set_password)."""
    return site.page(request, "admin/options.html",
                     fields=[(k, v) for k, v in options.DEFAULTS.items() if k not in HIDDEN_OPTIONS],
                     choices=options.CHOICES, labels=LABELS, saved=saved)


@router.post("/admin/options")
async def save_options(request: Request, site: SiteDep):
    form = await request.form()
    with site.sessions() as s:
        for key, default in options.DEFAULTS.items():
            if key in HIDDEN_OPTIONS:
                continue
            if isinstance(default, bool):  # a tick box: missing from the form when not ticked
                options.set(s, key, bool(form.get(key)))
            elif key in form:
                with suppress(ValueError):  # a bad value keeps the old one
                    options.set(s, key, str(form[key]))
        s.commit()
    return RedirectResponse("/admin/options", status_code=303)


# ---------------------------------------------------------------------- logs

@router.get("/admin/log")
def admin_log(request: Request, site: SiteDep, days: int = 7, errors: int = 0):
    since = utcnow() - timedelta(days=days)
    with site.sessions() as s:
        rows = s.execute(
            select(Drink.name, func.count(), func.sum(PourLog.size_ml))
            .join(Drink, Drink.id == PourLog.drink_id).where(PourLog.time >= since)
            .group_by(Drink.name).order_by(func.count().desc())).all()
        shots = s.execute(
            select(Ingredient.name, func.count(), func.sum(PourLog.size_ml))
            .join(Ingredient, Ingredient.id == PourLog.ingredient_id).where(PourLog.time >= since)
            .group_by(Ingredient.name).order_by(func.count().desc())).all()
        total = s.scalar(select(func.sum(PourLog.size_ml)).where(PourLog.time >= since)) or 0
        return site.page(request, "admin/log.html", rows=rows, shots=shots, days=days, total=total,
                         events=eventlog.entries(site.event_log, errors_only=bool(errors)), errors=errors,
                         system_log=site.system_log)


@router.get("/admin/events.log")
def admin_events_file(site: SiteDep):
    """The whole event log as one download, oldest first."""
    newest = site.event_log
    files = [newest.with_name(f"{newest.name}.{n}") for n in (3, 2, 1)] + [newest]
    text = "".join(f.read_text(encoding="utf-8", errors="replace") for f in files if f.exists())
    return PlainTextResponse(text, headers={"Content-Disposition": 'attachment; filename="bartendro-events.log"'})


@router.get("/admin/system-log")
def admin_system_log(request: Request, site: SiteDep, boot: int = 0, warnings: int = 0):
    if not site.system_log:
        raise HTTPException(404, "no system log here (simulated pumps)")
    boots, entries, error = [], [], ""
    try:
        boots = journal.boots()
        entries = journal.entries(boot, warnings_only=bool(warnings))
    except journal.JournalError as e:
        error = str(e)
    return site.page(request, "admin/system_log.html", boots=boots, entries=entries, error=error, boot=boot,
                     warnings=warnings, limit=journal.LIMIT)


@router.get("/admin/system-log.txt")
def admin_system_log_file(site: SiteDep, boot: int = 0):
    if not site.system_log:
        raise HTTPException(404, "no system log here (simulated pumps)")
    try:
        text = journal.text(boot)
    except journal.JournalError as e:
        raise HTTPException(400, str(e)) from e
    name = "system-log-this-boot.txt" if boot == 0 else f"system-log-boot{boot}.txt"
    return PlainTextResponse(text, headers={"Content-Disposition": f'attachment; filename="{name}"'})
