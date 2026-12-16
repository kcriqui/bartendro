"""The pages' pop-up logic: the real static/app.js run in Node against a stub page
(tests/app_js_harness.js). Skipped where Node isn't installed."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).parent
APP_JS = HERE.parent / "src" / "bartendro" / "web" / "static" / "app.js"
READY = {"msg": {"type": "status", "state": "ready", "message": "", "pouring": None}}
POURING = [{"msg": {"type": "status", "state": "pouring", "message": "Margarita", "pouring": "Margarita"}},
           {"msg": {"type": "pouring", "name": "Margarita", "ml": 150}}]
DONE = {"msg": {"type": "done", "name": "Margarita", "after": [], "finish": ""}}

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node isn't installed")


def play(*steps) -> list[dict]:
    r = subprocess.run(["node", str(HERE / "app_js_harness.js"), str(APP_JS), json.dumps(steps)],
                       capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_a_pour_shows_a_spinner_then_enjoy():
    *_, pouring, done, ready = play(READY, *POURING, DONE, READY)
    assert pouring == {"shown": True, "title": "Pouring Margarita", "spinner": True, "close": False}
    assert done["shown"] and done["title"] == "Enjoy!" and done["close"] and not done["spinner"]
    assert ready == done  # the status after it leaves "Enjoy!" up


def test_the_pouring_pop_up_goes_when_its_done_message_was_missed():
    # The phone locked, the Wi-Fi blipped or the service restarted mid-pour. The pop-up has no
    # button: it used to stay until the page was reloaded, on every screen that was open.
    *_, pouring, dropped = play(READY, *POURING, "drop")
    assert pouring["shown"] and pouring["spinner"]
    assert dropped["shown"] and dropped["spinner"]  # reconnected, but no status yet
    assert not play(READY, *POURING, "drop", READY)[-1]["shown"]


def test_a_pour_still_going_after_a_reconnect_keeps_its_spinner():
    *_, still, done = play(READY, *POURING, "drop", POURING[0], DONE)
    assert still["shown"] and still["spinner"]
    assert done["title"] == "Enjoy!"


def test_the_your_turn_and_error_pop_ups_are_not_closed_by_a_status():
    stage = {"msg": {"type": "stage_done", "name": "Sazerac", "instructions": "Swirl.", "before": []}}
    assert play(READY, POURING[0], stage, POURING[0])[-1]["title"] == "Your turn"
    error = {"msg": {"type": "status", "state": "error", "message": "no answer", "pouring": None}}
    *_, failed = play(READY, *POURING, error)
    assert failed["shown"] and failed["title"] == "Something is wrong" and failed["close"]


def test_cleaning_pop_up_closes_when_cleaning_ends():
    cleaning = {"msg": {"type": "status", "state": "cleaning", "message": "cleaning (all)", "pouring": None}}
    during, after = play(cleaning, READY)
    assert during["shown"] and during["spinner"] and not after["shown"]


# ------------------------------------------------------------------ the drink page

PLAN = {"name": "Margarita", "size_ml": 100.0, "pumps": [{"dispenser": 2, "ingredient": "Tequila", "ml": 50.0},
                                                        {"dispenser": 5, "ingredient": "Lime Juice", "ml": 25.0}],
        "pre_pumps": [], "before": [{"ingredient": "Ice", "ml": None, "text": "fill the glass with"}],
        "after": [{"ingredient": "Half and Half", "ml": 25.0, "text": ""}], "instructions": "", "finish": ""}
ROWS = [["Ice (first, by hand)", "fill the glass with"], ["Tequila", "50 ml"], ["Lime Juice", "25 ml"],
        ["Half and Half (after pouring, by hand)", "25 ml"]]


def drink_page(**setup) -> list[dict]:
    r = subprocess.run(["node", str(HERE / "drink_page_harness.js"), str(APP_JS), json.dumps(setup)],
                       capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_the_drink_page_opens_with_the_amounts_it_was_sent():
    bigger = {**PLAN, "size_ml": 130.0, "pumps": [{"dispenser": 2, "ingredient": "Tequila", "ml": 65.0}], "before": [], "after": []}
    opened, tapped = drink_page(first=PLAN, taps=[["size", 1]], answer=bigger)
    assert opened == {"asked": [], "rows": ROWS, "error": None, "make": True, "size": "100 ml"}  # nothing fetched
    assert tapped["asked"] == ["/api/drink/7/plan?size_ml=130&strength=0&tartness=0"]  # + asks the bot
    assert tapped["rows"] == [["Tequila", "65 ml"]] and tapped["size"] == "130 ml"


def test_the_drink_page_says_why_a_drink_cant_be_made():
    opened, tapped = drink_page(first={"error": "Tequila is out"}, taps=[["strength", 1]], answer=PLAN)
    assert opened["asked"] == [] and opened["error"] == "Tequila is out" and not opened["make"]
    assert tapped["error"] is None and tapped["make"] and tapped["rows"] == ROWS  # ...and recovers when it can
    refused = drink_page(first=PLAN, taps=[["size", 1]], answer={"error": "drink size must be 10-200 ml"}, status=400)[1]
    assert refused["error"] == "drink size must be 10-200 ml" and not refused["make"]


def test_a_drink_page_sent_nothing_asks_the_bot_as_before():
    # a page from before the update, whose script was replaced under it
    opened, = drink_page(first=None, answer=PLAN)
    assert opened["asked"] == ["/api/drink/7/plan?size_ml=100&strength=0&tartness=0"] and opened["rows"] == ROWS
