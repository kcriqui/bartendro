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
