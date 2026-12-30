"""The bot: state, one action at a time, and turning drinks into pump commands.
Port of ui/bartendro/mixer.py + fsm.py; works the same with real hardware or the simulator.

The web app (or anything else) calls make_drink / shot / clean / ...; those check what they
can up front (raising BusyError or CantPourError straight away) and then, with
background=True, do the pumping in a worker thread. Listeners get every state change and
pour event, from whichever thread caused it.

States (old fsm end states, plus the busy ones the old UI never showed):
    READY / LOW / OUT   levels fine / some bottle low / some bottle out (sensors on)
    HARD_OUT            nothing on the menu can be made
    POURING / CLEANING  busy
    CURRENT_SENSE       a pump stalled: check it, then reset()
    ERROR               hardware trouble: reset()
"""

from __future__ import annotations

import enum
import json
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from .db import Changes, options
from .db.menu import HAND, PUMP, Stock, makeable_drinks, resolve_line, scale_recipe, stock
from .db.models import Dispenser, Drink, Ingredient, Level, PourLog, RecipeItem, utcnow
from .hw import protocol as p
from .hw.driver import MAX_DISPENSE_ML, MAX_TICKS_PER_ML, MIN_TICKS_PER_ML, DriverError, OverCurrentError

log = logging.getLogger(__name__)

# From ui/bartendro/mixer.py
LIQUID_OUT_THRESHOLD = 75
LIQUID_LOW_THRESHOLD = 120
CLEAN_SECONDS = 10
CLEAN_STAGGER = 0.15  # s between starting/stopping pumps (spreads the current draw)
SPEED_BLEND = 0.5  # weight of a new speed measurement vs the stored one: one odd run can't take over
SPEED_JUMP = 0.3  # a measured speed this far from the stored one goes in the log (tube wear? air?)
CLEAN_LEFT = [4, 5, 6, 7, 8, 9, 10]          # dispenser indexes on a 15-pump bot
CLEAN_RIGHT = [0, 1, 2, 3, 11, 12, 13, 14]
LED_DONE_SECONDS = 5  # the "drink done" LED pattern shows this long, then back to idle
MIN_DRINK_ML = 10
MAX_SIZE_FACTOR = 2  # the largest drink: this many times its normal size (the drink page's "+")
CONTINUE_TIMEOUT = 300  # s to wait for the guest between two pour stages
LOCK_WAIT = 0.25  # s an action waits for the lock before reporting busy
RUN_PUMP_MAX_MS = 60_000  # longest manual pump run (priming a long line)
START_WAIT = 20     # s at start-up for pumps still on a count (the copy before us was killed mid-pour)
SHUTDOWN_WAIT = 20  # s the service waits for a pour to end when it is stopped (systemd allows 30)


def valid_ticks_per_ml(per_ml: float) -> bool:
    return MIN_TICKS_PER_ML <= per_ml <= MAX_TICKS_PER_ML


class State(str, enum.Enum):
    STARTING = "starting"
    READY = "ready"
    LOW = "low"
    OUT = "out"
    HARD_OUT = "hard_out"
    POURING = "pouring"
    CLEANING = "cleaning"
    CURRENT_SENSE = "current_sense"
    ERROR = "error"


STATUS_COLORS = {  # case status LED, as the old _state_* functions set it
    State.READY: (0, 1, 0), State.LOW: (1, 1, 0), State.OUT: (1, 0, 0),
    State.HARD_OUT: (1, 0, 0), State.ERROR: (1, 0, 0), State.CURRENT_SENSE: (1, 0, 0),
}


class BotError(Exception):
    pass


class BusyError(BotError):
    """Another drink (or cleaning, ...) is in progress."""


class CantPourError(BotError):
    """This request can't be done (missing ingredient, bottle out, bad size, ...)."""


def _pump_list(indexes) -> str:
    """Dispenser indexes (0-based) as the numbers people see: "#1, #4"."""
    return ", ".join(f"#{i + 1}" for i in indexes)


@dataclass
class HandStep:
    """Something the guest adds before or after the pour: a manual ingredient's share of the
    mix (ml, e.g. half and half) or a counted amount like "2 dashes" (text)."""
    ingredient: str
    ml: float | None = None
    text: str = ""

    def as_list(self) -> list:
        return [self.ingredient, None if self.ml is None else round(self.ml), self.text]


@dataclass
class Plan:
    """What pouring one drink means: ml per dispenser number, and what to add by hand."""
    drink_id: int | None
    name: str
    size_ml: float
    pumps: dict[int, float]  # dispenser number -> ml
    after: list[HandStep] = field(default_factory=list)   # the guest adds these after the pour
    before: list[HandStep] = field(default_factory=list)  # ...and these first (absinthe rinse, mint)
    instructions: str = ""  # what goes under the spout, e.g. "Pour into a shaker."
    finish: str = ""        # e.g. "Shake with ice and strain."
    # "before" lines that are on a pump (an absinthe rinse from a dispenser): poured first, then
    # the guest does the before steps and presses Continue, then the rest is poured.
    pre_pumps: dict[int, float] = field(default_factory=dict)

    @property
    def pumped_ml(self) -> float:
        return sum(self.pumps.values()) + sum(self.pre_pumps.values())


