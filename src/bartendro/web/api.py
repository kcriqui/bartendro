"""The JSON API behind the pages' buttons (static/app.js calls it), and the /ws socket that sends
the bot's status and pour events to every open screen.

The bot refuses what it can't do by raising BusyError (answered as 409) or CantPourError (400),
each with {"error": "..."}: see create_app(). Actions that run pumps answer 202 at once and the
work goes on in the background; the screens follow it through /ws.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from ..bot import CantPourError
from ..db import recipes
from ..db.menu import display_name, resolve_line, scale_recipe, strength_of
from ..db.models import Dispenser, Drink, Ingredient, RecipeItem
from ..hw.turn_off import TurnOffError
from .auth import AdminOnly
from .site import (
    Site,
    SiteDep,
    drink_plan,
    drinks_using,
    guest_event,
    one_line,
    ticks_per_ml_from_page,
    until_closed,
)

log = logging.getLogger(__name__)
router = APIRouter()  # what guests' screens use too
admin_router = APIRouter(dependencies=[AdminOnly])  # the Admin pages' buttons


class MakeRequest(BaseModel):
    size_ml: float | None = None
    strength: int = 0
    tartness: int = 0


class RunRequest(BaseModel):
    ms: int = Field(2000, gt=0)
    reverse: bool = False


class CleanRequest(BaseModel):
    which: str = "all"


class PumpRequest(BaseModel):
    ingredient: str = ""            # name; "" = empty
    ticks_per_ml: float | None = None


class LevelNoteRequest(BaseModel):
    note: str = Field("", max_length=200)


class PreviewRow(BaseModel):
    ingredient: str
    amount: str = ""
    unit: str = "parts"
    step: str = "after"


class PreviewRequest(BaseModel):
    size_ml: float | None = None
    rows: list[PreviewRow] = []


# -------------------------------------------------------------------- status

@router.get("/api/status")
def api_status(site: SiteDep):
    return guest_event(site.bot.status())


@router.post("/api/reset")
def api_reset(site: SiteDep):
    """Open to guests: the pop-up they get after an error has this button, and a party goes on."""
    site.bot.reset()
    return site.bot.status()


@admin_router.post("/api/check-levels", status_code=202)
def api_check_levels(site: SiteDep):
    site.bot.check_levels(background=True)
    return {"ok": True}


@admin_router.post("/api/levels/read")
def api_read_levels(site: SiteDep):
    """The level test page asks for this over and over."""
    return {"levels": site.bot.read_levels()}


@admin_router.post("/api/levels/note")
def api_note_levels(req: LevelNoteRequest, site: SiteDep):
    """Write the readings of this moment in the event log, with what was being tried."""
    levels = site.bot.read_levels()
    log.info("level test, %s: %s", one_line(req.note) or "no note",
             ", ".join(f"#{n} {'no answer' if level is None else level}" for n, level in levels.items()))
    return {"levels": levels}


# -------------------------------------------------------------------- drinks

@router.get("/api/drink/{drink_id}/plan")
def api_plan(drink_id: int, site: SiteDep, size_ml: float | None = None, strength: int = 0, tartness: int = 0):
    """What ordering this drink would pour, for the drink page: nothing moves."""
    return drink_plan(site.kept(), drink_id, size_ml, strength, tartness)


@router.post("/api/drink/{drink_id}/make", status_code=202)
def api_make(drink_id: int, req: MakeRequest, site: SiteDep):
    plan = site.bot.make_drink(drink_id, req.size_ml, req.strength, req.tartness, background=True)
    return {"pouring": display_name(plan.name), "ml": round(plan.pumped_ml)}


@router.post("/api/shot/{number}", status_code=202)
def api_shot(number: int, site: SiteDep):
    if not site.kept().opts["use_shotbot_ui"]:  # a screen that still shows the page
        raise CantPourError("Shots are switched off on this bot")
    # The amounts of shots and test pours are the bot's options: a request can't ask for more.
    plan = site.bot.shot(number, background=True)
    return {"pouring": display_name(plan.name), "ml": round(plan.pumped_ml)}


@router.post("/api/continue")
def api_continue(site: SiteDep):
    """Between the two stages of a pour: the guest has done the by-hand steps."""
    site.bot.continue_pour()
    return {"ok": True}


@router.post("/api/cancel-pour")
def api_cancel_pour(site: SiteDep):
    site.bot.continue_pour(cancel=True)
    return {"ok": True}


@admin_router.post("/api/drink-preview")
def api_drink_preview(req: PreviewRequest, site: SiteDep):
    """What the drink editor's unsaved rows would pour: per line pumped / by hand / missing,
    ml, and the drink's ABV and standard drinks. Nothing is saved."""
    kept = site.kept()
    with site.sessions() as s, s.no_autoflush:
        by_name = {i.name.lower(): i for i in s.scalars(select(Ingredient))}
        drink = Drink(name="preview", items=[])
        errors = []
        for n, row in enumerate(req.rows):
            name = one_line(row.ingredient)
            if not name:
                continue
            try:
                parts, amount, unit, step = recipes.row_line(row.amount, row.unit, row.step)
            except ValueError as e:
                errors.append(f"{name}: {e}")
                continue
            # a name no ingredient has: a stand-in with an id below 0, shown as "new ingredient"
            ing = by_name.get(name.lower()) or Ingredient(id=-1 - n, name=name, abv=0.0,
                                                           alcoholic=False, manual=False)
            drink.items.append(RecipeItem(ingredient=ing, ingredient_id=ing.id, parts=parts,
                                          amount=amount, unit=unit, step=step, position=n))
        if recipes.mixes_parts_and_ml(i.unit for i in drink.items if i.parts is not None):
            errors.append(recipes.MIXED_UNITS[0].upper() + recipes.MIXED_UNITS[1:])
        size = req.size_ml or float(kept.opts["drink_size"])  # what the pour uses
        amounts = scale_recipe(drink, size)
        pumped, on_hand = kept.stock.pumped, kept.stock.on_hand
        lines = []
        for i in drink.items:
            how = resolve_line(i, pumped, on_hand) if i.ingredient.id > 0 else "new"
            ml = amounts.get(i.ingredient_id)
            lines.append({"ingredient": i.ingredient.name, "how": how or "missing",
                          "ml": None if ml is None else round(ml, 1),
                          "text": i.hand_text if i.parts is None else "", "step": i.step,
                          "by_hand": i.by_hand})
        total, abv, std = strength_of([(i.ingredient, amounts[i.ingredient_id]) for i in drink.items
                                       if i.ingredient_id in amounts])
        s.rollback()
    return {"lines": lines, "size_ml": round(size), "total_ml": round(total), "abv": round(abv, 1),
            "std_drinks": round(std, 2), "errors": errors}


