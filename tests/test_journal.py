import json

import pytest
from fastapi.testclient import TestClient

from bartendro import journal

BOOTS = """IDX BOOT ID                          FIRST ENTRY                 LAST ENTRY
 -1 1d9b2f2ee05640acbb131f894c6a8c1d Sat 2026-12-12 09:00:01 PST Sat 2026-12-12 09:01:30 PST
  0 de9b2f2ee05640acbb131f894c6a8c1d Sun 2026-12-13 18:17:01 PST Tue 2026-12-15 10:41:19 PST
"""


def entry(prio, ident, msg, mono="12345678"):
    return json.dumps({"PRIORITY": str(prio), "SYSLOG_IDENTIFIER": ident, "MESSAGE": msg,
                       "__REALTIME_TIMESTAMP": "1797360094300429", "__MONOTONIC_TIMESTAMP": mono})


@pytest.fixture
def fake(monkeypatch):
    calls = []

    def run(args):
        calls.append(args)
        if args == ["--list-boots"]:
            return BOOTS
        if "-o" in args and args[args.index("-o") + 1] == "json":
            lines = [entry(6, "systemd", "Started thing."), entry(3, "kernel", [72, 105, 255], "75000000"),
                     "not json"]
            if "-p" in args:
                lines = lines[1:]
            return "\n".join(lines) + "\n"
        return "2026-12-15T10:41:19-0800 bartendro systemd[1]: Started thing.\n"
    monkeypatch.setattr(journal, "_run", run)
    return calls


def test_boots_and_entries(fake):
    assert journal.boots() == [
        {"index": 0, "first": "2026-12-13 18:17:01", "last": "2026-12-15 10:41:19"},
        {"index": -1, "first": "2026-12-12 09:00:01", "last": "2026-12-12 09:01:30"}]
    es = journal.entries(-1)
    assert [e["source"] for e in es] == ["kernel", "systemd"]  # newest first
    assert es[0]["level"] == "error" and es[0]["text"] == "Hi�" and es[0]["since_boot"] == "1:15"
    assert es[1]["since_boot"] == "12.3 s"
    assert fake[-1][:2] == ["-b", "-1"]
    journal.entries(0, warnings_only=True)
    assert fake[-1][-2:] == ["-p", "warning"]
    with pytest.raises(journal.JournalError):
        journal.entries(1)
    with pytest.raises(journal.JournalError):
        journal.text(-999)


def test_system_log_pages(fake, tmp_path):
    from bartendro.bot import Bot
    from bartendro.db import open_db
    from bartendro.hw.driver import Driver
    from bartendro.hw.simulator import SimBus
    from bartendro.web import create_app

    sessions = open_db(tmp_path / "j.db")
    bus = SimBus.with_dispensers(2)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    with TestClient(create_app(Bot(driver, sessions), system_log=True)) as client:
        assert 'href="/admin/system-log"' in client.get("/admin/log").text
        page = client.get("/admin/system-log?boot=-1").text
        assert "Started thing." in page and "previous" in page and 'class="level-error"' in page
        assert "Started thing." not in client.get("/admin/system-log?warnings=1").text
        r = client.get("/admin/system-log.txt?boot=-1")
        assert r.status_code == 200 and "boot-1" in r.headers["content-disposition"]
        assert "boot 5" in client.get("/admin/system-log?boot=5").text  # the error, shown on the page
        assert client.get("/admin/system-log.txt?boot=5").status_code == 400
    with TestClient(create_app(Bot(driver, sessions))) as client:  # simulated pumps / the demo
        assert "system-log" not in client.get("/admin/log").text
        assert client.get("/admin/system-log").status_code == 404
