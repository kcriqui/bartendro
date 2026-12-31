import contextlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select

from bartendro import bot as bot_mod
from bartendro.bot import Bot, BusyError, CantPourError, State
from bartendro.db import open_db, options
from bartendro.db.importer import import_legacy
from bartendro.db.menu import makeable_drinks
from bartendro.db.models import Dispenser, Drink, Ingredient, PourLog, RecipeItem
from bartendro.hw import driver as driver_mod
from bartendro.hw import protocol as p
from bartendro.hw.driver import TICKS_PER_ML, Driver
from bartendro.hw.simulator import SimBus, SimDispenser

DEFAULT_DB = Path(__file__).parent.parent / "ui" / "bartendro.db.default"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1000.0)
    monkeypatch.setattr(bot_mod, "CLEAN_SECONDS", 0)
    monkeypatch.setattr(bot_mod, "CLEAN_STAGGER", 0)
    monkeypatch.setattr(bot_mod, "LED_DONE_SECONDS", 0.01)


@pytest.fixture
def sessions(tmp_path):
    Session = open_db(tmp_path / "bot.db")
    with Session() as s:
        import_legacy(DEFAULT_DB, s)  # 15 dispensers: #1 Vodka, #2 Kahlua, #3 Baileys, ...
    return Session


def make_bot(sessions, bus=None):
    bus = bus or SimBus.with_dispensers(15)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, sessions)
    b.events = []
    b.subscribe(b.events.append)
    b.start()
    return b, bus


def drink_id(sessions, name):
    with sessions() as s:
        return s.scalar(select(Drink.id).where(Drink.name == name))


def test_starts_ready(sessions):
    b, _ = make_bot(sessions)
    assert b.state is State.READY
    assert b.status() == {"state": "ready", "message": "", "busy": False, "dispensers": 15, "missing": [], "pouring": None}


def test_make_drink(sessions):
    b, bus = make_bot(sessions)
    plan = b.make_drink(drink_id(sessions, "Black Russian"))
    assert set(plan.pumps) == {1, 2} and plan.pumped_ml == pytest.approx(150)  # option drink_size
    for n, ml in plan.pumps.items():
        assert bus.ports[n - 1].poured_ticks == int(ml * TICKS_PER_ML)
    assert sum(x.poured_ticks for x in bus.ports.values()) == sum(int(ml * TICKS_PER_ML) for ml in plan.pumps.values())
    assert b.state is State.READY
    assert [e["type"] for e in b.events][-4:] == ["status", "pouring", "done", "status"]
    with sessions() as s:
        log = s.scalars(select(PourLog)).one()
        assert (log.drink_id, round(log.size_ml)) == (plan.drink_id, 150)


def test_size_strength_and_validation(sessions):
    b, _ = make_bot(sessions)
    d = drink_id(sessions, "Black Russian")  # vodka 2 parts? whatever the recipe: both alcohol
    assert b.plan_drink(d, size_ml=60).pumped_ml == pytest.approx(60)
    with pytest.raises(CantPourError, match="size"):
        b.plan_drink(d, size_ml=5000)
    with pytest.raises(CantPourError, match="-2 to 2"):
        b.plan_drink(d, strength=3)
    with pytest.raises(CantPourError, match="no drink"):
        b.plan_drink(9999)


def test_missing_ingredient(sessions):
    b, _ = make_bot(sessions)
    with sessions() as s:  # a drink that needs something no dispenser has
        tequila = s.scalar(select(Ingredient).where(Ingredient.name == "Tequila"))
        s.add(Drink(id=500, name="Tequila Shot", items=[RecipeItem(ingredient=tequila, parts=1)]))
        s.commit()
    with pytest.raises(CantPourError, match="no dispenser has Tequila"):
        b.make_drink(500)
    assert b.state is State.READY


def test_brand_on_dispenser_pours_generic_recipe(sessions):
    b, _bus = make_bot(sessions)
    with sessions() as s:
        vodka = s.get(Ingredient, 1)
        titos = Ingredient(name="Tito's", alcoholic=True, abv=40, generic=vodka)
        s.add(titos)
        s.flush()
        s.get(Dispenser, 1).ingredient = titos  # #1 now holds Tito's, recipes still say Vodka
        s.commit()
    plan = b.make_drink(drink_id(sessions, "Black Russian"))
    assert set(plan.pumps) == {1, 2}


def test_manual_ingredients_are_listed_not_pumped(sessions):
    b, _ = make_bot(sessions)
    with sessions() as s:
        mint = Ingredient(name="Mint", manual=True, on_hand=True)
        vodka = s.get(Ingredient, 1)
        s.add(Drink(id=501, name="Minty", items=[RecipeItem(ingredient=vodka, parts=3, position=0),
                                                 RecipeItem(ingredient=mint, parts=1, position=1)]))
        s.commit()
    plan = b.make_drink(501, size_ml=100)
    assert plan.pumps == pytest.approx({1: 75})
    assert [(h.ingredient, h.ml, h.text) for h in plan.after] == [("Mint", 25, "")]
    assert b.events[-2]["after"] == [["Mint", 25, ""]]