def plan_pour(drink: Drink, have: Stock, opts: dict, size_ml: float | None = None, strength: int = 0,
              tartness: int = 0) -> Plan:
    """What pouring `drink` means with these bottles (menu.stock) and options (options.get_all).
    Reads nothing from the database: a pour is planned from what Bot.plan_drink has just read
    there, the drink page's amounts from what the web app keeps (web/site.py)."""
    steps = int(opts["strength_steps"])
    if abs(strength) > steps or abs(tartness) > steps:
        raise CantPourError(f"strength and tartness go from -{steps} to {steps}")
    default = drink.size_ml or int(opts["drink_size"])
    size = float(size_ml or default)
    largest = min(MAX_DISPENSE_ML, MAX_SIZE_FACTOR * default)
    if not MIN_DRINK_ML <= size <= largest:
        raise CantPourError(f"drink size must be {MIN_DRINK_ML}-{largest:g} ml")
    amounts = scale_recipe(drink, size, strength, tartness)
    plan = Plan(drink.id, drink.name, size, {}, instructions=drink.instructions,
                finish=drink.finish)
    pumped, on_hand = have.pumped, have.on_hand
    min_ml = float(opts["min_pump_ml"])
    for item in drink.items:
        name = item.ingredient.name
        first = item.step == "before"  # goes in before the main pour
        how = resolve_line(item, pumped, on_hand)
        if how is None:
            if item.pumpable and item.parts is not None:
                _dispenser_for(have, item.ingredient)  # raises "no dispenser has X" / "X is out"
            raise CantPourError(f"{name} isn't on hand")
        ml = item.pump_ml(amounts.get(item.ingredient_id)) if how == PUMP else 0.0
        if how == PUMP and ml < min_ml and item.ingredient_id in on_hand:
            how = HAND  # too little to pump accurately: the guest adds it
        if how == HAND:
            if item.parts is None:  # a counted amount: "2 dashes"
                step = HandStep(name, text=item.hand_text)
            else:                   # its share of the mix, in ml
                step = HandStep(name, amounts[item.ingredient_id])
            (plan.before if first else plan.after).append(step)
            continue
        number = _dispenser_for(have, item.ingredient)
        stage = plan.pre_pumps if first else plan.pumps
        stage[number] = stage.get(number, 0) + ml
    if not plan.pumps:
        raise CantPourError(f"{drink.name} has nothing for the pumps to pour")
    return plan


def _dispenser_for(have: Stock, ingredient: Ingredient) -> int:
    """The dispenser to pour `ingredient` from: one holding exactly it, else one holding a
    brand of it (Tito's for Vodka); lowest number first; skipping bottles that are out."""
    # (how many steps its bottle is from `ingredient`, dispenser number, out?)
    candidates = [(b.chain.index(ingredient.id), b.number, b.out) for b in have.bottles
                  if ingredient.id in b.chain]
    if not candidates:
        raise CantPourError(f"no dispenser has {ingredient.name}")
    usable = [number for _steps, number, out in sorted(candidates) if not out]
    if not usable:
        raise CantPourError(f"{ingredient.name} is out")
    return usable[0]


