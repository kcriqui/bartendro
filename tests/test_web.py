import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape
from sqlalchemy import event, select

from bartendro import bot as bot_mod
from bartendro.bot import Bot, State
from bartendro.db import open_db, options
from bartendro.db.importer import import_legacy
from bartendro.db.menu import _best_bottles
from bartendro.db.models import Dispenser, Drink, Ingredient, Party, PartyDrink, PourLog, RecipeItem
from bartendro.hw.driver import TICKS_PER_ML, Driver
from bartendro.hw.simulator import SimBus, SimDispenser
from bartendro.web import create_app

DEFAULT_DB = Path(__file__).parent.parent / "ui" / "bartendro.db.default"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1000.0)
    monkeypatch.setattr(bot_mod, "CLEAN_SECONDS", 0)
    monkeypatch.setattr(bot_mod, "CLEAN_STAGGER", 0)
    monkeypatch.setattr(bot_mod, "LED_DONE_SECONDS", 0.01)


@pytest.fixture
def env(tmp_path):
    sessions = open_db(tmp_path / "web.db")
    with sessions() as s:
        import_legacy(DEFAULT_DB, s)
    bus = SimBus.with_dispensers(15)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, sessions)
    b.start()
    with TestClient(create_app(b, "Testbot")) as client:
        yield client, b, bus, sessions


def wait_idle(b, timeout=5):
    end = time.monotonic() + timeout
    while b.status()["busy"] and time.monotonic() < end:
        time.sleep(0.01)
    assert not b.status()["busy"]


def black_russian(sessions):
    with sessions() as s:
        return s.scalar(select(Drink.id).where(Drink.name == "Black Russian"))


def count_reads(sessions) -> list[int]:
    """[n]: goes up with every SELECT on the database; set [0] = 0 before what is to be counted."""
    count = [0]
    event.listen(sessions.kw["bind"], "before_cursor_execute",
                 lambda _conn, _cursor, statement, *_: count.__setitem__(0, count[0] + ("SELECT" in statement)))
    return count


def sent_with_the_page(page: str) -> dict:
    """The first amounts a drink page carries, for its script."""
    return json.loads(re.search(r"Bartendro\.drinkPage\((.*)\);</script>", page).group(1))


def test_pages_render(env):
    client, _b, _, sessions = env
    d = black_russian(sessions)
    for url in ["/", "/menu/all", "/menu/vodka", f"/drink/{d}", "/shots", "/admin", "/admin/drinks",
                f"/admin/drink/{d}",
                "/admin/drink/new", "/admin/ingredients", "/admin/ingredient/1", "/admin/ingredient/new",
                "/admin/options", "/admin/log", "/static/app.js", "/static/style.css"]:
        r = client.get(url)
        assert r.status_code == 200, url
    menu = client.get("/").text
    assert "Testbot" in menu and "Our Favorites" in menu and "Cocktail Categories" in menu
    assert '/menu/vodka' in menu and '/menu/all' in menu
    everything = client.get("/menu/all").text
    assert "Black Russian" in everything
    assert "Tequila Sunrise" not in everything  # no tequila on the dispensers
    vodka = client.get("/menu/vodka").text
    assert "Black Russian" in vodka and "Amaretto Sour" not in vodka
    assert client.get("/menu/no-such-section", follow_redirects=False).status_code == 303
    assert 'class="on"' in client.get("/admin/drinks").text  # tab highlighted


def test_classic_recipes_and_plan(env):
    client, _b, _, sessions = env
    r = client.post("/admin/recipes/load", follow_redirects=False)
    assert r.status_code == 303 and "loaded=" in r.headers["location"]
    assert "Added" in client.get(r.headers["location"]).text
    with sessions() as s:
        godmother = s.scalar(select(Drink).where(Drink.name == "Godmother"))
        assert godmother.source == "classics"
    page = client.get(f"/drink/{godmother.id}").text
    assert "old fashioned glass" in page
    plan = client.get(f"/api/drink/{godmother.id}/plan").json()
    assert plan["before"] == [{"ingredient": "Ice", "ml": None, "text": "fill the glass with"}]
    plan = client.get(f"/api/drink/{godmother.id}/plan").json()  # Vodka #1, Amaretto #11
    assert {p["dispenser"] for p in plan["pumps"]} == {1, 11}
    assert "One step away" in client.get("/admin").text
    plan_page = client.get("/admin/plan?pumps=3").text
    assert "With <b>" in plan_page


def test_make_drink_api_and_websocket(env):
    client, b, bus, sessions = env
    d = black_russian(sessions)
    plan = client.get(f"/api/drink/{d}/plan", params={"size_ml": 120, "strength": 1}).json()
    assert plan["name"] == "Black Russian" and {p["dispenser"] for p in plan["pumps"]} == {1, 2}
    assert sum(p["ml"] for p in plan["pumps"]) == pytest.approx(120, abs=0.2)

    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["state"] == "ready"
        r = client.post(f"/api/drink/{d}/make", json={"size_ml": 120})
        assert r.status_code == 202 and r.json()["pouring"] == "Black Russian"
        types = []
        while "done" not in types or types[-1] != "status":
            types.append(ws.receive_json()["type"])
        assert types[:2] == ["status", "pouring"]
    wait_idle(b)
    assert bus.ports[0].poured_ticks > 0 and bus.ports[1].poured_ticks > 0


def test_api_errors(env):
    client, b, _, sessions = env
    assert client.post("/api/drink/9999/make", json={}).status_code == 400
    r = client.post(f"/api/drink/{black_russian(sessions)}/make", json={"strength": 5})
    assert r.status_code == 400 and "strength" in r.json()["error"]
    assert client.post("/api/shot/99").status_code == 400
    b._lock.acquire()  # something else is pouring
    try:
        r = client.post("/api/shot/1")
        assert r.status_code == 409 and "busy" in r.json()["error"]
    finally:
        b._lock.release()


def test_shot_test_run_clean_reset(env):
    client, b, bus, _ = env
    assert client.post("/api/shot/3").status_code == 202
    wait_idle(b)
    assert bus.ports[2].poured_ticks > 0
    assert client.post("/api/dispenser/4/test").status_code == 202
    wait_idle(b)
    assert client.post("/api/dispenser/5/run", json={"ms": 1, "reverse": True}).status_code == 202
    wait_idle(b)
    assert client.post("/api/clean", json={"which": "right"}).status_code == 202
    wait_idle(b)
    assert client.post("/api/dispenser/6/clean").status_code == 202
    wait_idle(b)
    page = client.get("/admin").text  # the dispensers page
    assert 'data-post="/api/dispenser/6/clean"' in page and "cleaning solution" in page
    assert client.post("/api/check-levels").status_code == 202
    wait_idle(b)
    assert client.post("/api/reset").json()["state"] == "ready"


