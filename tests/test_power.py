import logging

from fastapi.testclient import TestClient

from bartendro.hw import power
from bartendro.hw.power import Watcher, changes


def test_changes():
    assert changes(None, 0) == []
    text = "power: under-voltage, throttled has happened since the Pi started (throttled=0x50000)"
    assert changes(None, 0x50000) == [(logging.WARNING, text)]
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
        assert w.status() == {"now": [], "since_boot": [], "flags": "0x0"}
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


def test_admin_shows_power_warning(tmp_path):
    from bartendro.bot import Bot
    from bartendro.db import open_db
    from bartendro.hw.driver import Driver
    from bartendro.hw.simulator import SimBus
    from bartendro.web import create_app

    sessions = open_db(tmp_path / "p.db")
    bus = SimBus.with_dispensers(2)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    w = Watcher(read=lambda: 0)
    w.check()
    with TestClient(create_app(Bot(driver, sessions), power=w)) as client:
        assert "power-warning" not in client.get("/admin").text
        w.read = lambda: 0x50005
        w.check()
        page = client.get("/admin/drinks").text
        assert "power-warning" in page and "under-voltage, throttled right now" in page
        assert "power-warning" not in client.get("/").text  # guests don't see it