class Bot:
    def __init__(self, driver, sessions: sessionmaker[Session], expected_dispensers: int | None = None,
                 note_replaced: bool = True):
        self.driver = driver
        self.sessions = sessions
        self.changes = Changes(sessions)  # tells the web app when to read its drink lists again
        # How many dispensers this bot has ([hardware] dispensers in its config). With a pump on
        # every router port, one that doesn't answer is left out and the rest carry on (`missing`).
        # With fewer pumps than ports nothing says which one is missing: they are numbered in the
        # order found, every pump after it would get the next bottle, so the bot refuses to pour.
        self.expected_dispensers = expected_dispensers
        self.note_replaced = note_replaced  # off for simulated pumps: a bot's real calibrations aren't theirs
        self._left_out: list[int] = []  # the missing pumps already looked for twice
        self.state = State.STARTING
        self.message = ""
        self.current: Plan | None = None  # what's being poured
        self._lock = threading.Lock()     # held for the whole of any action that moves pumps
        self._listeners: list = []
        self._led_timer: threading.Timer | None = None
        self._go_on = threading.Event()   # the guest pressed Continue between two pour stages
        self._waiting = False
        self._cancelled = False
        self._closing = False             # the service is stopping: nothing new starts
        # The ERROR / CURRENT_SENSE the bot is in, as (state, message). Maintenance (cleaning,
        # running a pump, a level check) is allowed meanwhile and changes the state it shows, so
        # the fault is kept here; only a Reset or a start that finds the pumps right clears it.
        self._fault: tuple[State, str] | None = None

    # ------------------------------------------------------------ status / events

    @property
    def dispenser_count(self) -> int:
        """How many pumps the bot has, counting the ones that don't answer (`missing`)."""
        return self.driver.ports if self.driver.by_port else self.driver.count()

    @property
    def pumps(self) -> list[int]:
        """The numbers of the pumps that answer: the only ones to pour from."""
        return [i + 1 for i in self.driver.indexes()]

    @property
    def missing(self) -> list[int]:
        """The numbers of the pumps that don't answer; the bot carries on without them."""
        return [i + 1 for i in self.driver.missing()]

    def missing_text(self) -> str:
        """What Admin says about the missing pumps ("" if none)."""
        missing = self.missing
        if not missing:
            return ""
        many = len(missing) > 1
        text = (f"{'Pumps' if many else 'Pump'} {_pump_list(self.driver.missing())} "
                f"{'are' if many else 'is'} not answering. Bartendro carries on without "
                f"{'them' if many else 'it'}: drinks only {'they' if many else 'it'} can pour are off the menu.")
        return text + self._same_ids() + (" Check the cable or swap the dispenser, then press Reset.")

    def status(self) -> dict:
        plan = self.current  # read once: the pour's thread clears it when the pour ends
        return {"state": self.state.value, "message": self.message,
                "busy": self._lock.locked(), "dispensers": len(self.pumps), "missing": self.missing,
                "pouring": plan.name if plan else None}

    def subscribe(self, fn) -> None:
        """fn(event: dict) is called on every change; event["type"] is "status" or a pour event."""
        self._listeners.append(fn)

    def unsubscribe(self, fn) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _emit(self, event: dict) -> None:
        for fn in list(self._listeners):
            try:
                fn(event)
            except Exception:
                log.exception("bot listener failed")

    def _set_state(self, state: State, message: str = "") -> None:
        self.state, self.message = state, message
        if state in STATUS_COLORS:
            self.driver.set_status_color(*STATUS_COLORS[state])
        log.info("state %s %s", state.value, message)
        self._emit({"type": "status", **self.status()})

    # ----------------------------------------------------------------- actions

    def start(self) -> None:
        """Check the pumps and the levels and settle into a resting state (old EVENT_START)."""
        self._run(self._start, background=False, allow_broken=True)

    def reset(self) -> None:
        """Clear CURRENT_SENSE / ERROR (old EVENT_RESET), if the pumps are found right again."""
        self._run(self._reset, background=False, allow_broken=True)

    def check_levels(self, background: bool = False) -> None:
        self._run(self._check, background=background, allow_broken=True)

    def read_levels(self) -> dict[int, int | None]:
        """What every pump's level sensor reads right now, {pump number: 0-1023, None = no answer},
        for the level test page: whether the sensors are switched on or not, and without changing
        a bottle's level or the bot's state. The lock is let go after every pump, so that a guest
        never finds the bot busy because someone is watching the levels."""
        @contextmanager
        def bus():
            if self._closing or not self._lock.acquire(timeout=LOCK_WAIT):
                raise BusyError("Bartendro is busy - the levels are read again when it's done")
            try:
                yield
            finally:
                self._lock.release()

        levels: dict[int, int | None] = {}
        with bus():
            self.driver.update_liquid_levels()
            time.sleep(0.01)  # the dispensers measure
            pumps = list(self.driver.indexes())
        for i in pumps:
            level = -1
            for _try in range(2):  # the router garbles a packet now and then
                with bus():
                    level = self.driver.get_liquid_level(i, quick=True) if i in self.driver.indexes() else -1
                time.sleep(0.001)  # let whoever is waiting for the lock have it
                if level >= 0:
                    break
            levels[i + 1] = level if level >= 0 else None
        return levels

    def plan_drink(self, drink_id: int, size_ml: float | None = None, strength: int = 0,
                   tartness: int = 0) -> Plan:
        """What pouring this drink means right now: everything is read from the database here
        (the drink, the bottles, the options), so a pour never goes by something kept from earlier."""
        with self.sessions() as s:
            drink = s.scalar(select(Drink).where(Drink.id == drink_id).options(
                selectinload(Drink.items).joinedload(RecipeItem.ingredient)))
            if drink is None:
                raise CantPourError(f"no drink #{drink_id}")
            opts = options.get_all(s)
            have = stock(s, self.pumps, opts["use_liquid_level_sensors"])
            return plan_pour(drink, have, opts, size_ml, strength, tartness)

    def make_drink(self, drink_id: int, size_ml: float | None = None, strength: int = 0,
                   tartness: int = 0, background: bool = False) -> Plan:
        plan = self.plan_drink(drink_id, size_ml, strength, tartness)
        self._run(self._pour, plan, background=background)
        return plan

    def shot(self, number: int, ml: float | None = None, background: bool = False) -> Plan:
        """A shot of whatever is in dispenser #number (old dispense_shot)."""
        with self.sessions() as s:
            d = self._dispenser(s, number)
            if d.ingredient is None:
                raise CantPourError(f"dispenser #{number} is empty")
            self._check_not_out(s, d)
            ml = float(ml or options.get(s, "shot_size"))
            plan = Plan(None, d.ingredient.name, ml, {number: ml})
            ingredient_id = d.ingredient_id
        if not 0 < ml <= MAX_DISPENSE_ML:
            raise CantPourError(f"shot size must be 1-{MAX_DISPENSE_ML} ml")
        self._run(self._pour, plan, ingredient_id, background=background)
        return plan

    def test_dispense(self, number: int, ml: float | None = None, background: bool = False) -> None:
        """Admin: pour ml (option test_dispense_ml) from one dispenser at full speed to check the
        calibration. Allowed in ERROR too, like the old fsm; not logged."""
        with self.sessions() as s:
            self._dispenser(s, number)
            ml = float(ml or options.get(s, "test_dispense_ml"))
        if not 0 < ml <= MAX_DISPENSE_ML:
            raise CantPourError(f"test amount must be 1-{MAX_DISPENSE_ML} ml")
        plan = Plan(None, f"test #{number}", ml, {number: ml})
        self._run(self._pour, plan, None, True, background=background, allow_broken=True)

    def run_pump(self, number: int, ms: int, reverse: bool = False, background: bool = False) -> None:
        """Admin: run one pump for ms milliseconds, e.g. to prime a line or (reverse) empty it."""
        self.run_pumps([number], ms, reverse, background)

    def run_pumps(self, numbers: list[int] | None, ms: int, reverse: bool = False,
                  background: bool = False) -> None:
        """Admin: run several pumps (None: the ones with a bottle) for ms milliseconds - prime all
        the lines, or empty them back into the bottles (reverse) before swapping bottles."""
        every = numbers is None
        with self.sessions() as s:
            if every:
                numbers = [d.number for d in s.scalars(select(Dispenser).where(
                    Dispenser.ingredient_id.is_not(None), Dispenser.number.in_(self.pumps)))]
            for n in numbers:
                self._dispenser(s, n)
        if reverse:
            old = [n for n in numbers if not self.reverses(n)]
            if old and not every:
                raise CantPourError(f"pump #{old[0]} has old (v2) firmware: it can't run backwards")
            numbers = [n for n in numbers if n not in old]
            if not numbers:
                raise CantPourError("none of the pumps with a bottle can run backwards (v2 firmware)")
        if not numbers:
            raise CantPourError("no pumps have a bottle")
        if not 0 < ms <= RUN_PUMP_MAX_MS:
            raise CantPourError(f"run time must be 1-{RUN_PUMP_MAX_MS} ms")
        self._run(self._run_pumps, [n - 1 for n in numbers], ms, reverse, background=background,
                  allow_broken=True)

    def versions(self) -> dict[int, int]:
        """{dispenser number: firmware version}."""
        return {d.index + 1: d.version for d in self.driver.dispensers}

    def reverses(self, number: int) -> bool:
        """Whether pump #number can run backwards (firmware 3+: the old app offered it only there)."""
        return self.versions().get(number, 3) > 2

    def clean(self, which: str = "all", background: bool = False) -> None:
        """Run the pumps for 10 s to flush the lines (old CleanCycle). `which`: all/left/right;
        left and right only mean something on a 15-pump bot."""
        if which not in ("all", "left", "right"):
            raise CantPourError("clean: all, left or right")
        pumps = self.driver.indexes()
        if self.dispenser_count == 15 and which != "all":
            bank = CLEAN_LEFT if which == "left" else CLEAN_RIGHT
            pumps = [i for i in bank if i in pumps]
        if not pumps:
            raise CantPourError("none of those pumps is answering")
        self._run(self._clean, which, pumps, background=background, allow_broken=True)

    def clean_pump(self, number: int, background: bool = False) -> None:
        """Clean one pump (#1-#N) the same way: 10 s forward. Not in the old UI - Kevin cleans
        one pump at a time."""
        self._check_answers(number)
        self._run(self._clean, f"#{number}", [number - 1], background=background, allow_broken=True)

    def continue_pour(self, cancel: bool = False) -> None:
        """The guest finished the between-stages steps (or gave up: `cancel`)."""
        if not self._waiting:
            raise CantPourError("nothing is waiting to continue")
        self._cancelled = cancel
        self._go_on.set()

    def close(self, event: dict) -> None:
        """The computer is about to be shut down: refuse if a pump is in use (BusyError), else
        start nothing new from now on and send every screen `event`."""
        if self._closing or not self._lock.acquire(timeout=LOCK_WAIT):
            raise BusyError("Bartendro is busy - try again when it has finished")
        self._closing = True
        self._lock.release()
        self._emit(event)

    def reopen(self) -> None:
        """It isn't being shut down after all: carry on, and have the screens show the status again."""
        self._closing = False
        self._emit({"type": "status", **self.status()})

    def shutdown(self, wait: float = SHUTDOWN_WAIT) -> bool:
        """The service is stopping. Nothing new starts; a pour in progress gets `wait` s to end
        (and be logged); then every motor is told to stop. False if it was still busy: those
        pumps are left alone, since their counts end by themselves and stopping them part-way
        would leave them stuck. The lock is kept, so call this once, last."""
        self._closing = True
        if self._waiting:  # between two pour stages: don't wait for the guest
            self._cancelled = True
            self._go_on.set()
        if not self._lock.acquire(timeout=wait):
            log.warning("stopping while still busy (%s): the pumps finish their counts on their own",
                        self.message or self.state.value)
            return False
        self._cancel_led_timer()
        for i in self.driver.indexes():
            try:
                self.driver.stop(i)
            except Exception:
                log.exception("could not stop pump #%d", i + 1)
        # Steady blue, so everyone can see that Bartendro isn't running but the power is on. The router
        # keeps the LED clock going without us, so the idle fade would go on as long as there is power.
        self._safe_led(self.driver.led_not_running)
        log.info("stopped: no pump is running")
        return True

    # ------------------------------------------------------------ internals

    def _run(self, fn, *args, background: bool, allow_broken: bool = False) -> None:
        """Take the lock (or raise BusyError), then run fn here or in a worker thread. Errors
        while pumping become the CURRENT_SENSE / ERROR state instead of exceptions."""
        # Short wait: the LED timer holds the lock for a few ms; a real action holds it far longer.
        if self._closing or not self._lock.acquire(timeout=LOCK_WAIT):
            raise BusyError("Bartendro is busy - try again in a moment")
        if not allow_broken and self.state in (State.ERROR, State.CURRENT_SENSE):
            self._lock.release()
            raise CantPourError("Bartendro needs a reset first: " + (self.message or self.state.value))

        def work():
            self._cancel_led_timer()
            try:
                fn(*args)
            except OverCurrentError as e:
                self._safe_led_idle()
                self._fail(State.CURRENT_SENSE, str(e))
            except (DriverError, OSError) as e:
                log.exception("hardware error")
                self._safe_led_idle()
                self._fail(State.ERROR, str(e))
            except Exception as e:  # never leave the bot stuck busy
                log.exception("unexpected error")
                self._fail(State.ERROR, f"internal error: {e}")
            finally:
                self.current = None
                self._lock.release()

        if background:
            threading.Thread(target=work, name=fn.__name__, daemon=True).start()
        else:
            work()

    def _fail(self, state: State, message: str) -> None:
        """Go to ERROR / CURRENT_SENSE and stay there until a Reset (see _fault)."""
        self._fault = (state, message)
        self._set_state(state, message)

    def _check_answers(self, number: int) -> None:
        if number in self.missing:
            raise CantPourError(f"pump #{number} isn't answering")
        if number not in self.pumps:
            raise CantPourError(f"no dispenser #{number} (found {len(self.pumps)})")

    def _dispenser(self, s: Session, number: int) -> Dispenser:
        self._check_answers(number)
        d = s.get(Dispenser, number)
        if d is None:
            d = Dispenser(number=number)
            s.add(d)
            s.flush()
        return d

    def _check_not_out(self, s: Session, d: Dispenser) -> None:
        if options.get(s, "use_liquid_level_sensors") and d.level is Level.OUT:
            raise CantPourError(f"dispenser #{d.number} ({d.ingredient.name}) is out")

    def _pump(self, plan: Plan, pumps: dict[int, float], fast: bool = False) -> None:
        """Run one stage of a pour: {dispenser number: ml}, with each pump's calibration and
        measured speeds and the bot's mixing options. Returns when every pump has stopped."""
        with self.sessions() as s:
            calibration = {}  # dispenser index -> ticks per ml, where one is set
            rates = {}        # dispenser index -> its measured speed curve, where there is one
            for number in pumps:
                d = s.get(Dispenser, number)
                if d is None:
                    continue
                if d.ticks_per_ml and not valid_ticks_per_ml(d.ticks_per_ml):  # saved before the pages checked it
                    log.warning("pump #%d: ignoring its calibration of %s ticks/ml", number, d.ticks_per_ml)
                elif d.ticks_per_ml:
                    calibration[number - 1] = d.ticks_per_ml
                if d.speeds:
                    rates[number - 1] = json.loads(d.speeds)
            mixing = options.get(s, "pour_mixing")
            settings = {"mixing": mixing, "pulses": options.get(s, "pour_pulses"), "rates": rates,
                        "ticks_per_second": options.get(s, "pump_ticks_per_second"),
                        "max_speed": options.get(s, "pump_max_speed")}
        started = time.monotonic()
        stats_before = dict(getattr(self.driver, "stats", {}))
        finished = self.driver.pour_ml({number - 1: ml for number, ml in pumps.items()}, always_fast=fast,
                                       ticks_per_ml=calibration, **settings) or {}
        stats = getattr(self.driver, "stats", {})
        packets, retried = (stats.get(k, 0) - stats_before.get(k, 0) for k in ("exchanges", "retried"))

        def summary(number: int, ml: float) -> str:  # "#3 45.0 ml done at 4.2 s"
            done = f" done at {finished[number - 1]:.1f} s" if number - 1 in finished else ""
            return f"#{number} {ml:.1f} ml{done}"
        log.info("poured %s (%s): %s in %.1f s (%d packets, %d retried)", plan.name, mixing,
                 ", ".join(summary(number, ml) for number, ml in sorted(pumps.items())),
                 time.monotonic() - started, packets, retried)

    def _pour(self, plan: Plan, shot_ingredient: int | None = None, test: bool = False) -> None:
        self.current = plan
        self._set_state(State.POURING, plan.name)
        self.driver.led_dispense()
        after = [h.as_list() for h in plan.after]
        if plan.pre_pumps:
            # Stage 1 of 2: the "before" lines that are on a pump (an absinthe rinse); then the
            # guest does the by-hand "before" steps and presses Continue.
            self._emit({"type": "pouring", "name": plan.name, "ml": round(sum(plan.pre_pumps.values()), 1),
                        "stage": 1})
            self._pump(plan, plan.pre_pumps)
            if not self._guest_continues(plan):
                self.driver.led_idle()
                self._emit({"type": "cancelled", "name": plan.name})
                self._check()
                return
        self._emit({"type": "pouring", "name": plan.name, "ml": round(sum(plan.pumps.values())),
                    "after": after, "finish": plan.finish})
        self._pump(plan, plan.pumps, fast=test)
        self.driver.led_complete()
        self._led_timer = threading.Timer(LED_DONE_SECONDS, self._led_idle_if_free)
        self._led_timer.daemon = True
        self._led_timer.start()
        if not test:
            self._log_pour(plan, shot_ingredient)
        self._emit({"type": "done", "name": plan.name, "after": after, "finish": plan.finish})
        self._check()

    def _guest_continues(self, plan: Plan) -> bool:
        """Between the two stages of a pour: tell the screens what the guest should do now and
        wait for continue_pour(). False if the guest cancelled or CONTINUE_TIMEOUT ran out."""
        self._go_on.clear()
        self._cancelled, self._waiting = False, True
        self._emit({"type": "stage_done", "name": plan.name, "instructions": plan.instructions,
                    "before": [h.as_list() for h in plan.before]})
        try:
            went_on = self._go_on.wait(CONTINUE_TIMEOUT)
        finally:
            self._waiting = False
        return went_on and not self._cancelled

    def _log_pour(self, plan: Plan, shot_ingredient: int | None) -> None:
        """A row in the pour log (the stats on Admin > Log). Written so that it doesn't count as
        a change to the database (db.Changes): the menu isn't read again after every drink."""
        try:
            with self.changes.quiet() as s:
                s.add(PourLog(drink_id=plan.drink_id, ingredient_id=shot_ingredient,
                              size_ml=plan.pumped_ml))
                s.commit()
        except Exception:  # the drink is in the glass: missing from the stats, not an error state
            log.exception("could not log the pour of %s", plan.name)

    def _reset(self) -> None:
        # Restart the dispensers through the router's reset line and find them again, like the
        # old /ws/reset (driver.reset() = close + open). A stalled dispenser ignores every motor
        # and LED command until it restarts, so sending led_idle alone (as we did) left it dead.
        self.driver.discover()
        self._check_pumps()
        self._fault = None  # not before: a Reset that finds things still wrong changes nothing
        self._check()

    def _start(self) -> None:
        # On real hardware the dispensers aren't reset at start-up when they still answer (it
        # saves the router's 17 s), so what a copy that was killed left behind is still there:
        # a pump on a count (wait for it: stopping it would leave it stuck), or one running
        # with no count at all (old-style cleaning), which nothing else would ever stop. Their
        # LEDs still stand still too, from shutdown().
        self._safe_led_idle()
        self._check_pumps(wait=START_WAIT)
        for i in self.driver.indexes():
            self.driver.stop(i)
        self._fault = None
        self._check()

    def _check_pumps(self, wait: float = 0) -> None:
        """After a discovery or at start-up: are all the pumps there, and is none of them left
        part-way through a pour? If not, ERROR (no pours) with what to do about it, rather than
        drinks from the wrong bottles or in the wrong amounts. `wait`: s to give pumps that say
        they are dispensing (only at start-up can they really be)."""
        expected, driver = self.expected_dispensers, self.driver
        driver.number_by_port(expected == driver.ports)
        # not again for a pump that is already known to be missing: on a slow (1 MHz) router it takes 17 s
        if expected is not None and driver.count() != expected and not (self.missing and self.missing == self._left_out):
            log.warning("found %d dispensers, not %d: looking once more", driver.count(), expected)
            driver.discover()  # an id reply may have been lost
            if not driver.count() or (not driver.by_port and driver.count() != expected):
                raise DriverError(self._wrong_count(expected))
        self._left_out = self.missing
        if self.missing:
            log.warning("%s", self.missing_text())
        stuck = driver.stuck()
        if stuck and wait:
            log.warning("pump %s is on a count at start-up: waiting up to %d s for it", _pump_list(stuck), wait)
            stuck = self.driver.wait_finished(stuck, time.monotonic() + wait)
        if stuck:
            # the dispenser firmware keeps an unfinished count through the router's reset
            raise DriverError(f"pump {_pump_list(stuck)} was stopped part-way through a pour and can't "
                              "pour right again until Bartendro has been switched off and on")
        try:
            self._note_replaced()
        except Exception:  # the pumps are fine: no reason not to pour
            log.exception("could not check for replaced pumps")

    def _note_replaced(self) -> None:
        """Is there another pump on a number than at the last start? Its bottle stays, but the
        calibration and speeds were the old pump's. One that only moved here from another number
        brings its own along. A new one gets the average calibration of the bot's others (they are
        alike, and all off the built-in value in the same direction), marked `replaced` until
        someone calibrates it. What is dropped goes in the log."""
        driver = self.driver
        # numbered in the order found, with nothing to say how many there should be: a missing
        # pump would make every later one look replaced
        if not self.note_replaced or not (driver.by_port or driver.count() == self.expected_dispensers):
            return
        with self.sessions() as s:
            rows = {d.number: d for d in s.scalars(select(Dispenser))}
            before = {d.pump_id: (d.number, d.ticks_per_ml, d.speeds, d.speeds_at, d.replaced)
                      for d in rows.values() if d.pump_id is not None}
            new = []
            for pump in driver.dispensers:
                number = pump.index + 1
                d = rows.get(number)
                if d is None:
                    d = rows[number] = Dispenser(number=number)
                    s.add(d)
                if d.pump_id == pump.id:
                    continue
                if d.pump_id is not None:
                    if pump.id in before:
                        came_from, d.ticks_per_ml, d.speeds, d.speeds_at, d.replaced = before[pump.id]
                        log.warning("pump #%d is the one that was #%d: it keeps its calibration", number, came_from)
                    else:
                        log.warning("pump #%d was replaced: id %02X, was %02X (calibration %s ticks/ml, speeds %s)",
                                    number, pump.id, d.pump_id, d.ticks_per_ml, d.speeds)
                        d.ticks_per_ml = d.speeds = d.speeds_at = None
                        d.replaced = False
                        new.append(d)
                d.pump_id = pump.id
            others = [d.ticks_per_ml for d in rows.values()
                      if d.ticks_per_ml and not d.replaced and valid_ticks_per_ml(d.ticks_per_ml)]
            for d in new if others else []:  # none calibrated: then this one needn't be either
                d.ticks_per_ml, d.replaced = round(sum(others) / len(others), 2), True
                log.info("pump #%d: %s ticks/ml, the others' average, until it is calibrated", d.number, d.ticks_per_ml)
            if s.new or s.dirty:
                s.commit()

    def _wrong_count(self, expected: int) -> str:
        """The ERROR message for a bot that found more or fewer pumps than its config says."""
        found = self.driver.count()
        msg = f"found {found} of {expected} pumps."
        if not found:
            return msg + " Check the 24 V power and the dispenser cables, then press Reset"
        if found > expected:
            return msg + " Not pouring: set [hardware] dispensers in the bot's config to the real number"
        return msg + self._same_ids() + (" Not pouring: the pumps after a missing one would pour from the wrong bottles. "
                      "Check the dispenser cables, then press Reset")

    def _same_ids(self) -> str:
        """Which pumps were left out because they have the same id ("" if none)."""
        def pumps(ports: list[int]) -> str:
            return _pump_list(ports) if self.driver.by_port else f"on router ports {', '.join(map(str, ports))}"
        return "".join(f" Pumps {pumps(ports)} have the same id ({dup}): one of them needs its own."
                       for dup, ports in self.driver.id_conflicts)

    def _safe_led_idle(self) -> None:
        self._safe_led(self.driver.led_idle)

    def _safe_led(self, show) -> None:
        try:
            show()
        except Exception:
            log.exception("could not reset the dispenser LEDs")

    def _led_idle_if_free(self) -> None:
        if self._lock.acquire(timeout=LOCK_WAIT):  # not at once: read_levels() has it for moments
            try:
                self.driver.led_idle()
            finally:
                self._lock.release()

    def _cancel_led_timer(self) -> None:
        if self._led_timer:
            self._led_timer.cancel()
            self._led_timer = None

    def _run_pumps(self, indexes: list[int], ms: int, reverse: bool) -> None:
        self._set_state(State.POURING, f"{'emptying' if reverse else 'running'} pump {_pump_list(indexes)}")
        try:
            for i in indexes:  # staggered starts, like cleaning: spreads the current draw
                if reverse:
                    self.driver.set_motor_direction(i, p.MOTOR_DIRECTION_BACKWARD)
                if not self.driver.dispense_time(i, ms):
                    raise DriverError(f"pump #{i + 1} didn't accept the run command")
                if len(indexes) > 1:
                    time.sleep(CLEAN_STAGGER)
            time.sleep(ms / 1000 + 0.2)
        finally:
            if reverse:
                for i in indexes:
                    self.driver.set_motor_direction(i, p.MOTOR_DIRECTION_FORWARD)
        self._check()

    def _clean(self, which: str, pumps: list[int]) -> None:
        self._set_state(State.CLEANING, f"cleaning ({which})")
        self.driver.led_clean()
        with self.sessions() as s:
            measure = options.get(s, "calibrate_when_cleaning") and hasattr(self.driver, "measure_speeds")
        if measure:
            # Pump the cleaning solution in steps at a few speeds instead of one 10 s run, timing
            # each: water is a realistic load, and the bot gets cleaned now and then anyway.
            self._save_speeds(self.driver.measure_speeds(pumps))
            time.sleep(0.1)
            self.driver.led_idle()
            self._check()
            return
        started = []
        try:
            for i in pumps:
                self.driver.set_motor_direction(i, p.MOTOR_DIRECTION_FORWARD)
                self.driver.start(i)
                started.append(i)
                time.sleep(CLEAN_STAGGER)
            time.sleep(CLEAN_SECONDS)
        finally:
            for i in started:
                self.driver.stop(i)
                time.sleep(CLEAN_STAGGER)
        time.sleep(0.1)
        self.driver.led_idle()
        self._check()

    def _save_speeds(self, found: dict[int, dict[int, float]]) -> None:
        with self.sessions() as s:
            for i, new in sorted(found.items()):
                if not new:
                    log.warning("pump #%d: no speed measured while cleaning", i + 1)
                    continue
                d = self._dispenser(s, i + 1)
                stored = {int(duty): rate for duty, rate in json.loads(d.speeds).items()} if d.speeds else {}
                blended = dict(stored)
                for duty, rate in new.items():
                    if duty not in stored:
                        blended[duty] = rate
                        continue
                    if abs(rate - stored[duty]) > SPEED_JUMP * stored[duty]:
                        log.warning("pump #%d: speed at %d changed from %.1f to %.1f ticks/s", i + 1, duty,
                                    stored[duty], rate)
                    # part of the way from the stored value to the new one
                    blended[duty] = round(stored[duty] + SPEED_BLEND * (rate - stored[duty]), 1)
                d.speeds = json.dumps({str(duty): rate for duty, rate in sorted(blended.items(), reverse=True)})
                d.speeds_at = utcnow()
                log.info("pump #%d speed (ticks/s) measured while cleaning: %s; stored %s", i + 1,
                         ", ".join(f"{duty}: {rate}" for duty, rate in sorted(new.items(), reverse=True)), d.speeds)
            s.commit()

    def _check(self) -> None:
        """Read the levels (sensors on) and pick the resting state (old _state_check). A bot
        that needs a Reset goes back to saying so: this runs at the end of every action, also
        the ones allowed while it is broken, and must not make it READY again. (Its levels
        aren't read either: with a pump missing they would be saved against the wrong bottles.)"""
        if self._fault:
            self._set_state(*self._fault)
            return
        with self.sessions() as s:
            worst = Level.OK
            if options.get(s, "use_liquid_level_sensors"):
                worst = self._read_levels(s)
            s.commit()
            can_make = makeable_drinks(s, self.pumps)
        if not can_make:
            state, message = State.HARD_OUT, "nothing on the menu can be made"
        elif worst is Level.OUT:
            state, message = State.OUT, "a bottle is empty"
        elif worst is Level.LOW:
            state, message = State.LOW, "a bottle is running low"
        else:
            state, message = State.READY, ""
        if state is not State.READY:  # READY leaves the "drink done" pattern for its timer to end
            self.driver.led_idle()
        self._set_state(state, message)

    def _read_levels(self, s: Session) -> Level:
        if not self.driver.update_liquid_levels():
            raise DriverError("failed to update liquid levels")
        time.sleep(0.01)
        worst = Level.OK
        for i in self.driver.indexes():
            level = self.driver.get_liquid_level(i)
            if level < 0:
                raise DriverError(f"failed to read the liquid level of dispenser #{i + 1}")
            d = self._dispenser(s, i + 1)
            if level <= LIQUID_OUT_THRESHOLD:
                d.level = worst = Level.OUT
            elif level <= LIQUID_LOW_THRESHOLD:
                d.level = Level.LOW
                if worst is Level.OK:
                    worst = Level.LOW
            else:
                d.level = Level.OK
        return worst