def test_hand_added_dashes_and_finish(sessions):
    b, _bus = make_bot(sessions)
    with sessions() as s:
        bitters = Ingredient(name="Angostura", manual=True)  # not on any dispenser
        absinthe = Ingredient(name="Absinthe", manual=True, on_hand=True)
        whiskey = s.scalar(select(Ingredient).where(Ingredient.name == "Whiskey"))  # dispenser #15
        s.add(Drink(id=502, name="Sazerac-ish", finish="Stir.", size_ml=45, items=[
            RecipeItem(ingredient=absinthe, parts=None, amount=1, unit="dash", step="before", position=0),
            RecipeItem(ingredient=whiskey, parts=45, position=1),
            RecipeItem(ingredient=bitters, parts=None, amount=2, unit="dash", position=2)]))
        s.commit()
    with pytest.raises(CantPourError, match="Angostura isn't on hand"):
        b.make_drink(502)
    with sessions() as s:
        s.scalar(select(Ingredient).where(Ingredient.name == "Angostura")).on_hand = True
        s.commit()
    plan = b.make_drink(502)
    assert plan.pumps == pytest.approx({15: 45})  # the dashes don't dilute the mix
    assert [(h.ingredient, h.text) for h in plan.before] == [("Absinthe", "1 dash")]
    assert [(h.ingredient, h.ml, h.text) for h in plan.after] == [("Angostura", None, "2 dashes")]
    done = b.events[-2]
    assert done["type"] == "done" and done["after"] == [["Angostura", None, "2 dashes"]]
    assert done["finish"] == "Stir."


def test_bitters_pumped_when_on_a_dispenser_else_by_hand(sessions):
    b, _bus = make_bot(sessions)
    with sessions() as s:
        bitters = Ingredient(name="Bitters", abv=45, alcoholic=True)  # not "never pumped"
        whiskey = s.scalar(select(Ingredient).where(Ingredient.name == "Whiskey"))  # dispenser #15
        s.add(Drink(id=503, name="Whiskey Bitters", size_ml=60, items=[
            RecipeItem(ingredient=whiskey, parts=60, position=0),
            RecipeItem(ingredient=bitters, parts=None, amount=2, unit="dash", position=1)]))
        s.commit()
    with pytest.raises(CantPourError, match="Bitters isn't on hand"):
        b.plan_drink(503)
    with sessions() as s:  # put the bitters on pump #14
        s.get(Dispenser, 14).ingredient_id = s.scalar(select(Ingredient.id).where(Ingredient.name == "Bitters"))
        s.commit()
    plan = b.plan_drink(503)
    assert plan.pumps == pytest.approx({15: 60, 14: 1.8}) and plan.after == []  # 2 dashes = 1.8 ml
    with sessions() as s:  # too little to pump accurately, and it's on hand: by hand instead
        options.set(s, "min_pump_ml", 2)
        s.scalar(select(Ingredient).where(Ingredient.name == "Bitters")).on_hand = True
        s.commit()
    plan = b.plan_drink(503)
    assert plan.pumps == pytest.approx({15: 60}) and [h.text for h in plan.after] == ["2 dashes"]


def test_pumped_rinse_pours_in_two_stages(sessions):
    b, bus = make_bot(sessions)
    with sessions() as s:
        absinthe = Ingredient(name="Absinthe", abv=60, alcoholic=True)
        ice = Ingredient(name="Ice", manual=True, on_hand=True)
        whiskey = s.scalar(select(Ingredient).where(Ingredient.name == "Whiskey"))
        s.add(Drink(id=504, name="Rinsed", size_ml=60, instructions="Swirl and discard.", items=[
            RecipeItem(ingredient=absinthe, parts=None, amount=1, unit="dash", step="before", position=0),
            RecipeItem(ingredient=ice, parts=None, amount=1, unit="fill", step="before", position=1),
            RecipeItem(ingredient=whiskey, parts=60, position=2)]))
        s.flush()
        s.get(Dispenser, 13).ingredient = absinthe
        s.commit()
    plan = b.plan_drink(504)
    assert plan.pre_pumps == pytest.approx({13: 0.9}) and plan.pumps == pytest.approx({15: 60})
    assert [h.ingredient for h in plan.before] == ["Ice"]
    b.make_drink(504, background=True)
    for _ in range(500):
        if any(e["type"] == "stage_done" for e in b.events):
            break
        threading.Event().wait(0.01)
    stage = next(e for e in b.events if e["type"] == "stage_done")
    assert stage["instructions"] == "Swirl and discard." and stage["before"][0][0] == "Ice"
    assert bus.ports[12].poured_ticks > 0 and bus.ports[14].poured_ticks == 0  # rinse only, so far
    assert b.status()["busy"]
    b.continue_pour()
    for _ in range(500):
        if not b.status()["busy"]:
            break
        threading.Event().wait(0.01)
    assert bus.ports[14].poured_ticks == int(60 * TICKS_PER_ML)
    assert b.events[-2]["type"] == "done"
    # cancelling between the stages pours nothing more
    b.make_drink(504, background=True)
    for _ in range(500):
        if b._waiting:
            break
        threading.Event().wait(0.01)
    b.continue_pour(cancel=True)
    for _ in range(500):
        if not b.status()["busy"]:
            break
        threading.Event().wait(0.01)
    assert bus.ports[14].poured_ticks == int(60 * TICKS_PER_ML)
    assert any(e["type"] == "cancelled" for e in b.events)
    with pytest.raises(CantPourError, match="nothing is waiting"):
        b.continue_pour()