def test_level_test_page(env, caplog):
    client, b, bus, _ = env
    page = client.get("/admin/levels").text
    assert page.count("<tr data-pump=") == 15
    assert 'href="/admin/levels"' in client.get("/admin").text
    bus.ports[2].level = 77
    levels = client.post("/api/levels/read").json()["levels"]
    assert len(levels) == 15 and levels["3"] == 77 and levels["1"] == 200
    with caplog.at_level("INFO", logger="bartendro"):
        r = client.post("/api/levels/note", json={"note": "pump 3\n at 5 cm"})
    assert r.json()["levels"]["3"] == 77
    assert "level test, pump 3 at 5 cm: #1 200, #2 200, #3 77" in caplog.text
    assert client.post("/api/levels/note", json={"note": "x" * 201}).status_code == 422
    with b._lock:  # pouring
        assert client.post("/api/levels/read").status_code == 409


def test_admin_dispensers_save(env):
    client, b, _, sessions = env
    form = {f"ingredient{n}": "" for n in range(1, 16)}
    form.update({"ingredient1": "6", "cal1": "3.1"})  # Tequila on #1, everything else empty
    r = client.post("/admin/dispensers", data=form, follow_redirects=False)
    assert r.status_code == 303
    wait_idle(b)
    with sessions() as s:
        d1 = s.get(Dispenser, 1)
        assert (d1.ingredient.name, d1.ticks_per_ml) == ("Tequila", 3.1)
        assert s.get(Dispenser, 2).ingredient_id is None
    assert b.state.value == "hard_out"  # menu needs more than tequila


def rows(*lines):
    """Drink-editor form fields for [(ingredient, amount, unit[, step])]."""
    out = {"ing_name": [], "amount": [], "unit": [], "step": []}
    for name, amount, unit, *step in lines:
        out["ing_name"].append(name)
        out["amount"].append(amount)
        out["unit"].append(unit)
        out["step"].append(step[0] if step else "after")
    return out


def test_an_ingredient_listed_twice_keeps_its_unit(env):
    client, _b, _, sessions = env

    def save(drink, *lines):
        r = client.post(f"/admin/drink/{drink}", data={"name": "Twice", "enabled": "on", **rows(*lines)},
                        follow_redirects=False)
        with sessions() as s:
            d = s.scalar(select(Drink).where(Drink.name == "Twice"))
            return r, d and d.id, d and [(i.ingredient.name, round(i.parts, 2), i.amount, i.unit) for i in d.items]

    # the sum used to be saved as plain parts beside the oz rows: parts mixed with ml
    r, drink, items = save("new", ("Vodka", "0.5", "oz"), ("Orange Juice", "3", "oz"), ("Vodka", "0.5", "oz"))
    assert r.status_code == 303
    assert items == [("Vodka", 29.57, 1.0, "oz"), ("Orange Juice", 88.71, 3.0, "oz")]
    # so saving what the editor then showed was refused
    r, _, again = save(drink, *((name, str(amount), unit) for name, _parts, amount, unit in items))
    assert r.status_code == 303 and again == items
    # two different units: the sum in ml
    r, _, items = save(drink, ("Vodka", "1", "oz"), ("Orange Juice", "90", "ml"), ("Vodka", "20", "ml"))
    assert r.status_code == 303
    assert items == [("Vodka", 49.57, 49.6, "ml"), ("Orange Juice", 90, 90, "ml")]
    # parts stay parts
    r, _, items = save(drink, ("Vodka", "1", "parts"), ("Orange Juice", "2", "parts"), ("Vodka", "1", "parts"))
    assert items == [("Vodka", 2, None, ""), ("Orange Juice", 2, None, "")]