# --------------------------------------------------------------------- pumps

@admin_router.post("/api/dispenser/{number}")
def api_set_dispenser(number: int, req: PumpRequest, site: SiteDep):
    """Put a bottle on a pump (by ingredient name; "" = empty) and/or set its calibration."""
    bot = site.bot
    if not 1 <= number <= bot.dispenser_count:
        raise CantPourError(f"no dispenser #{number}")
    with site.sessions() as s:
        d = s.get(Dispenser, number) or Dispenser(number=number)
        s.add(d)
        name = one_line(req.ingredient)
        if name:
            ing = s.scalar(select(Ingredient).where(func.lower(Ingredient.name) == name.lower()))
            if ing is None:
                raise CantPourError(f"no ingredient called {name!r} - add it under Ingredients first")
            if ing.manual:
                raise CantPourError(f"{ing.name} is marked as never going on a pump")
            d.ingredient = ing
        else:
            d.ingredient = None
        per_ml = ticks_per_ml_from_page(req.ticks_per_ml)
        if per_ml != d.ticks_per_ml:  # not when only the bottle changed
            d.ticks_per_ml, d.replaced = per_ml, False
        s.commit()
        # what the pump's card shows next: the drinks this bottle is in, and the size of the menu
        makeable = site.kept().menu  # read again here (the bottles just changed), ready for the next page
        makes = drinks_using(makeable, d.ingredient) if d.ingredient else []
        result = {"ingredient": d.ingredient.name if d.ingredient else "", "makes": len(makes),
                  "drinks": [{"id": drink_id, "name": drink_name} for drink_id, drink_name in makes],
                  "menu": len(makeable), "replaced": bool(d.replaced)}
    site.recheck_soon()
    return result