def test_busy(sessions, monkeypatch):
    b, _ = make_bot(sessions)
    gate = threading.Event()
    release = threading.Event()
    real = b.driver.pour_ml

    def slow_pour(*a, **kw):
        gate.set()
        release.wait(5)
        return real(*a, **kw)
    monkeypatch.setattr(b.driver, "pour_ml", slow_pour)
    d = drink_id(sessions, "Black Russian")
    b.make_drink(d, background=True)
    assert gate.wait(5)
    assert b.status()["busy"] and b.state is State.POURING and b.status()["pouring"] == "Black Russian"
    with pytest.raises(BusyError):
        b.make_drink(d)
    with pytest.raises(BusyError):
        b.clean()
    release.set()
    for _ in range(500):
        if not b.status()["busy"]:
            break
        threading.Event().wait(0.01)
    assert b.state is State.READY and not b.status()["busy"]


def test_status_while_a_pour_ends(sessions, monkeypatch):
    # status() is called from the web threads; the pour's thread clears `current` at any moment.
    # It used to look at `current` twice: there, then gone, was an AttributeError (a 500).
    b, _ = make_bot(sessions)
    reads = iter([SimpleNamespace(name="Margarita"), None])
    monkeypatch.setattr(Bot, "current", property(lambda self: next(reads), lambda self, plan: None),
                        raising=False)
    assert b.status()["pouring"] == "Margarita"


def test_stalled_pump_needs_reset(sessions):
    b, bus = make_bot(sessions)
    bus.ports[1].over_current = True
    d = drink_id(sessions, "Black Russian")
    b.make_drink(d)
    assert b.state is State.CURRENT_SENSE and "stalled" in b.message
    with pytest.raises(CantPourError, match="reset"):
        b.make_drink(d)
    bus.ports[1].over_current = False
    b.reset()
    assert b.state is State.READY
    b.make_drink(d)
    assert b.state is State.READY


def test_hardware_error_becomes_error_state(sessions, monkeypatch):
    b, _ = make_bot(sessions)
    monkeypatch.setattr(b.driver, "dispense_ticks", lambda *a, **kw: False)
    b.make_drink(drink_id(sessions, "Black Russian"))
    assert b.state is State.ERROR and "failed" in b.message
    assert not b.status()["busy"]


def test_liquid_levels(sessions):
    with sessions() as s:
        options.set(s, "use_liquid_level_sensors", True)
        s.commit()
    bus = SimBus({i: SimDispenser(i + 1, level=200) for i in range(15)})
    bus.ports[1].level = 100   # Kahlua low
    b, _ = make_bot(sessions, bus)
    assert b.state is State.LOW
    bus.ports[0].level = 50    # Vodka out
    b.check_levels()
    assert b.state is State.OUT
    with sessions() as s:
        assert s.get(Dispenser, 1).level.value == "out"
    with pytest.raises(CantPourError, match="Vodka is out"):
        b.make_drink(drink_id(sessions, "Black Russian"))
    with pytest.raises(CantPourError, match="is out"):
        b.shot(1)
    for d in bus.ports.values():
        d.level = 10
    b.check_levels()
    assert b.state is State.HARD_OUT


def test_read_levels_changes_nothing_and_skips_a_silent_pump(sessions, caplog):
    # the level test page: works with the sensors option off, whatever the bot's state
    bus = SimBus({i: SimDispenser(i + 1, level=60 + i) for i in range(15)})
    b, _ = make_bot(sessions, bus)
    events = []
    b.subscribe(events.append)
    assert b.read_levels() == {n: 59 + n for n in range(1, 16)}
    bus.ports[3].level = 300
    b._fail(State.ERROR, "broken")
    events.clear()
    caplog.clear()
    del bus.ports[6]  # stops answering
    levels = b.read_levels()
    assert levels[4] == 300 and levels[7] is None and levels[8] == 67
    assert b.state is State.ERROR and not events and not b.status()["busy"]
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]
    with sessions() as s:
        assert s.get(Dispenser, 1).level.value == "unknown"


