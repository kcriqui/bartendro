"""Admin > Dispensers > Power: shutting the Pi down. Nothing here runs the real commands."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from bartendro.bot import Bot, BusyError
from bartendro.db import open_db
from bartendro.hw import turn_off as turn_off_mod
from bartendro.hw.driver import Driver
from bartendro.hw.simulator import SimBus
from bartendro.hw.turn_off import RESTART, SHUT_DOWN, TurnOffError, on_a_pi, turn_off
from bartendro.web import create_app, server

INSTALLER = Path(__file__).parent.parent / "deploy" / "pi" / "install-service.sh"


def run_with(monkeypatch, run) -> None:
    """Only turn_off.py's subprocess: the rest of the app uses the module too (git, for the build label)."""
    monkeypatch.setattr(turn_off_mod, "subprocess",
                        SimpleNamespace(run=run, SubprocessError=subprocess.SubprocessError))


@pytest.fixture
def bot(tmp_path):
    bus = SimBus.with_dispensers(3)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, open_db(tmp_path / "bot.db"))
    b.start()
    return b


@pytest.fixture(autouse=True)
def no_commands(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(f"a test tried to run {args}")
    run_with(monkeypatch, refuse)


def test_both_buttons_tell_every_screen_then_turn_the_pi_off(bot):
    for url, restart in (("/api/pi/shut-down", False), ("/api/pi/restart", True)):
        bot._closing = False
        asked = []
        with TestClient(create_app(bot, turn_off=asked.append)) as client:
            assert 'data-post="/api/pi/shut-down"' in client.get("/admin").text
            with client.websocket_connect("/ws") as ws:
                assert ws.receive_json()["type"] == "status"
                assert client.post(url).status_code == 202
                assert ws.receive_json() == {"type": "turning_off", "restart": restart}
            assert asked == [restart]
            assert client.post("/api/clean", json={}).status_code == 409  # nothing new starts
            assert client.post(url).status_code == 409 and asked == [restart]
    assert bot.shutdown(wait=1)  # what the service does when systemd then stops it


def test_not_while_a_pump_is_in_use(bot):
    asked = []
    with TestClient(create_app(bot, turn_off=asked.append)) as client:
        with bot._lock:
            r = client.post("/api/pi/shut-down")
        assert r.status_code == 409 and "busy" in r.json()["error"] and not asked
        bot.check_levels()  # and the bot works on


def test_when_the_pi_refuses_the_bot_carries_on(bot):
    def refuse(_restart):
        raise TurnOffError("a password is required")
    with TestClient(create_app(bot, turn_off=refuse)) as client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        r = client.post("/api/pi/shut-down")
        assert r.status_code == 500 and "a password is required" in r.json()["detail"]
        assert ws.receive_json()["type"] == "turning_off"
        assert ws.receive_json()["type"] == "status"  # closes the pop-up again
        bot.check_levels()


def test_a_simulated_copy_has_no_buttons_and_refuses(bot):
    with TestClient(create_app(bot)) as client:
        assert "/api/pi/" not in client.get("/admin").text
        assert client.post("/api/pi/shut-down").status_code == 404
        assert client.post("/api/pi/restart").status_code == 404
    bot.check_levels()


def test_the_server_never_offers_it_with_simulated_pumps(tmp_path, monkeypatch):
    # Even on a Pi: the simulated copy beside the real bot must not turn the real one off.
    given = {}

    class StopHereError(Exception):
        pass

    def fake_app(*_args, **kwargs):
        given.update(kwargs)
        raise StopHereError
    monkeypatch.setattr(server, "on_a_pi", lambda: True)
    monkeypatch.setattr("bartendro.web.create_app", fake_app)
    with pytest.raises(StopHereError):
        server.main(["--sim", "3", "--db", str(tmp_path / "sim.db")])
    assert given["turn_off"] is None


def test_the_command(monkeypatch):
    ran = []

    def run(args, **_kwargs):
        ran.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")
    run_with(monkeypatch, run)
    turn_off()
    turn_off(restart=True)
    assert ran == [["sudo", "-n", "/usr/bin/systemctl", "poweroff"], ["sudo", "-n", "/usr/bin/systemctl", "reboot"]]
    run_with(monkeypatch, lambda args, **_: subprocess.CompletedProcess(args, 1, "", "sudo: a password is required\n"))
    with pytest.raises(TurnOffError, match="password is required"):
        turn_off()


def test_the_installer_allows_exactly_these_commands():
    rule = next(line for line in INSTALLER.read_text().splitlines() if "NOPASSWD" in line)
    allowed = rule.split("NOPASSWD: ")[1].split('"')[0].split(", ")
    assert allowed == [" ".join(SHUT_DOWN), " ".join(RESTART)]


def test_only_on_a_raspberry_pi(tmp_path):
    model = tmp_path / "model"
    assert not on_a_pi(model)
    model.write_text("Raspberry Pi 3 Model B Plus Rev 1.3\0")
    assert on_a_pi(model)


def test_closing_twice_is_refused(bot):
    bot.close({"type": "turning_off", "restart": False})
    with pytest.raises(BusyError):
        bot.close({"type": "turning_off", "restart": False})
