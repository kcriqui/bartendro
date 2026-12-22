import logging
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from bartendro.hw import power
from bartendro.hw.power import Watcher, changes


@pytest.fixture(autouse=True)
def long_running(monkeypatch):
    monkeypatch.setattr(power, "just_started", lambda: False)


def test_changes():
    assert changes(None, 0) == []
    text = "power: under-voltage, throttled has happened since the Pi started (throttled=0x50000)"
    assert changes(None, 0x50000) == [(logging.WARNING, text)]
    text = "power: under-voltage while the Pi started (throttled=0x10000)"
    assert changes(None, 0x10000, starting=True) == [(logging.WARNING, text)]
    assert changes(None, 0x50005)[0][1].startswith("power: under-voltage, throttled now")
    started = changes(0, 0x10001)
    assert started == [(logging.WARNING, "power: under-voltage (throttled=0x10001)")]
    assert changes(0x10001, 0x10000) == [(logging.INFO, "power: under-voltage over (throttled=0x10000)")]
    text = "power: under-voltage for a moment, between checks (throttled=0x10000)"
    assert changes(0, 0x10000) == [(logging.WARNING, text)]
    assert changes(0x10000, 0x10000) == []
    assert changes(0x10000, 0x80008)[0][1].startswith("power: temperature limit (")


def test_watcher_logs_changes(caplog):
    flags = iter([0, 0x10001, 0x10000])
    busy = [False]
    w = Watcher(read=lambda: next(flags), busy=lambda: busy[0])
    with caplog.at_level(logging.INFO, logger="bartendro"):
        w.check()
        assert w.status() == {"now": [], "since_boot": [], "flags": "0x0",
                              "text": "", "todo": "", "history": "", "tag": ""}
        busy[0] = True
        w.check()
        w.check()
    lines = [r.getMessage() for r in caplog.records if r.name == "bartendro.hw.power"]
    assert lines == ["power: under-voltage (throttled=0x10001) while pouring",
                     "power: under-voltage over (throttled=0x10000)"]
    assert w.status()["since_boot"] == ["under-voltage"] and w.status()["now"] == []


def test_watcher_off_a_pi(monkeypatch):
    monkeypatch.setattr(power.shutil, "which", lambda _: None)
    monkeypatch.setattr(power, "HWMON_GLOB", "/nonexistent/hwmon*/name")
    assert power.read_flags() is None
    w = Watcher()
    assert not w.start() and w.status() is None


def test_the_tag_outlasts_a_dip_by_a_minute(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(power.time, "monotonic", lambda: now[0])
    flags = [0x50000]
    w = Watcher(read=lambda: flags[0])
    told = []
    w.on_change = told.append
    w.check()
    assert w.status()["tag"] == ""  # some time before this program started: no news
    flags[0] = 0x50005
    w.check()
    assert w.status()["tag"] == "Low power" and "low right now" in w.status()["text"]
    flags[0] = 0x50000
    now[0] += 5
    w.check()
    assert w.status()["tag"] == "Low power" and "fine now" in w.status()["text"]
    now[0] += 50
    w.check()
    assert len(told) == 3  # nothing new: the screens aren't told again
    now[0] += 6
    w.check()
    assert w.status()["tag"] == "" and told[-1]["tag"] == "" and len(told) == 4


def test_other_trouble_is_not_called_low_power():
    w = Watcher(read=lambda: 0x40004)
    w.check()
    assert w.status()["tag"] == "Running slow" and w.status()["history"] == ""
    w = Watcher(read=lambda: 0x80008)  # a 3B+ gets here at 60 C, only a little slower
    w.check()
    assert w.status()["tag"] == "" and "too hot right now" in w.status()["text"]


def test_a_dip_between_two_looks_or_while_starting_counts(monkeypatch):
    flags = iter([0, 0x10000])
    w = Watcher(read=lambda: next(flags))
    w.check()
    w.check()
    assert w.status()["tag"] == "Low power" and w.history().startswith("Low voltage on 1 of the last 7 days")
    w = Watcher(read=lambda: 0x10000)
    w.check()
    assert w.history() == ""  # since the Pi started, but when?
    monkeypatch.setattr(power, "just_started", lambda: True)
    w = Watcher(read=lambda: 0x10000)
    w.check()
    assert w.history().startswith("Low voltage on 1 of")


def test_history_from_the_event_log(tmp_path):
    today = datetime.now().replace(hour=16, minute=4, second=0, microsecond=0)

    def line(days_ago, text, level="WARNING", name="bartendro.hw.power"):
        return f"{today - timedelta(days=days_ago):%Y-%m-%d %H:%M:%S},123 {level} {name}: {text}\n"
    log = tmp_path / "events.log"
    log.with_name("events.log.1").write_text(
        line(30, "power: under-voltage (throttled=0x10001)") + line(3, "power: under-voltage (throttled=0x10001)"))
    log.write_text(
        line(3, "power: under-voltage, throttled (throttled=0x50005) while pouring")
        + line(2, "power: under-voltage has happened since the Pi started (throttled=0x10000)")
        + line(2, "power: under-voltage over (throttled=0x10000)", level="INFO")
        + line(2, "power: temperature limit (throttled=0x80008)")
        + line(1, "power: under-voltage while the Pi started (throttled=0x10000)")
        + "Traceback under-voltage\n" + line(1, "poured under-voltage", name="bartendro.bot"))
    w = Watcher(read=lambda: 0, event_log=log)
    w.check()
    last = today - timedelta(days=1)
    assert w.history() == f"Low voltage on 2 of the last 7 days, last on {last:%b} {last.day} at 4:04 pm."
    assert Watcher(event_log=tmp_path / "none.log").history() == ""


def test_the_warnings_on_the_pages_and_live(tmp_path):
    from bartendro.bot import Bot
    from bartendro.db import open_db
    from bartendro.hw.driver import Driver
    from bartendro.hw.simulator import SimBus
    from bartendro.web import create_app

    sessions = open_db(tmp_path / "p.db")
    bus = SimBus.with_dispensers(2)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    bot = Bot(driver, sessions)

    def shown(page: str, id: str) -> bool:
        return "hidden" not in page.split(f'id="{id}"')[1].split(">")[0]

    w = Watcher(read=lambda: 0)
    w.check()
    with TestClient(create_app(bot, power=w)) as client:
        assert not shown(client.get("/admin").text, "power-warning") and not shown(client.get("/").text, "power-tag")
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "status"
            assert ws.receive_json()["type"] == "power"
            w.read = lambda: 0x50005
            w.check()
            event = ws.receive_json()
            assert event["type"] == "power" and event["tag"] == "Low power"
        page = client.get("/admin/drinks").text
        assert shown(page, "power-warning") and "low right now" in page and "fuse (F1)" in page
        assert shown(client.get("/").text, "power-tag")  # guests too
        assert "power-warning\"" not in client.get("/shots").text.replace("#power-warning", "")  # the box: Admin only
    assert w.on_change is None
    with TestClient(create_app(bot)) as client:  # simulated pumps: nothing to watch
        assert "power-tag" not in client.get("/").text and 'id="power-warning"' not in client.get("/admin").text