def test_a_guest_can_order_while_the_levels_are_watched(sessions):
    b, _bus = make_bot(sessions)
    stop = threading.Event()
    scans = []

    def watch():
        while not stop.is_set():
            with contextlib.suppress(BusyError):  # a drink is pouring
                scans.append(b.read_levels())
    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        for _ in range(10):
            b.make_drink(drink_id(sessions, "Black Russian"))  # raises BusyError if it can't get in
    finally:
        stop.set()
        watcher.join()
    assert b.state is State.READY and scans
    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(PourLog)) == 10


def test_shot_and_test_dispense(sessions):
    b, bus = make_bot(sessions)
    plan = b.shot(3)
    assert plan.name == "Baileys" and bus.ports[2].poured_ticks == int(30 * TICKS_PER_ML)
    b.test_dispense(4, 10)
    assert bus.ports[3].poured_ticks == int(10 * TICKS_PER_ML)
    with sessions() as s:
        logs = s.scalars(select(PourLog)).all()
        assert [(l.ingredient_id, l.size_ml) for l in logs] == [(plan_ing(s, 3), 30)]  # test not logged
    with pytest.raises(CantPourError, match="no dispenser #16"):
        b.shot(16)


def plan_ing(s, number):
    return s.get(Dispenser, number).ingredient_id


def test_calibration_per_dispenser(sessions):
    b, bus = make_bot(sessions)
    with sessions() as s:
        s.get(Dispenser, 3).ticks_per_ml = 3.0
        s.commit()
    b.shot(3, 20)
    assert bus.ports[2].poured_ticks == 60


def test_run_pump_and_clean(sessions, monkeypatch):
    b, bus = make_bot(sessions)
    b.run_pump(5, 1, reverse=True)
    assert bus.ports[4].direction == p.MOTOR_DIRECTION_FORWARD  # set back after running in reverse
    started = []
    real_measure = b.driver.measure_speeds
    monkeypatch.setattr(b.driver, "measure_speeds", lambda pumps: started.extend(pumps) or real_measure(pumps))
    b.clean("left")
    assert started == bot_mod.CLEAN_LEFT
    assert not any(x.dispensing for x in bus.ports.values())
    assert b.state is State.READY


def test_small_bot_cleans_all_pumps(sessions, monkeypatch):
    bus = SimBus.with_dispensers(3)
    b, _ = make_bot(sessions, bus)
    started = []
    real_measure = b.driver.measure_speeds
    monkeypatch.setattr(b.driver, "measure_speeds", lambda pumps: started.extend(pumps) or real_measure(pumps))
    b.clean("left")  # no left/right on a 3-pump bot
    assert started == [0, 1, 2]
    assert b.dispenser_count == 3
    with pytest.raises(CantPourError, match="no dispenser #4"):
        b.shot(4)


def test_clean_one_pump(sessions, monkeypatch):
    b, bus = make_bot(sessions)
    started = []
    real_measure = b.driver.measure_speeds
    monkeypatch.setattr(b.driver, "measure_speeds", lambda pumps: started.extend(pumps) or real_measure(pumps))
    b.clean_pump(7)
    assert started == [6]
    assert not any(x.dispensing for x in bus.ports.values())
    assert b.state is State.READY
    with pytest.raises(CantPourError, match="no dispenser #16"):
        b.clean_pump(16)


def test_cleaning_measures_and_stores_pump_speeds(sessions, monkeypatch):
    b, _bus = make_bot(sessions)
    runs = iter([{6: {255: 20.0, 128: 8.0}}, {6: {255: 30.0, 128: 8.4}}])
    monkeypatch.setattr(b.driver, "measure_speeds", lambda pumps: next(runs))
    b.clean_pump(7)
    with sessions() as s:
        d = s.get(Dispenser, 7)
        assert json.loads(d.speeds) == {"255": 20.0, "128": 8.0} and d.speeds_at is not None
    b.clean_pump(7)
    with sessions() as s:
        assert json.loads(s.get(Dispenser, 7).speeds) == {"255": 25.0, "128": 8.2}  # blended
    sent = {}
    monkeypatch.setattr(b.driver, "pour_ml", lambda amounts, **kw: sent.update(kw))
    with sessions() as s:
        s.get(Dispenser, 7).ingredient_id = s.scalar(select(Ingredient.id).where(~Ingredient.manual))
        s.commit()
    b.shot(7)
    assert sent["rates"] == {6: {"255": 25.0, "128": 8.2}}


def test_cleaning_without_calibration_runs_at_full_speed(sessions, monkeypatch):
    b, _bus = make_bot(sessions)
    with sessions() as s:
        options.set(s, "calibrate_when_cleaning", False)
        s.commit()
    monkeypatch.setattr(b.driver, "measure_speeds", lambda pumps: pytest.fail("measured"))
    started = []
    real_start = b.driver.start
    monkeypatch.setattr(b.driver, "start", lambda i: started.append(i) or real_start(i))
    b.clean_pump(7)
    assert started == [6]


