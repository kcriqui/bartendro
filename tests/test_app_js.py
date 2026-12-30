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


# ---- page times: what a screen spent on the pages it opened (the last line of the Admin pages)

def page_times(**setup) -> dict:
    r = subprocess.run(["node", str(HERE / "page_times_harness.js"), str(APP_JS), json.dumps(setup)],
                       capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


MENU = {"page": "/menu/all", "tap": 95, "waited": 52, "shown": 181, "back": False}


def test_every_page_notes_what_it_spent_and_shows_nothing_itself():
    # the menu has no readout, but its times are what Admin is asked about afterwards
    page = page_times(path="/menu/all", nav={"responseStart": 52.4, "type": "navigate"}, drawn=180.6,
                      origin=1_000_000, before={"pressed": 999_905})
    assert page["kept"] == [MENU]
    assert not page["shown"]


def test_admin_shows_this_page_and_the_ones_before_it():
    earlier = [dict(MENU, page=f"/drink/{n}") for n in range(8)]
    page = page_times(path="/admin/drinks", admin=True, nav={"responseStart": 70, "type": "navigate"}, drawn=190,
                      origin=2_000_000, before={"times": earlier, "pressed": 1_999_880})
    assert page["shown"]
    assert page["now"] == "This page: waited 70 ms for the bot, on screen after 190 ms"
    assert page["rows"][0] == ["/admin/drinks (this page)", "120 ms", "70 ms", "190 ms"]
    assert page["rows"][1] == ["/drink/0", "95 ms", "52 ms", "181 ms"]
    assert len(page["rows"]) == 8 and page["rows"][-1][0] == "/drink/6"  # the last 8: the oldest is dropped
    assert [t["page"] for t in page["kept"]] == [r[0].replace(" (this page)", "") for r in page["rows"]]


def test_a_press_long_before_is_not_this_pages_tap():
    # a page that was reloaded, typed in, or opened by the device's own Back button: the last
    # press on the page before it (here 10 s and 1.1 s earlier) had nothing to do with it
    for pressed in (0, 1_000_000 - 10_000, 1_000_000 - 1_100, 1_000_000 + 50):
        page = page_times(admin=True, nav={"responseStart": 20, "type": "reload"}, drawn=60, origin=1_000_000,
                          before={"pressed": pressed})
        assert page["kept"][0]["tap"] is None
        assert page["rows"][0] == ["/ (this page)", "", "20 ms", "60 ms"]


def test_a_press_is_noted_for_the_page_it_opens():
    assert page_times(drawn=10, press=1_234_567)["pressed"] == 1_234_567


def test_going_back_is_marked():
    page = page_times(path="/", admin=True, nav={"responseStart": 3, "type": "back_forward"}, drawn=40)
    assert page["kept"][0]["back"] and page["rows"][0][0] == "/ (this page) (Back)"


def test_a_first_drawing_reported_late_is_still_the_time_shown():
    page = page_times(nav={"responseStart": 30, "type": "navigate"}, drawn=90, drawnLate=4, frame=400)
    assert page["kept"][0]["shown"] == 90


def test_an_old_browser_gets_the_frame_after_the_page_loaded():
    # no navigation entry and no drawing times (before 2017): the old clock, and the first frame
    page = page_times(path="/shots", admin=True, nav=None, frame=240.3,
                      timing={"navigationStart": 5_000_000, "responseStart": 5_000_061}, before={"pressed": 4_999_900})
    assert page["kept"] == [{"page": "/shots", "tap": 100, "waited": 61, "shown": 240, "back": False}]
    assert page["now"] == "This page: waited 61 ms for the bot, on screen after 240 ms"


def test_a_browser_that_refuses_storage_still_shows_this_page():
    page = page_times(path="/admin", admin=True, nav={"responseStart": 45, "type": "navigate"}, drawn=130,
                      storage=False, press=99)
    assert page["kept"] is None and page["pressed"] is None
    assert page["rows"] == [["/admin (this page)", "", "45 ms", "130 ms"]]


def test_the_shutting_down_pop_up_stays_until_the_bot_is_back():
    off = {"msg": {"type": "turning_off", "restart": False}}
    *_, shown, dropped, back = play(READY, off, "drop", READY)
    assert shown["shown"] and shown["title"] == "Shutting down" and not shown["close"] and not shown["spinner"]
    assert dropped["shown"] and not back["shown"]
    restarting = play(READY, {"msg": {"type": "turning_off", "restart": True}})[-1]
    assert restarting["title"] == "Restarting" and restarting["spinner"]


def test_the_low_power_tag_and_box_follow_the_bot():
    fine = {"msg": {"type": "power", "tag": "", "text": "", "todo": "", "history": ""}}
    low = {"msg": {"type": "power", "tag": "Low power", "text": "Low now.", "todo": "Check.", "history": ""}}
    past = {"msg": {"type": "power", "tag": "", "text": "", "todo": "", "history": "Low on 1 of 7."}}
    pouring, before, during, after = play(POURING[1], fine, low, past)
    assert before["tag"] is False and before["box"] is False
    assert during["tag"] == "Low power" and during["box"] == "Low now."
    assert after["tag"] is False and after["box"] == "Low on 1 of 7."
    assert pouring["shown"] and after["shown"]  # the pop-up of a pour in progress stays


def test_the_menu_opens_again_when_a_reset_left_a_pump_out():
    error = {"msg": {"type": "status", "state": "error", "message": "no answer", "missing": [5]}}
    left_out = {"msg": {**READY["msg"], "missing": [5]}}
    same, failed, ready = play({"msg": {**READY["msg"], "missing": []}}, error, left_out)
    assert "reloads" not in same and "reloads" not in failed and ready["reloads"] == 1


def test_a_button_that_asks_first_works_without_the_browsers_own_pop_ups():
    # Shut down did nothing on the bot's tablet: its kiosk browser never shows confirm()
    asked, done, again, cancelled = play("tap", "go", "tap", "close")
    assert asked["shown"] and asked["title"] == "Shut down" and asked["close"] and "posted" not in asked
    assert done["posted"] == ["/api/pi/shut-down"] and not done["shown"]
    assert again["shown"] and again["posted"] == done["posted"]  # it asks every time
    assert not cancelled["shown"] and cancelled["posted"] == done["posted"]
