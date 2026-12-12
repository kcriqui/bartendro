"""The event log: errors and events kept across restarts, shown on the admin Log page."""

import logging
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bartendro import bot as bot_mod
from bartendro import eventlog
from bartendro.bot import Bot
from bartendro.db import open_db
from bartendro.db.importer import import_legacy
from bartendro.db.models import Drink
from bartendro.hw.driver import Driver
from bartendro.hw.simulator import SimBus
from bartendro.web import create_app

DEFAULT_DB = Path(__file__).parent.parent / "ui" / "bartendro.db.default"


@pytest.fixture
def event_log(tmp_path):
    path = eventlog.setup(tmp_path / eventlog.FILE_NAME)
    logger = logging.getLogger("bartendro")
    yield path
    for h in [h for h in logger.handlers if getattr(h, "baseFilename", "") == str(path)]:
        logger.removeHandler(h)
        h.close()


def test_entries_newest_first_with_tracebacks(event_log):
    log = logging.getLogger("bartendro.test")
    log.info("first event")
    log.debug("per-try noise stays out")
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("hardware error")
    log.warning("a warning")
    entries = eventlog.entries(event_log)
    assert [e["text"].split(": ", 1)[1] for e in entries] == ["a warning", "hardware error", "first event"]
    assert [e["level"] for e in entries] == ["WARNING", "ERROR", "INFO"]
    assert any("ValueError: boom" in line for line in entries[1]["more"])
    assert [e["level"] for e in eventlog.entries(event_log, errors_only=True)] == ["WARNING", "ERROR"]
    assert eventlog.entries(event_log.with_name("missing.log")) == []


def test_admin_log_page_shows_events_and_pours(tmp_path, monkeypatch, event_log):
    monkeypatch.setattr(SimBus, "time_scale", 1000.0)
    monkeypatch.setattr(bot_mod, "LED_DONE_SECONDS", 0.01)
    sessions = open_db(tmp_path / "web.db")
    with sessions() as s:
        import_legacy(DEFAULT_DB, s)
        drink = s.scalar(select(Drink.id).where(Drink.name == "Black Russian"))
    bus = SimBus.with_dispensers(15)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, sessions)
    b.start()
    logging.getLogger("bartendro.hw.driver").error("dispenser #3: packet type 3 failed 3 time(s), last: no ACK")
    with TestClient(create_app(b, "Testbot", event_log=event_log)) as client:
        assert client.post(f"/api/drink/{drink}/make", json={}).status_code == 202
        for _ in range(500):
            if not b.status()["busy"]:
                break
            time.sleep(0.01)
        page = client.get("/admin/log").text
        assert "Errors and events" in page and "packet type 3 failed 3 time(s)" in page
        assert "poured Black Russian" in page and "packets" in page
        only = client.get("/admin/log?errors=1").text
        assert "packet type 3 failed" in only and "poured Black Russian" not in only
        whole = client.get("/admin/events.log")
        assert whole.status_code == 200 and "poured Black Russian" in whole.text