def test_v2_pumps_dont_run_backwards(sessions):
    bus = SimBus({0: SimDispenser(1), 1: SimDispenser(2, version=2)})
    b, _bus = make_bot(sessions, bus)
    assert b.versions() == {1: 3, 2: 2} and not b.reverses(2)
    with pytest.raises(CantPourError, match="can't run backwards"):
        b.run_pump(2, 1000, reverse=True)
    b.run_pump(2, 100)  # forwards is fine
    b.run_pump(1, 100, reverse=True)
    with sessions() as s:
        for n in (1, 2):
            s.get(Dispenser, n) or s.add(Dispenser(number=n))
        s.flush()
        ing = s.scalar(select(Ingredient.id).where(~Ingredient.manual))
        for n in (1, 2):
            s.get(Dispenser, n).ingredient_id = ing
        s.commit()
    reversed_ = []
    real = b.driver.set_motor_direction
    b.driver.set_motor_direction = lambda i, d: (reversed_.append(i) if d == p.MOTOR_DIRECTION_BACKWARD else None) or real(i, d)
    b.run_pumps(None, 100, reverse=True)  # empty all lines: skips the v2 pump
    assert reversed_ == [0]


def make_15_pump_bot(sessions, bus):
    """A bot whose config says it has a pump on every router port."""
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, sessions, expected_dispensers=15)
    b.start()
    return b


def calibrated_bot(sessions, bus):
    """15 pumps, seen once; #1-#14 calibrated at 3.01-3.14, #15 not."""
    b = make_15_pump_bot(sessions, bus)
    with sessions() as s:
        for n in range(1, 15):
            d = s.get(Dispenser, n)
            d.ticks_per_ml, d.speeds = 3 + n / 100, f'{{"255": {n}}}'
        s.commit()
    return b


def saved(sessions, n):
    with sessions() as s:
        d = s.get(Dispenser, n)
        return d.pump_id, d.ticks_per_ml, d.speeds, d.replaced


def test_a_replaced_pump_gets_the_others_average_and_says_so_until_calibrated(sessions, caplog):
    # It used to pour with the old pump's calibration, and nothing said so (2026-12-30).
    bus = SimBus.with_dispensers(15)
    calibrated_bot(sessions, bus)
    with sessions() as s:
        bottle = s.get(Dispenser, 5).ingredient_id
    old = bus.ports[4].id
    bus.ports[4] = SimDispenser(0x77)
    make_15_pump_bot(sessions, bus)
    average = round(sum(3 + n / 100 for n in range(1, 15) if n != 5) / 13, 2)
    assert saved(sessions, 5) == (0x77, average, None, True)
    assert f"pump #5 was replaced: id 77, was {old:02X} (calibration 3.05" in caplog.text  # to put it back by hand
    assert saved(sessions, 4) == (bus.ports[3].id, 3.04, '{"255": 4}', False)
    with sessions() as s:
        assert s.get(Dispenser, 5).ingredient_id == bottle
        s.get(Dispenser, 5).ticks_per_ml = 3.33
        s.commit()
    make_15_pump_bot(sessions, bus)  # the same pumps again: nothing to do
    assert saved(sessions, 5) == (0x77, 3.33, None, True)


def test_a_reset_notices_a_replaced_pump_too(sessions):
    bus = SimBus.with_dispensers(15)
    b = calibrated_bot(sessions, bus)
    bus.ports[4] = SimDispenser(0x77)
    b.reset()
    assert b.state is not State.ERROR and saved(sessions, 5)[0] == 0x77 and saved(sessions, 5)[3]


def test_two_pumps_that_changed_places_keep_their_own_calibration(sessions):
    bus = SimBus.with_dispensers(15)
    calibrated_bot(sessions, bus)
    ids = bus.ports[8].id, bus.ports[9].id
    bus.ports[8], bus.ports[9] = SimDispenser(ids[1]), SimDispenser(ids[0])
    make_15_pump_bot(sessions, bus)
    assert saved(sessions, 9) == (ids[1], 3.10, '{"255": 10}', False)
    assert saved(sessions, 10) == (ids[0], 3.09, '{"255": 9}', False)


def test_a_missing_pump_or_simulated_ones_dont_look_like_replaced_pumps(sessions):
    bus = SimBus.with_dispensers(15)
    calibrated_bot(sessions, bus)
    before = [saved(sessions, n) for n in range(1, 16)]
    pump3 = bus.ports.pop(2)
    make_15_pump_bot(sessions, bus)
    assert [saved(sessions, n) for n in range(1, 16)] == before
    bus.ports[2] = pump3
    make_15_pump_bot(sessions, bus)
    assert [saved(sessions, n) for n in range(1, 16)] == before
    bus.ports.pop(2)
    for expected, note in ((None, True), (15, False)):  # numbered in the order found; simulated
        driver = Driver(bus.serial, bus.router)
        driver.discover()
        Bot(driver, sessions, expected_dispensers=expected, note_replaced=note).start()
        assert [saved(sessions, n) for n in range(1, 16)] == before