@admin_router.post("/api/dispenser/{number}/keep-calibration")
def api_keep_calibration(number: int, site: SiteDep):
    """The stand-in calibration of a replaced pump will do: stop mentioning it."""
    with site.sessions() as s:
        d = s.get(Dispenser, number)
        if d is None:
            raise CantPourError(f"no dispenser #{number}")
        d.replaced = False
        s.commit()
    return {"ok": True}


@admin_router.post("/api/dispenser/{number}/test", status_code=202)
def api_test(number: int, site: SiteDep):
    site.bot.test_dispense(number, background=True)
    return {"ok": True}


@admin_router.post("/api/dispenser/{number}/clean", status_code=202)
def api_clean_pump(number: int, site: SiteDep):
    site.bot.clean_pump(number, background=True)
    return {"ok": True}


@admin_router.post("/api/dispenser/{number}/run", status_code=202)
def api_run(number: int, req: RunRequest, site: SiteDep):
    site.bot.run_pump(number, req.ms, req.reverse, background=True)
    return {"ok": True}


@admin_router.post("/api/pumps/run", status_code=202)
def api_run_all(req: RunRequest, site: SiteDep):
    """Every pump with a bottle: prime all the lines, or (reverse) empty them."""
    site.bot.run_pumps(None, req.ms, req.reverse, background=True)
    return {"ok": True}


@admin_router.post("/api/clean", status_code=202)
def api_clean(req: CleanRequest, site: SiteDep):
    site.bot.clean(req.which, background=True)
    return {"ok": True}


# ------------------------------------------------------------------ the Pi's power

def _turn_off(site: Site, restart: bool) -> dict:
    """Every screen is told first: once the Pi has agreed there may be no time left to."""
    if site.turn_off is None:
        raise HTTPException(404, "not on this copy")
    site.bot.close({"type": "turning_off", "restart": restart})
    what = "restart" if restart else "shut down"
    log.info("Admin: asked the Pi to %s", what)
    try:
        site.turn_off(restart)
    except TurnOffError as e:
        log.error("the Pi didn't %s: %s", what, e)
        site.bot.reopen()
        raise HTTPException(500, f"The Pi didn't {what}: {e}") from e
    except BaseException:
        site.bot.reopen()
        raise
    return {"ok": True}


@admin_router.post("/api/pi/shut-down", status_code=202)
def api_shut_down(site: SiteDep):
    return _turn_off(site, restart=False)


@admin_router.post("/api/pi/restart", status_code=202)
def api_restart(site: SiteDep):
    return _turn_off(site, restart=True)


# ---------------------------------------------------------------- the socket

@router.websocket("/ws")
async def ws(websocket: WebSocket, site: SiteDep):
    """Sends the bot's status now, then every event as it happens (create_app's lifespan puts
    them in each socket's queue), until the socket closes."""
    await websocket.accept()
    site.log_socket(websocket)
    events: asyncio.Queue = asyncio.Queue()
    site.clients.add(events)
    closed = asyncio.create_task(until_closed(websocket))
    try:
        await websocket.send_json(guest_event({"type": "status", **site.bot.status()}))
        if site.power and (power := site.power.status()):  # it may have changed while the screen was away
            await websocket.send_json({"type": "power", **power})
        while not closed.done():
            event = asyncio.create_task(events.get())
            await asyncio.wait({event, closed}, return_when=asyncio.FIRST_COMPLETED)
            if not event.done():
                event.cancel()
                break
            await websocket.send_json(event.result())
    except (WebSocketDisconnect, RuntimeError):
        pass  # closed by the browser
    finally:
        closed.cancel()
        site.clients.discard(events)