def test_admin_drink_edit(env):
    client, _b, _, sessions = env
    r = client.post("/admin/drink/new", data={
        "name": "Screwdriver Deluxe", "description": "OJ + vodka", "enabled": "on",
        **rows(("Vodka", "1", "parts"), ("orange juice", "2", "parts"), ("", "", "ml"), ("Vodka", "1", "parts"))},
        follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/drinks"
    with sessions() as s:
        d = s.scalar(select(Drink).where(Drink.name == "Screwdriver Deluxe"))
        assert {(i.ingredient_id, i.parts) for i in d.items} == {(1, 2), (4, 2)}  # vodka rows added
        assert d.enabled and not d.popular
        drink_id = d.id
    assert "Screwdriver Deluxe" in client.get("/menu/all").text
    assert client.post(f"/admin/drink/{drink_id}/toggle/popular").json() == {"popular": True}
    # edit it, keeping vodka (the old rows must go before the new ones are added); a new ingredient
    r = client.post(f"/admin/drink/{drink_id}", data={
        "name": "Screwdriver Deluxe", "enabled": "on", "category": "House specials",
        **rows(("Vodka", "30", "ml"), ("Orange Juice", "3", "oz"), ("Blood Orange", "2", "dash"))},
        follow_redirects=False)
    assert r.status_code == 303 and "created=Blood%20Orange" in r.headers["location"]
    with sessions() as s:
        d = s.get(Drink, drink_id)
        assert [(i.ingredient.name, round(i.parts or 0, 2), i.amount, i.unit) for i in d.items] == \
            [("Vodka", 30, 30, "ml"), ("Orange Juice", 88.71, 3, "oz"), ("Blood Orange", 0, 2, "dash")]
        assert d.category == "House specials" and not s.scalar(
            select(Ingredient).where(Ingredient.name == "Blood Orange")).alcoholic
    assert "House specials" in client.get("/admin/drinks").text
    page = client.get(f"/admin/drink/{drink_id}").text
    assert 'value="3"' in page and "<option selected>oz</option>" in page
    template = page.split('id="row-template"')[1]  # new rows follow an ml recipe's unit...
    assert "<option selected>ml</option>" in template
    new = client.get("/admin/drink/new").text  # ...and are parts otherwise
    assert "<option selected>parts</option>" in new.split('id="row-template"')[1]
    # duplicate: a switched-off copy to edit
    r = client.post(f"/admin/drink/{drink_id}/duplicate", follow_redirects=False)
    copy_id = int(r.headers["location"].rsplit("/", 1)[1])
    with sessions() as s:
        copy = s.get(Drink, copy_id)
        assert copy.name == "Screwdriver Deluxe (copy)" and not copy.enabled and len(copy.items) == 3
    assert client.post(f"/admin/drink/{drink_id}", data={
        "name": "X", **rows(("Vodka", "lots", "ml"))}).status_code == 400
    r = client.post(f"/admin/drink/{drink_id}", data={  # parts + ml: 2 parts + 30 ml would be 2 : 30
        "name": "X", **rows(("Vodka", "2", "parts"), ("Orange Juice", "30", "ml"), ("Vodka", "3", "dash"))})
    assert r.status_code == 400 and "not both" in r.json()["error"]
    with sessions() as s:
        assert s.get(Drink, drink_id).name == "Screwdriver Deluxe"  # nothing saved
    client.post(f"/admin/drink/{drink_id}", data={"delete": "1"})
    with sessions() as s:
        assert s.get(Drink, drink_id) is None


def test_drink_preview(env):
    client, *_ = env
    data = client.post("/api/drink-preview", json={"rows": [
        {"ingredient": "Vodka", "amount": "45", "unit": "ml"},
        {"ingredient": "Orange Juice", "amount": "90", "unit": "ml"},
        {"ingredient": "Angostura", "amount": "2", "unit": "dash"},
        {"ingredient": "Mystery Syrup", "amount": "30", "unit": "ml"},
        {"ingredient": "Ice", "amount": "", "unit": "fill", "step": "before"},
        {"ingredient": "Gin", "amount": "x", "unit": "ml"}]}).json()
    how = {l["ingredient"]: l["how"] for l in data["lines"]}
    assert how["Vodka"] == "pump" and how["Orange Juice"] == "pump"
    assert how["Mystery Syrup"] == "new" and how["Ice"] == "new"
    # the glass the pour uses (option drink_size, 150), not the ml lines' total (165)
    assert data["size_ml"] == 150 and data["errors"] == ["Gin: amount 'x' isn't a number"]
    vodka_ml = next(l["ml"] for l in data["lines"] if l["ingredient"] == "Vodka")
    assert vodka_ml == pytest.approx(150 * 45 / 165, abs=0.1)
    assert data["abv"] == pytest.approx(100 * vodka_ml * 0.4 / 150, abs=0.1)
    assert data["std_drinks"] == pytest.approx(vodka_ml * 0.4 * 0.789 / 14, abs=0.01)
    with env[3]() as s:  # nothing was saved
        assert s.scalar(select(Ingredient).where(Ingredient.name == "Mystery Syrup")) is None
    mixed = client.post("/api/drink-preview", json={"size_ml": 120, "rows": [
        {"ingredient": "Vodka", "amount": "2", "unit": "parts"},
        {"ingredient": "Orange Juice", "amount": "30", "unit": "ml"}]}).json()
    assert mixed["size_ml"] == 120 and len(mixed["errors"]) == 1 and "not both" in mixed["errors"][0]


def test_admin_drink_list_states(env):
    client, _b, _, sessions = env
    page = client.get("/admin/drinks").text
    assert "on the menu" in page and "needs Tequila" in page
    br = drink_ids(sessions, "Black Russian")[0]
    client.post(f"/admin/drink/{br}/toggle/enabled")
    assert "switched off" in client.get("/admin/drinks").text


def test_pump_cards_api(env):
    client, b, bus, sessions = env
    r = client.post("/api/dispenser/2", json={"ingredient": "tequila", "ticks_per_ml": 3.1})
    assert r.status_code == 200 and r.json()["ingredient"] == "Tequila" and r.json()["makes"] >= 1
    with sessions() as s:
        d = s.get(Dispenser, 2)
        assert (d.ingredient.name, d.ticks_per_ml) == ("Tequila", 3.1)
    assert client.post("/api/dispenser/2", json={"ingredient": "Nope"}).status_code == 400
    assert client.post("/api/dispenser/99", json={"ingredient": ""}).status_code == 400
    assert client.post("/api/dispenser/2", json={"ingredient": ""}).json()["ingredient"] == ""
    wait_idle(b)
    assert client.post("/api/pumps/run", json={"ms": 1, "reverse": True}).status_code == 202
    wait_idle(b)
    assert all(x.direction == 1 for x in bus.ports.values())  # forward again afterwards
    page = client.get("/admin").text
    assert "Empty line" in page and 'list="bottle-list"' in page
    client.post("/admin/on-hand", data={"add": "Orange Juice"})
    with sessions() as s:
        assert s.get(Ingredient, 4).on_hand


def test_admin_ingredient_edit(env):
    client, _, _, sessions = env
    client.post("/admin/ingredient/new", data={"name": "Tito's", "brand": "Tito's", "abv": "40",
                                               "alcoholic": "on", "generic_id": "1"})
    with sessions() as s:
        titos = s.scalar(select(Ingredient).where(Ingredient.name == "Tito's"))
        assert titos.generic.name == "Vodka" and titos.alcoholic
        titos_id = titos.id
    r = client.post("/admin/ingredient/1", data={"delete": "1"})  # vodka is used
    assert r.status_code == 400
    client.post(f"/admin/ingredient/{titos_id}", data={"delete": "1"})
    with sessions() as s:
        assert s.get(Ingredient, titos_id) is None


def test_admin_options(env):
    client, _, _, sessions = env
    client.post("/admin/options", data={"metric": "on", "show_taster": "on", "use_shotbot_ui": "on",
                                         "drink_size": "180",
                                         "shot_size": "lots"})
    with sessions() as s:
        assert options.get(s, "metric") is True
        assert options.get(s, "drink_size") == 180
        assert options.get(s, "shot_size") == 30       # bad value ignored
        assert options.get(s, "show_size") is False    # unticked box
    assert "Each shot is 30 ml" in client.get("/shots").text  # metric now


def test_hand_added_amounts_in_admin_and_plan(env):
    client, _b, _, sessions = env
    client.post("/admin/recipes/load")
    with sessions() as s:
        manhattan = s.scalar(select(Drink).where(Drink.name == "Manhattan")).id
    form = client.get(f"/admin/drink/{manhattan}").text
    assert "<option selected>dash</option>" in form and "stir with ice" in form
    r = client.post(f"/admin/drink/{manhattan}", data={
        "name": "Manhattan", "enabled": "on", "finish": "Stir.", "size_ml": "50",
        **rows(("Whiskey", "50", "ml"), ("Vodka", "3", "dash"))}, follow_redirects=False)
    assert r.status_code == 303
    with sessions() as s:
        d = s.get(Drink, manhattan)
        assert d.finish == "Stir."
        assert [(i.ingredient_id, i.parts, i.hand_text) for i in d.items] == \
            [(7, 50, "50 ml"), (1, None, "3 dashes")]
    plan = client.get(f"/api/drink/{manhattan}/plan").json()
    # vodka is on pump #1, so the 3 dashes are pumped (2.7 ml)...
    assert {"dispenser": 1, "ingredient": "Vodka", "ml": 2.7} in plan["pumps"]
    # ...unless that's below min_pump_ml and it's on hand: then the guest adds them
    client.post("/admin/options", data={"min_pump_ml": "5", "show_size": "on"})
    client.post("/admin/on-hand", data={"listed": ["1"], "on_hand": ["1"]})
    plan = client.get(f"/api/drink/{manhattan}/plan").json()
    assert plan["after"] == [{"ingredient": "Vodka", "ml": None, "text": "3 dashes"}]
    assert plan["pumps"] == [{"dispenser": 15, "ingredient": "Whiskey", "ml": 50}]
    assert plan["finish"] == "Stir."


def drink_ids(sessions, *names):
    with sessions() as s:
        return [s.scalar(select(Drink.id).where(Drink.name == n)) for n in names]


def test_parties(env, tmp_path):
    client, _b, _, sessions = env
    br, cc, sd = drink_ids(sessions, "Black Russian", "Cape Cod", "Screwdriver")
    assert client.get("/admin/parties").status_code == 200
    assert client.get("/admin/party/new").status_code == 200
    r = client.post("/admin/party/new", data={
        "name": "Birthday", "title": "Kevin's 40th", "welcome": "Tip your robot!",
        "color_page": "#102030", "color_button": "#fa6c19",  # the default: stored as ""
        "drink": [str(br), str(cc), str(sd)], "featured": [str(cc), str(br)],
        f"pos{cc}": "1", f"pos{br}": "2"},
        files={"logo": ("logo.png", b"\x89PNG fake", "image/png")}, follow_redirects=False)
    assert r.status_code == 303
    with sessions() as s:
        party = s.scalar(select(Party))
        assert (party.title, party.color_page, party.color_button) == ("Kevin's 40th", "#102030", "")
        assert {(pd.drink_id, pd.featured) for pd in party.drinks} == {(br, True), (cc, True), (sd, False)}
        pid, logo = party.id, party.logo
    assert logo.endswith(".png") and client.get(f"/uploads/{logo}").content == b"\x89PNG fake"

    # not active yet: guests see everything, original look
    title = str(escape("Kevin's 40th"))  # as the page escapes it
    menu = client.get("/").text
    assert title not in menu and "--page: #102030" not in menu
    assert 'class="robot-bg' in menu  # no party logo: the robot backdrop
    # preview: the party's look and menu, remembered by a cookie
    menu = client.get(f"/?party={pid}").text
    assert title in menu and "Tip your robot!" in menu and "--page: #102030" in menu
    assert f"/uploads/{logo}" in menu and 'class="robot-bg' in menu  # banner on top, robot behind
    essentials = menu.split("Our Favorites")[1].split("Cocktail Categories")[0]
    assert essentials.index("Cape Cod") < essentials.index("Black Russian")  # party order
    assert "Screwdriver" not in essentials  # on the list but not featured
    everything = client.get("/menu/all").text  # cookie keeps the preview
    assert "Screwdriver" in everything and "White Russian" not in everything
    client.get("/?party=0")
    assert "White Russian" in client.get("/menu/all").text

    # activate: everyone gets it; only one party active at a time
    client.post(f"/admin/party/{pid}/duplicate")
    with sessions() as s:
        copy_id = s.scalar(select(Party.id).where(Party.name == "Birthday (copy)"))
        assert len(s.get(Party, copy_id).drinks) == 3
    client.post(f"/admin/party/{pid}/activate")
    client.post(f"/admin/party/{copy_id}/activate")
    with sessions() as s:
        assert [p.id for p in s.scalars(select(Party).where(Party.active))] == [copy_id]
    assert "White Russian" not in client.get("/menu/all").text
    client.post(f"/admin/party/{copy_id}/deactivate")
    assert "White Russian" in client.get("/menu/all").text

    # bad logo; delete; deleting a drink drops it from party lists
    r = client.post(f"/admin/party/{pid}", data={"name": "Birthday"},
                    files={"logo": ("evil.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 400
    client.post(f"/admin/drink/{sd}", data={"delete": "1"})
    with sessions() as s:
        assert len(s.get(Party, copy_id).drinks) == 2
    client.post(f"/admin/party/{copy_id}/delete")
    with sessions() as s:
        assert s.get(Party, copy_id) is None


def test_theme_css():
    from bartendro.web.theme import darker, lighter, theme_css
    assert theme_css(None) == "" and theme_css(Party(color_page="", color_frame="", color_heading="",
                                                      color_button="", color_go="")) == ""
    css = theme_css(Party(color_page="#000000", color_frame="#ff0000", color_heading="nope",
                          color_button="#336699", color_go=""))
    assert "--page: #000000;" in css and "--frame-inner: " + darker("#ff0000") in css
    assert "--heading" not in css and "--btn-1: " + lighter("#336699") in css and "--go" not in css


def test_multi_spirit_drink_in_each_section_menu(env):
    client, _b, _, _sessions = env
    client.post("/admin/recipes/load")
    # (the old db's name for white rum is "Rum, Light"; loading the classics matched it)
    for n, name in [(2, "Tequila"), (3, "Rum, Light"), (4, "Gin"), (5, "Triple Sec"), (6, "Lemon Juice"),
                    (7, "Simple Syrup"), (8, "Cola")]:
        assert client.post(f"/api/dispenser/{n}", json={"ingredient": name}).status_code == 200
    menu = client.get("/").text
    for slug in ("vodka", "tequila", "rum", "gin"):
        assert f"/menu/{slug}" in menu
        assert "Long Island Iced Tea" in client.get(f"/menu/{slug}").text, slug
    assert client.get("/menu/all").text.count(">Long Island Iced Tea<") == 1
    admin = client.get("/admin/drinks").text
    row = admin[admin.index(">Long Island Iced Tea<"):].split("</tr>")[0]
    assert all(name in row for name in ("Vodka", "Tequila", "Rum", "Gin"))


def test_guest_names():
    from bartendro.web import guest_event
    event = {"type": "done", "name": "Margarita, Tommy's",
             "after": [["Bitters, Angostura", None, "2 dashes"]], "finish": ""}
    assert guest_event(event) == {"type": "done", "name": "Tommy's Margarita",
                                  "after": [["Angostura Bitters", None, "2 dashes"]], "finish": ""}
    assert guest_event({"state": "pouring", "pouring": "Martini, Dry"})["pouring"] == "Dry Martini"
    assert event["name"] == "Margarita, Tommy's"   # the bot's event isn't changed


def test_a_party_number_that_is_not_one(env):
    client, *_ = env
    # "²" passes str.isdigit() and int() refuses it; the long one is more than SQLite can hold
    for bad in ("²", "9" * 30, "-1", "abc", ""):
        r = client.get("/", params={"party": bad})
        assert r.status_code == 200, bad
        assert "set-cookie" not in r.headers
    client.cookies.set("preview_party", "9" * 30)  # a cookie is the guest's to write
    assert client.get("/menu/all").status_code == 200


def test_party_robot_and_led_sign(env):
    client, _b, _, sessions = env
    r = client.post("/admin/party/new", data={"name": "Bar2D2", "robot": "bar2d2",
                                               "marquee": "  My Name is Bar2D2,\n I think I love you ;)  "},
                    follow_redirects=False)
    assert r.status_code == 303
    with sessions() as s:
        party = s.scalar(select(Party))
        assert (party.robot, party.marquee) == ("bar2d2", "My Name is Bar2D2, I think I love you ;)")
        pid = party.id
    assert 'name="robot"' in client.get(f"/admin/party/{pid}").text
    menu = client.get(f"/?party={pid}").text
    assert 'class="led-sign"' in menu and "I think I love you ;)" in menu and "/static/led-font.js" in menu
    assert 'aria-label="Bar2D2 robot"' in menu and "Bartendro robot" not in menu
    client.post(f"/admin/party/{pid}/duplicate")
    with sessions() as s:
        copy = s.scalars(select(Party).order_by(Party.id.desc())).first()
        assert (copy.robot, copy.marquee) == ("bar2d2", "My Name is Bar2D2, I think I love you ;)")
    # an unknown robot falls back to the party robot
    client.post(f"/admin/party/{pid}", data={"name": "Bar2D2", "robot": "hal9000", "marquee": ""})
    menu = client.get(f"/?party={pid}").text
    assert 'aria-label="Bartendro robot"' in menu and 'class="led-sign"' not in menu
    client.get("/?party=0")


def test_only_admin_pages_have_the_page_times_readout(env):
    # app.js fills it in from the browser's own clock; the guests' pages stay as they were
    client, *_ = env
    for page in ("/admin", "/admin/drinks", "/admin/options", "/admin/log"):
        html = client.get(page).text
        assert 'id="page-times" class="page-times" hidden' in html, page
        assert 'id="page-times-now"' in html and 'id="page-times-rows"' in html, page
    for page in ("/", "/menu/all", "/shots", "/drink/1"):
        assert "page-times" not in client.get(page).text, page


def test_menu_cache_and_compression(env):
    client, _b, _, sessions = env
    r = client.get("/menu/all", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    before = r.text.count('class="drink-item"')
    assert before > 0
    client.get("/menu/all")                       # served from the cache
    assert any(m.kwargs.get("compresslevel") == 4 for m in client.app.user_middleware)  # 9 costs a Pi 3B+ 9 ms a page
    # emptying every pump is a database change: the menu is worked out again
    with sessions() as s:
        for d in s.scalars(select(Dispenser)):
            d.ingredient_id = None
        s.commit()
    assert client.get("/menu/all").text.count('class="drink-item"') < before


def test_access_log(env, tmp_path):
    _, b, _, _ = env
    log = tmp_path / "logs" / "access.log"
    with TestClient(create_app(b, "Testbot", access_log=log)) as client:
        client.get("/menu/all?x=1", headers={"User-Agent": "pytest"})
        client.post("/api/dispenser/3/clean")
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(e["m"], e["path"], e["status"]) for e in lines] == [
        ("GET", "/menu/all?x=1", 200), ("POST", "/api/dispenser/3/clean", 202), ("WS", "/ws", 101)]
    assert lines[0]["ua"] == "pytest" and lines[0]["t"].endswith("+00:00")


def test_robots_txt(env):
    client = env[0]
    r = client.get("/robots.txt")
    assert r.status_code == 200 and r.text == "User-agent: *\nDisallow: /\n"
    assert '<meta name="robots" content="noindex, nofollow">' in client.get("/").text


def test_pour_mixing_option(env):
    client, _b, _, sessions = env
    page = client.get("/admin/options").text
    assert '<select name="pour_mixing">' in page and "<option selected>matched</option>" in page
    client.post("/admin/options", data={"pour_mixing": "together", "pour_pulses": "4"})
    client.post("/admin/options", data={"pour_mixing": "shaken"})  # not a choice: kept as it was
    with sessions() as s:
        assert options.get(s, "pour_mixing") == "together"


def test_dispensers_page_shows_versions_and_hides_reverse_on_v2(tmp_path):
    sessions = open_db(tmp_path / "v2.db")
    with sessions() as s:
        import_legacy(DEFAULT_DB, s)
    bus = SimBus({0: SimDispenser(1), 1: SimDispenser(2, version=2)})
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, sessions)
    b.start()
    with TestClient(create_app(b, "Testbot")) as client:
        page = client.get("/admin").text
        assert "firmware v3" in page and "firmware v2 (can't run backwards)" in page
        assert page.count("Empty line</button>") == 1  # only pump #1
        assert "Pumps with old (v2) firmware are skipped" in page


def test_internet_checks_get_the_internets_answers(env):
    # so the bot's tablet shows no "sign in to network" banner on the hotspot
    client, *_ = env
    r = client.get("/generate_204", follow_redirects=False)
    assert r.status_code == 204 and r.content == b""
    assert "Success" in client.get("/hotspot-detect.html").text
    assert client.get("/connecttest.txt").text == "Microsoft Connect Test"
    assert client.get("/success.txt").text == "success\n"


def test_home_screen_app(env):
    client, *_ = env
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.headers["content-type"].startswith("application/manifest+json")
    data = m.json()
    assert data["name"] == "Testbot" and data["start_url"] == "/" and data["display"] == "fullscreen"
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    page = client.get("/").text
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert client.get("/static/img/app-icon-180.png").status_code == 200
    assert '<meta name="apple-mobile-web-app-title" content="Testbot">' in page


def test_davids_ideas(env):
    """Taster on by default, sweeter / tarter, place-cup pop-up hooks, Pump N, drink lists per
    pump, Status + can-make filter, editor headings and the floating Save bar."""
    client, _b, _, sessions = env
    with sessions() as s:
        drinks = s.scalars(select(Drink)).all()
        screwdriver = next(d for d in drinks if d.name == "Screwdriver")
        plain = next(d for d in drinks if d.items and all(
            i.parts is None or i.ingredient.kind.value == "other" for i in d.items))
        screwdriver_id, plain_id = screwdriver.id, plain.id
    page = client.get(f"/drink/{screwdriver_id}").text  # orange juice is sweet
    assert 'id="taster"' in page and "Sweet / Tart" in page and "tarter" in page
    assert "/static/style.css?v=" in page and "/static/app.js?v=" in page  # no stale copies
    assert "Sweet / Tart" not in client.get(f"/drink/{plain_id}").text
    sweet = client.get(f"/api/drink/{screwdriver_id}/plan", params={"tartness": -1}).json()
    tart = client.get(f"/api/drink/{screwdriver_id}/plan", params={"tartness": 1}).json()
    oj = lambda plan: next(p["ml"] for p in plan["pumps"] if p["ingredient"] == "Orange Juice")
    assert oj(sweet) > oj(tart)  # tarter = less of the sweet juice
    assert client.post(f"/api/drink/{screwdriver_id}/make", json={"tartness": 3}).status_code == 400
    assert "data-cup-post=\"/api/shot/" in client.get("/shots").text

    admin = client.get("/admin").text
    assert "<b>Pump 1</b>" in admin and "ticks/ml" not in admin
    assert '<a href="/admin/drink/' in admin.split('class="pump-makes"')[1]
    r = client.post("/api/dispenser/2", json={"ingredient": "Orange Juice", "ticks_per_ml": 3.1}).json()
    assert r["makes"] == len(r["drinks"]) >= 1 and {"id", "name"} <= set(r["drinks"][0])
    assert client.get("/admin").text.count("ticks/ml") == 1  # only the pump that has one

    drinks_page = client.get("/admin/drinks").text
    assert "<th>Status</th>" in drinks_page and 'id="can-make"' in drinks_page and "data-ok" in drinks_page
    new = client.get("/admin/drink/new").text
    assert "<h2>New recipe</h2>" in new and "action-bar" in new and ">Back</a>" in new
    assert "<h2>Edit recipe</h2>" in client.get(f"/admin/drink/{plain_id}").text
    ings = client.get("/admin/ingredients").text
    assert "<th>Type</th>" in ings and "<th>Kind of</th>" in ings and 'id="ingredient-table"' in ings
    ing = client.get("/admin/ingredient/1").text
    assert "Kind of <select" in ing and "action-bar" in ing and "<h2>Edit ingredient</h2>" in ing


def test_pages_read_the_database_a_few_times_not_per_drink(env):
    """Each read costs a Pi 3B+ 1-3 ms, and there were 28-78 of them a page. The drinks, the
    bottles and the options are kept in memory (Site.kept) until the database changes."""
    client, _b, _, sessions = env
    d = black_russian(sessions)
    count = count_reads(sessions)
    client.get("/")  # reads what is kept
    for url, most in [("/", 4), ("/menu/all", 4), ("/menu/vodka", 4), (f"/drink/{d}", 2), ("/shots", 3),
                      (f"/api/drink/{d}/plan?size_ml=120&strength=1", 0), ("/admin", 12), ("/admin/drinks", 3),
                      (f"/admin/drink/{d}", 6), ("/admin/plan?pumps=3", 3), ("/admin/options", 2)]:
        count[0] = 0
        assert client.get(url).status_code == 200
        assert count[0] <= most, (url, count[0])
    client.post("/admin/party/new", data={"name": "Party", "drink": [str(d)]})
    with sessions() as s:
        pid = s.scalar(select(Party.id))
    client.get("/")  # a new party is a change: what is kept is read again here
    count[0] = 0
    assert client.get(f"/admin/party/{pid}").status_code == 200
    assert count[0] <= 5, count[0]


def test_a_pour_does_not_make_the_menu_read_again(env):
    """After every drink the guest goes back to the menu: that page was three times as slow
    (0.19 s on a Pi 3B+), because the pour-log row counted as a change to the database."""
    client, b, bus, sessions = env
    site = client.app.state.site
    d = black_russian(sessions)
    kept = site.kept()
    assert client.post(f"/api/drink/{d}/make", json={}).status_code == 202
    wait_idle(b)
    assert client.post("/api/shot/1").status_code == 202
    wait_idle(b)
    with sessions() as s:
        assert len(s.scalars(select(PourLog)).all()) == 2  # both in the log, as before
    assert "Black Russian" in client.get("/admin/log").text
    assert site.kept() is kept

    # with the level sensors on, a pour that empties a bottle is a change: the drink goes off the menu
    with sessions() as s:
        options.set(s, "use_liquid_level_sensors", True)
        s.commit()
    assert "Black Russian" in client.get("/menu/all").text
    kept = site.kept()
    bus.ports[0].level = 10  # the vodka runs out during this one
    assert client.post(f"/api/drink/{d}/make", json={}).status_code == 202
    wait_idle(b)
    assert site.kept() is not kept
    assert "Black Russian" not in client.get("/menu/all").text
    assert client.get(f"/api/drink/{d}/plan").json() == {"error": "Vodka is out"}


def test_a_change_by_another_program_shows_at_once(env):
    """`bartendro-db load-recipes` while the bot runs, or sqlite3 by hand: the pages used to
    catch up within a minute; now what is kept goes by the database file's own change count."""
    client, _b, _, sessions = env
    db = sessions.kw["bind"].url.database
    drinks_before = client.get("/admin/drinks").text.count("data-filter=")
    assert "Black Russian" in client.get("/menu/all").text
    assert "Vodka" in client.get("/shots").text

    load = "import sys; from bartendro.dbcli import main; sys.exit(main(['--db', sys.argv[1], 'load-recipes']))"
    subprocess.run([sys.executable, "-c", load, db], check=True, capture_output=True)
    page = client.get("/admin/drinks").text
    assert page.count("data-filter=") > drinks_before and '<span class="muted">classic</span>' in page

    by_hand = "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); " \
              "c.execute(\"UPDATE drink SET enabled = 0 WHERE name = 'Black Russian'\"); c.commit()"
    subprocess.run([sys.executable, "-c", by_hand, db], check=True)
    assert "Black Russian" not in client.get("/menu/all").text


def test_browsers_keep_no_copy_of_a_page(env):
    """Back must load the page again: a saved copy has the menu and the amounts of back then."""
    client, _bot, _bus, sessions = env
    with sessions() as s:
        drink_id = s.scalar(select(Drink.id).where(Drink.enabled))
    for url in ("/", "/menu/all", f"/drink/{drink_id}", "/shots", "/admin", "/admin/drinks"):
        r = client.get(url)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-store", url
    assert "cache-control" not in client.get("/static/app.js").headers  # kept, as before


def test_the_drink_page_brings_its_first_amounts(env):
    """The page used to ask /api/drink/<id>/plan as soon as it had loaded: a second request
    (0.15 s on a Pi 3B+) before the amounts showed. They are in the page now; + and - still ask."""
    client, _b, _, sessions = env
    d = black_russian(sessions)
    count = count_reads(sessions)
    page = client.get(f"/drink/{d}").text
    plan = sent_with_the_page(page)
    assert plan == client.get(f"/api/drink/{d}/plan").json()
    assert {p["dispenser"] for p in plan["pumps"]} == {1, 2} and plan["size_ml"] == float(re.search(r'data-size="(\d+)"', page).group(1))
    count[0] = 0
    assert client.get(f"/api/drink/{d}/plan", params={"size_ml": 120, "strength": 1}).status_code == 200
    assert count[0] == 0  # worked out from what is kept: + and - answer at once

    with sessions() as s:  # a drink that can't be made now: the page says why, as the API does
        sunrise = s.scalar(select(Drink.id).where(Drink.name == "Tequila Sunrise"))
        s.get(Drink, d).name = "</script><script>alert(1)</script>"
        s.commit()
    refused = client.get(f"/api/drink/{sunrise}/plan")
    assert refused.status_code == 400 and "no dispenser has" in refused.json()["error"]
    assert sent_with_the_page(client.get(f"/drink/{sunrise}").text) == refused.json()
    page = client.get(f"/drink/{d}").text  # a name can't end the script it is sent in
    assert "<script>alert(1)" not in page and sent_with_the_page(page)["name"] == "</script><script>alert(1)</script>"


def test_a_pour_is_planned_from_the_database_not_from_what_is_kept(env):
    """What the pages keep in memory is for showing. If it were ever out of date, the pour must
    still go by the bottles as the database has them."""
    client, b, bus, sessions = env
    site = client.app.state.site
    d = black_russian(sessions)
    stale = site.kept()
    with sessions() as s:  # the vodka moves from pump 1 to pump 15, and pump 1 gets what 15 had
        one, fifteen = s.get(Dispenser, 1), s.get(Dispenser, 15)
        one.ingredient_id, fifteen.ingredient_id = fifteen.ingredient_id, one.ingredient_id
        s.commit()
    site.kept = lambda: stale  # as if the change had been missed
    assert {p["dispenser"] for p in client.get(f"/api/drink/{d}/plan").json()["pumps"]} == {1, 2}
    before = [bus.ports[i].snapshot()["ticks"] for i in range(15)]
    assert client.post(f"/api/drink/{d}/make", json={}).status_code == 202
    wait_idle(b)
    ran = {i + 1 for i in range(15) if bus.ports[i].snapshot()["ticks"] != before[i]}
    assert ran == {2, 15}


def test_plan_is_remembered_until_drinks_change(env):
    client, _b, _, sessions = env
    _best_bottles.cache_clear()
    first = client.get("/admin/plan?pumps=2").text
    assert client.get("/admin/plan?pumps=2").text == first
    assert _best_bottles.cache_info()[:2] == (1, 1)  # hits, misses
    client.get("/admin/plan?pumps=3")
    with sessions() as s:
        for d in s.scalars(select(Drink)):
            d.enabled = d.name == "Black Russian"
        s.commit()
    page = client.get("/admin/plan?pumps=2").text
    assert page != first and "Black Russian" in page and "1 drink(s)" in page


def test_the_server_decides_how_much_is_poured(env):
    # The pages never ask for more than this; a typo or a hand-made request mustn't either.
    client, b, bus, sessions = env
    d = black_russian(sessions)
    r = client.post(f"/api/drink/{d}/make", json={"size_ml": 1000})
    assert r.status_code == 400 and "10-300 ml" in r.json()["error"]  # twice its 150 ml at most
    assert client.get(f"/api/drink/{d}/plan", params={"size_ml": 301}).status_code == 400
    assert client.post(f"/api/drink/{d}/make", json={"size_ml": 300}).status_code == 202
    wait_idle(b)
    before = bus.ports[2].poured_ticks
    assert client.post("/api/shot/3", json={"ml": 1000}).status_code == 202  # the amount is ignored
    wait_idle(b)
    assert bus.ports[2].poured_ticks - before == int(30 * TICKS_PER_ML)  # option shot_size
    before = bus.ports[3].poured_ticks
    assert client.post("/api/dispenser/4/test", json={"ml": 1000}).status_code == 202
    wait_idle(b)
    assert bus.ports[3].poured_ticks - before == int(10 * TICKS_PER_ML)  # option test_dispense_ml


def test_ticks_per_ml_must_be_something_a_pump_can_have(env):
    client, b, bus, sessions = env
    for bad in (100, 0.5, -3):
        r = client.post("/api/dispenser/3", json={"ingredient": "Baileys", "ticks_per_ml": bad})
        assert r.status_code == 400 and "ticks/ml must be 1-10" in r.json()["error"]
    assert client.post("/admin/dispensers", data={"cal3": "100"}).status_code == 400
    assert client.post("/admin/dispensers", data={"cal3": "abc"}).status_code == 400
    with sessions() as s:
        assert s.get(Dispenser, 3).ticks_per_ml is None
        s.get(Dispenser, 3).ticks_per_ml = 100  # saved before the pages checked it
        s.commit()
    assert client.post("/api/shot/3").status_code == 202
    wait_idle(b)
    assert b.state is State.READY and bus.ports[2].poured_ticks == int(30 * TICKS_PER_ML)  # not 3000


def test_home_screen_shows_six_favorites_with_descriptions_in_the_buttons(env):
    client, _b, _, sessions = env
    with sessions() as s:
        for n in range(8):
            s.add(Drink(name=f"Fave {n}", description=f"About {n}", popular=True, enabled=True,
                        items=[RecipeItem(ingredient_id=1, parts=1)]))
        s.commit()
    home = client.get("/").text
    cards = home.split("Our Favorites")[1].split("Cocktail Categories")[0].split('class="drink-item"')[1:]
    assert len(cards) == 6
    card = next(c for c in cards if "Fave" in c).split("</a>")[0]  # all inside the one link
    assert "About" in card and "Vodka" in card


def test_glass_size_is_in_the_drink_editor_only_if_the_drink_has_its_own(env):
    client, _b, _, sessions = env
    assert 'name="size_ml"' not in client.get("/admin/drink/new").text
    with sessions() as s:
        d = Drink(name="Tiny", size_ml=45, items=[RecipeItem(ingredient_id=1, parts=1)])
        s.add(d)
        s.commit()
        own = d.id
    assert 'name="size_ml"' in client.get(f"/admin/drink/{own}").text
    # saved as the editor shows it, the drink keeps its size; emptied, it gets the bot's
    for sent, kept in (("45", 45), ("", None)):
        client.post(f"/admin/drink/{own}", data={"name": "Tiny", "size_ml": sent, **rows(("Vodka", "1", "parts"))})
        with sessions() as s:
            assert s.get(Drink, own).size_ml == kept
    assert 'name="size_ml"' not in client.get(f"/admin/drink/{own}").text


def test_duplicate_is_in_the_drink_editor_not_on_the_list(env):
    client, _b, _, sessions = env
    with sessions() as s:
        d = s.scalar(select(Drink)).id
    assert "/duplicate" not in client.get("/admin/drinks").text
    assert f"/admin/drink/{d}/duplicate" in client.get(f"/admin/drink/{d}").text


def test_corner_shows_party_name_build_and_always_the_bartendro_logo(env):
    client, _b, _, sessions = env
    client.app.state.site.build = "2026-12-16 10:25"
    with sessions() as s:
        s.add(Party(id=77, name="Yurt", title="Yurt Weekend", logo="yurt.svg"))
        s.commit()
    page = client.get("/?party=77").text
    corner = page.split('class="logo"')[1].split("</a>")[0]
    assert "bartendro-logo.png" in corner and "yurt.svg" not in corner
    assert corner.index("Yurt Weekend") < corner.index("2026-12-16 10:25")
    assert '<img class="party-art" src="/uploads/yurt.svg"' in page  # the party's logo: the banner


OUT_TAG = '<span class="wide-only">Pump </span>#3 out</a>'


def test_pages_with_a_missing_pump(env):
    client, b, bus, _ = env
    before = client.get("/").text + client.get("/menu/all").text
    assert OUT_TAG not in before and "missing-pumps" not in client.get("/admin").text
    assert "/api/shot/3\"" in client.get("/shots").text
    unplugged = bus.ports.pop(2)
    b.expected_dispensers = 15
    client.post("/api/reset")
    wait_idle(b)
    menu = client.get("/menu/all").text  # not the list kept from before
    assert OUT_TAG in menu and "data-follows-pumps" in menu and menu.count("drink-item") < before.count("drink-item")
    shots = client.get("/shots").text
    assert "/api/shot/3\"" not in shots and "/api/shot/4\"" in shots
    admin = client.get("/admin").text
    assert "Pump #3 is not answering" in admin and "/api/dispenser/3/run" not in admin
    assert "/api/dispenser/4/run" in admin and "Clean left" in admin  # still a 15-pump bot
    assert client.post("/api/dispenser/3", json={"ingredient": "Gin"}).status_code == 200  # its bottle can be set
    assert client.post("/api/dispenser/3/test").status_code == 400
    bus.ports[2] = unplugged
    client.post("/api/reset")
    wait_idle(b)
    assert OUT_TAG not in client.get("/").text


def test_admin_says_a_pump_was_replaced_until_it_is_calibrated_or_kept(env):
    client, _b, _bus, sessions = env

    def mark():
        with sessions() as s:
            for n in (2, 3):
                d = s.get(Dispenser, n) or Dispenser(number=n)
                s.add(d)
                d.ticks_per_ml, d.replaced = 3.02, True
            s.commit()
    assert "pump-new" not in client.get("/admin").text
    mark()
    assert client.get("/admin").text.count("pump-new") == 2
    r = client.post("/api/dispenser/2", json={"ingredient": "Orange Juice", "ticks_per_ml": 3.02}).json()
    assert r["replaced"]  # another bottle isn't a calibration
    r = client.post("/api/dispenser/2", json={"ingredient": "Orange Juice", "ticks_per_ml": 3.2}).json()
    assert not r["replaced"] and client.get("/admin").text.count("pump-new") == 1
    assert client.post("/api/dispenser/3/keep-calibration").status_code == 200
    page = client.get("/admin").text
    assert "pump-new" not in page and 'value="3.02"' in page  # kept, and no longer mentioned
    assert client.post("/api/dispenser/99/keep-calibration").status_code == 400


def test_the_shots_page_can_be_switched_off(env):
    client, b, _, _sessions = env

    def save(**ticked):
        client.post("/admin/options", data=ticked)

    assert 'href="/shots"' in client.get("/").text and "show the Shots page" in client.get("/admin/options").text
    save()  # an unticked box isn't in the form
    for page in ("/", "/menu/all", "/admin"):
        assert 'href="/shots"' not in client.get(page).text
    r = client.get("/shots", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    r = client.post("/api/shot/1")  # from a screen that still shows the page
    assert r.status_code == 400 and "switched off" in r.json()["error"]
    assert not b.status()["busy"]
    assert client.post("/api/dispenser/1/test").status_code == 202  # Admin's test pour isn't a shot
    wait_idle(b)

    save(use_shotbot_ui="on")
    assert 'href="/shots"' in client.get("/").text and "/api/shot/1\"" in client.get("/shots").text


def test_shots_are_on_unless_switched_off(tmp_path):
    with open_db(tmp_path / "new.db")() as s:
        assert options.get(s, "use_shotbot_ui") is True
        assert "turbo_mode" not in options.get_all(s)


def test_feeling_lucky_opens_a_random_drink_from_the_menu(env):
    client, b, _, sessions = env

    def lucky():
        return client.get("/lucky", follow_redirects=False).headers["location"]

    def switch(on):
        with sessions() as s:
            options.set(s, "show_feeling_lucky", on)
            s.commit()

    switch(False)
    assert "/lucky" not in client.get("/").text and lucky() == "/"
    switch(True)
    assert 'href="/lucky"' in client.get("/").text
    on_the_menu = set(re.findall(r'href="(/drink/\d+)"', client.get("/menu/all").text))
    picks = {lucky() for _ in range(40)}
    assert len(picks) > 1 and picks <= on_the_menu
    assert not b.status()["busy"]  # nothing pours until the guest says so

    one = int(min(on_the_menu).rsplit("/", 1)[1])
    with sessions() as s:  # a party with its own list: only from that
        s.add(Party(name="Small", active=True, drinks=[PartyDrink(drink_id=one, position=0)]))
        s.commit()
    assert {lucky() for _ in range(10)} == {f"/drink/{one}"}

    with sessions() as s:
        for d in s.scalars(select(Dispenser)):
            d.ingredient_id = None
        s.commit()
    assert lucky() == "/"  # nothing to pick from


def test_every_long_admin_form_keeps_save_in_reach(env):
    client, _, _, sessions = env
    d = black_russian(sessions)
    for page in ("/admin", "/admin/options", f"/admin/drink/{d}", "/admin/drink/new", "/admin/ingredient/1",
                 "/admin/party/new"):
        text = client.get(page).text
        assert re.search(r'action-bar">\s*<button class="btn primary">Save</button>', text), page
        assert text.count(">Save</button>") == 1, page  # and no second one that scrolls away