def test_a_replaced_pump_on_a_bot_nobody_calibrated_needs_no_calibration(sessions):
    bus = SimBus.with_dispensers(15)
    make_15_pump_bot(sessions, bus)
    bus.ports[4] = SimDispenser(0x77)
    make_15_pump_bot(sessions, bus)
    assert saved(sessions, 5) == (0x77, None, None, False)


def test_a_missing_pump_is_left_out_and_the_others_keep_their_bottles(sessions):
    # A broken pump mustn't end the party, nor give #4's bottle to the drinks with #3's.
    bus = SimBus.with_dispensers(15)
    pump3 = bus.ports.pop(2)
    b = make_15_pump_bot(sessions, bus)
    assert b.state is State.READY
    assert b.missing == [3] and b.pumps == [n for n in range(1, 16) if n != 3] and b.dispenser_count == 15
    assert b.status()["missing"] == [3] and b.status()["dispensers"] == 14
    assert "Pump #3 is not answering" in b.missing_text()

    plan = b.make_drink(drink_id(sessions, "Black Russian"))  # Vodka + Kahlua: #1 and #2
    assert {port + 1 for port, x in bus.ports.items() if x.poured_ticks} == set(plan.pumps) == {1, 2}
    b.shot(15, 30)  # after the gap: still the pump on the last port
    assert bus.ports[14].poured_ticks == int(30 * TICKS_PER_ML) and b.state is State.READY

    with sessions() as s:  # whatever needs #3 is off the menu, and asking for it anyway is refused
        off = {d.name for d in makeable_drinks(s)} - {d.name for d in makeable_drinks(s, b.pumps)}
    assert off
    with pytest.raises(CantPourError):
        b.make_drink(drink_id(sessions, min(off)))
    for action in (b.shot, b.test_dispense, b.clean_pump, lambda n: b.run_pump(n, 100)):
        with pytest.raises(CantPourError, match="pump #3 isn't answering"):
            action(3)

    bus.ports[2] = pump3
    b.reset()
    assert b.state is State.READY and b.missing == [] and b.missing_text() == ""


def test_cleaning_priming_and_levels_skip_a_missing_pump(sessions, monkeypatch):
    bus = SimBus.with_dispensers(15)
    del bus.ports[4]
    b = make_15_pump_bot(sessions, bus)
    cleaned, primed = [], []
    monkeypatch.setattr(b.driver, "measure_speeds", lambda pumps: cleaned.append(pumps) or {})
    monkeypatch.setattr(b.driver, "dispense_time", lambda i, ms: primed.append(i) or True)
    for which in ("all", "left", "right"):
        b.clean(which)
    assert cleaned == [[i for i in range(15) if i != 4], [5, 6, 7, 8, 9, 10], [0, 1, 2, 3, 11, 12, 13, 14]]
    b.run_pumps(None, 10)
    assert primed == [i for i in range(15) if i != 4]
    with sessions() as s:
        options.set(s, "use_liquid_level_sensors", True)
        s.commit()
    b.check_levels()
    assert b.state is not State.ERROR
    assert b.shutdown()


@pytest.mark.parametrize("started", [False, True])
def test_a_pump_that_dies_while_pouring_is_left_out_after_a_reset(sessions, monkeypatch, started):
    # It used to say "Pouring..." for two minutes, until the pour's time ran out.
    monkeypatch.setattr(driver_mod, "STATUS_SILENCE_GIVE_UP", 0.3)
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    bus = SimBus.with_dispensers(15)
    b = make_15_pump_bot(sessions, bus)
    if started:  # it dies once its burst has begun
        real = b.driver.dispense_ticks

        def dies(i, *args):
            ok = real(i, *args)
            if i == 1:
                del bus.ports[1]
            return ok
        monkeypatch.setattr(b.driver, "dispense_ticks", dies)
    else:
        del bus.ports[1]
    t0 = time.monotonic()
    plan = b.make_drink(drink_id(sessions, "Black Russian"))  # #2 is the Kahlua
    assert b.state is State.ERROR and time.monotonic() - t0 < 20
    assert ("pump #2 stopped answering" if started else "dispenser #2 failed") in b.message
    assert bus.ports[0].poured_ticks == int(plan.pumps[1] * TICKS_PER_ML)  # #1 finished its count
    b.reset()
    assert b.state is State.READY and b.missing == [2]
    b.shot(3, 30)
    assert bus.ports[2].poured_ticks == int(30 * TICKS_PER_ML)


def test_the_same_missing_pump_is_looked_for_twice_only_once(sessions, monkeypatch):
    bus = SimBus.with_dispensers(15)
    del bus.ports[4]
    b = make_15_pump_bot(sessions, bus)
    looked = []
    real = b.driver.discover
    monkeypatch.setattr(b.driver, "discover", lambda: looked.append(1) or real())
    b.reset()
    assert len(looked) == 1
    del bus.ports[7]
    b.reset()
    assert len(looked) == 3 and b.missing == [5, 8]


