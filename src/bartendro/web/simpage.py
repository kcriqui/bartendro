"""The /sim page: watch the simulated pumps turn, jam one, change a bottle's level. Only when the
pumps are simulated (bartendro-web --sim N); with real pumps every address here answers 404."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..db.models import Dispenser
from ..hw.driver import TICKS_PER_ML
from .site import Site, SiteDep, guest_event, static_version, until_closed

SIM_COLUMNS = 3  # the sim page lays the pumps out 3 wide (Kevin's bots: 3 x 5)
SIM_PUSH_SECONDS = 0.1  # the sim page's update rate (only sent when something changed)

router = APIRouter()


class SimLevelRequest(BaseModel):
    level: int = Field(ge=0, le=1023)  # the liquid level sensor's reading


class SimView:
    """What the page shows: every simulated dispenser, what's loaded in it, and how far each
    pump is through the pour in progress."""

    def __init__(self, site: Site):
        self.site = site
        self._bottles: dict[int, tuple] = {}  # pump number -> (bottle name, ticks/ml), from the database
        self._bottles_version = None          # the database's version (db.Changes) they were read at
        self._pour_ml: dict[int, float] = {}  # the pour stage in progress: pump number -> ml
        self._ticks_before: dict[int, float] = {}  # each pump's tick count when that stage started

    def pour_started(self, event: dict) -> None:
        """Called by the bot just before it pumps a stage, so the page can show each pump's
        progress through the whole pour (pulsed pours run a pump in several bursts)."""
        bot = self.site.bot
        plan = bot.current
        if event.get("type") != "pouring" or plan is None:
            return
        stage = plan.pre_pumps if event.get("stage") == 1 else plan.pumps
        self._ticks_before = {i + 1: self.site.sim.ports[d.port].snapshot()["ticks"]
                              for i, d in enumerate(bot.driver.dispensers)}
        self._pour_ml = dict(stage)

    def state(self) -> dict:
        """Every simulated dispenser, in pump order, plus what's loaded in it."""
        site = self.site
        version = site.bot.changes.version()  # asked before reading: a change meanwhile is seen next time
        if self._bottles_version != version:
            with site.sessions() as s:
                self._bottles = {d.number: (d.ingredient.name if d.ingredient else "", d.ticks_per_ml)
                                 for d in s.scalars(select(Dispenser))}
            self._bottles_version = version
        pumps = []
        for i, d in enumerate(site.bot.driver.dispensers):
            number = i + 1
            bottle, ticks_per_ml = self._bottles.get(number, ("", None))
            snap = site.sim.ports[d.port].snapshot()
            pour_ml = self._pour_ml.get(number)
            pour_ticks = None if pour_ml is None else round(snap["ticks"] - self._ticks_before.get(number, 0), 1)
            pumps.append({"number": number, "bottle": bottle, "ticks_per_ml": ticks_per_ml or TICKS_PER_ML,
                          **snap, "pour_ml": pour_ml, "pour_ticks": pour_ticks})
        return {"status": guest_event(site.bot.status()), "pumps": pumps}


def _simulated_pump(site: Site, number: int):
    """The SimDispenser behind pump #number, for the controls."""
    if site.sim is None:
        raise HTTPException(404)
    if not site.sim_controls:
        raise HTTPException(403, "the simulator controls are switched off here")
    if not 1 <= number <= site.bot.dispenser_count:
        raise HTTPException(404, f"no dispenser #{number}")
    return site.sim.ports[site.bot.driver.dispensers[number - 1].port]


@router.get("/sim")
def sim_page(request: Request, site: SiteDep):
    if site.sim is None:
        raise HTTPException(404, "not simulating: this bot has real pumps")
    return site.templates.TemplateResponse(request, "sim.html", {
        "bot_name": site.bot_name, "controls": site.sim_controls, "columns": SIM_COLUMNS,
        "v": static_version("sim.js", "sim.css")})


@router.post("/api/sim/{number}/jam")
def sim_jam(number: int, site: SiteDep):
    """Toggle a jam: the pump stalls (current sense) now if it's running, else when it next runs."""
    d = _simulated_pump(site, number)
    d.jammed = not d.jammed
    if d.jammed and d.dispensing:
        d.stall()
    return {"jammed": d.jammed}


@router.post("/api/sim/{number}/level")
def sim_level(number: int, req: SimLevelRequest, site: SiteDep):
    d = _simulated_pump(site, number)
    d.level = req.level
    return {"level": d.level}


@router.websocket("/ws/sim")
async def ws_sim(websocket: WebSocket, site: SiteDep):
    """Sends the pumps' state whenever it has changed, at most every SIM_PUSH_SECONDS."""
    if site.sim is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    site.log_socket(websocket)
    last = None
    closed = asyncio.create_task(until_closed(websocket))
    try:
        while not closed.done():
            state = site.sim_view.state()
            if state != last:
                await websocket.send_json(state)
                last = state
            await asyncio.wait({closed}, timeout=SIM_PUSH_SECONDS)
    except (WebSocketDisconnect, RuntimeError):
        pass  # closed by the browser
    finally:
        closed.cancel()