def test_a_missing_pump_means_no_pours_when_jacks_are_left_empty(sessions):
    # 14 pumps on a 15-port router: nothing says which one is missing.
    bus = SimBus.with_dispensers(13)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, sessions, expected_dispensers=14)
    b.start()
    assert b.state is State.ERROR and "found 13 of 14 pumps" in b.message and "Reset" in b.message
    with pytest.raises(CantPourError, match="reset"):
        b.make_drink(drink_id(sessions, "Black Russian"))
    b = Bot(driver, sessions)  # no [hardware] dispensers in the config: whatever is found
    b.start()
    assert b.state is not State.ERROR


def test_no_pumps_at_all_is_an_error(sessions):
    b = make_15_pump_bot(sessions, SimBus({}))
    assert b.state is State.ERROR and "found 0 of 15 pumps" in b.message


def test_an_unplugged_pump_whose_jack_echoes_is_left_out(sessions):
    # The first real 15-pump bot (2026-12-30): with #5 unplugged its jack echoed the id query,
    # passed for a dispenser, and the count came out right.
    class EmptyJack:
        def hear(self, data):
            return data

        def reset_line(self):
            pass

    b = make_15_pump_bot(sessions, SimBus({port: EmptyJack() if port == 4 else SimDispenser(port + 20)
                                          for port in range(15)}))
    assert b.state is State.READY and b.missing == [5]


def test_two_pumps_with_the_same_id_are_both_left_out(sessions):
    b = make_15_pump_bot(sessions, SimBus({port: SimDispenser(7 if port in (4, 9) else port + 20)
                                          for port in range(15)}))
    assert b.state is State.READY and b.missing == [5, 10]
    assert "Pumps #5, #10 have the same id (7)" in b.missing_text()


def test_a_pump_stopped_part_way_needs_the_power_cycled(sessions):
    b, bus = make_bot(sessions)
    bus.ports[1].hear(p.encode(p.body16(2, p.TICK_SPEED_DISPENSE, 400, 255)))  # e.g. the app was killed
    bus.ports[1].hear(p.encode(p.body8(2, p.SET_MOTOR_SPEED, 0)))              # mid-pour, then stopped it
    b.reset()
    assert b.state is State.ERROR and "pump #2 was stopped part-way" in b.message
    assert "switched off and on" in b.message
    with pytest.raises(CantPourError, match="reset"):
        b.make_drink(drink_id(sessions, "Black Russian"))
    b.reset()
    assert b.state is State.ERROR  # Reset alone doesn't help
    for x in bus.ports.values():
        x.power_cycle()
    b.reset()
    assert b.state is State.READY


def test_only_a_reset_clears_an_error(sessions, monkeypatch):
    # Cleaning, running a pump, a test pour and a level check are allowed on a bot that needs a
    # reset. They used to end in READY, and the next drink came from the wrong bottles.
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    b, bus = make_bot(sessions)
    b.expected_dispensers = 14  # not one per port, so a wrong number is an error
    unplugged = bus.ports.pop(14)
    bus.ports.pop(13)
    b.reset()
    assert b.state is State.ERROR
    message = b.message
    for action in (b.check_levels, lambda: b.clean_pump(5), lambda: b.run_pumps([1], 50),
                   lambda: b.test_dispense(1), b.clean):
        action()
        assert (b.state, b.message) == (State.ERROR, message)
    with pytest.raises(CantPourError, match="reset"):
        b.make_drink(drink_id(sessions, "Black Russian"))
    bus.ports[14] = unplugged
    b.reset()
    assert b.state is State.READY and b.message == ""
    b.check_levels()
    assert b.state is State.READY


def test_a_stall_stays_until_a_reset(sessions):
    b, bus = make_bot(sessions)
    bus.ports[1].over_current = True
    b.make_drink(drink_id(sessions, "Black Russian"))
    assert b.state is State.CURRENT_SENSE
    bus.ports[1].over_current = False
    b.check_levels()  # what saving a bottle in Admin does
    assert b.state is State.CURRENT_SENSE and "stalled" in b.message
    b.reset()
    assert b.state is State.READY


def test_after_a_stall_the_next_drink_is_right(sessions, monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    b, bus = make_bot(sessions)
    d = drink_id(sessions, "Black Russian")
    bus.ports[1].jammed = True
    plan = b.make_drink(d)
    assert b.state is State.CURRENT_SENSE
    assert bus.ports[0].poured_ticks == int(plan.pumps[1] * TICKS_PER_ML)  # #1 finished its count
    bus.ports[1].jammed = False
    b.reset()
    assert b.state is State.READY
    before = bus.ports[0].poured_ticks
    b.make_drink(d)
    assert b.state is State.READY
    assert bus.ports[0].poured_ticks - before == int(plan.pumps[1] * TICKS_PER_ML)
    assert bus.ports[1].poured_ticks == int(plan.pumps[2] * TICKS_PER_ML)


def test_start_up_stops_a_pump_left_running_and_waits_for_one_on_a_count(sessions, monkeypatch):
    # what a copy of the service that was killed can leave behind (real dispensers aren't reset
    # at start-up when they still answer)
    monkeypatch.setattr(SimBus, "time_scale", 50.0)
    bus = SimBus.with_dispensers(15)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    driver.start(3)                 # old-style cleaning: runs until told to stop
    driver.dispense_ticks(5, 200)   # mid-pour: ends by itself
    b = Bot(driver, sessions)
    b.start()
    assert b.state is State.READY
    assert not any(x.turning for x in bus.ports.values())
    assert bus.ports[5].poured_ticks == 200 and driver.stuck() == []


def test_start_up_reports_a_pump_that_stays_stuck(sessions, monkeypatch):
    monkeypatch.setattr(bot_mod, "START_WAIT", 0.2)
    bus = SimBus.with_dispensers(15)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    driver.dispense_ticks(5, 400)
    driver.stop(5)
    b = Bot(driver, sessions)
    b.start()
    assert b.state is State.ERROR and "pump #6 was stopped part-way" in b.message


def test_shutdown_waits_for_the_pour_then_nothing_new_starts(sessions, monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    b, bus = make_bot(sessions)
    d = drink_id(sessions, "Black Russian")
    plan = b.make_drink(d, background=True)
    assert b.shutdown(wait=10)
    for n, ml in plan.pumps.items():  # the drink was finished, and logged
        assert bus.ports[n - 1].poured_ticks == int(ml * TICKS_PER_ML)
    with sessions() as s:
        assert len(s.scalars(select(PourLog)).all()) == 1
    with pytest.raises(BusyError):
        b.make_drink(d)
    with pytest.raises(BusyError):
        b.reset()


def test_the_leds_stand_still_when_the_app_stops_and_fade_again_when_it_starts(sessions, monkeypatch):
    # The router's LED clock runs without the Pi: they used to go on fading after a shut down (2026-12-30).
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    b, bus = make_bot(sessions)
    assert b.shutdown(wait=1)
    assert {x.led for x in bus.ports.values()} == {"dispense"} and not bus.sync_on  # stopped at blue
    again = Bot(b.driver, sessions)  # no discovery: the dispensers still answer, as after an update
    again.start()
    assert again.state is not State.ERROR
    assert {x.led for x in bus.ports.values()} == {"idle"} and bus.sync_on


def test_shutdown_stops_a_pump_running_without_a_count_but_not_one_mid_pour(sessions, monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 20.0)
    b, bus = make_bot(sessions)
    b.driver.start(3)
    assert bus.ports[3].turning
    assert b.shutdown(wait=1) and not bus.ports[3].turning

    b, bus = make_bot(sessions)
    b.make_drink(drink_id(sessions, "Black Russian"), background=True)
    assert b.shutdown(wait=0.05) is False  # still pouring: left alone, the counts end by themselves
    assert any(x.turning for x in bus.ports.values())
    for _ in range(1000):
        if not any(x.turning for x in bus.ports.values()):
            break
        threading.Event().wait(0.01)
    assert b.driver.stuck() == []


# ------------------------------------------------------------------ speed (Pi 3B+)


def test_a_pour_is_planned_from_the_database_in_a_few_reads(sessions):
    """Planning read the database 63 times (0.12 s on a Pi 3B+). It still reads it afresh for
    every pour - a pour never goes by something remembered - but each thing once."""
    b, _ = make_bot(sessions)
    d = drink_id(sessions, "Black Russian")
    reads = [0]
    event.listen(sessions.kw["bind"], "before_cursor_execute",
                 lambda _conn, _cursor, statement, *_: reads.__setitem__(0, reads[0] + ("SELECT" in statement)))
    assert set(b.plan_drink(d).pumps) == {1, 2}
    assert 0 < reads[0] <= 5
    with sessions() as s:  # the vodka moves to pump 15
        one, fifteen = s.get(Dispenser, 1), s.get(Dispenser, 15)
        one.ingredient_id, fifteen.ingredient_id = fifteen.ingredient_id, one.ingredient_id
        s.commit()
    assert set(b.plan_drink(d).pumps) == {2, 15}


def test_the_pour_log_does_not_count_as_a_change(sessions):
    """Bot.changes tells the web app when to read its drink lists again: not after every drink."""
    b, _ = make_bot(sessions)
    before = b.changes.version()
    b.make_drink(drink_id(sessions, "Black Russian"))
    b.shot(3)
    with sessions() as s:
        assert [(row.drink_id is None, row.ingredient_id is None) for row in s.scalars(select(PourLog))] == \
            [(False, True), (True, False)]
    assert b.changes.version() == before
    with sessions() as s:
        s.get(Dispenser, 3).ingredient_id = None
        s.commit()
    assert b.changes.version() != before

