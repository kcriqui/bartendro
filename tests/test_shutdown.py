"""Stopping the real server (as systemd does: SIGTERM) with a browser connected."""

import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from websockets.sync.client import connect

DEMO_DB = Path(__file__).parent.parent / "deploy" / "demo-bot.db"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    port = free_port()
    db = tmp_path / "bot.db"
    proc = subprocess.Popen(
        [sys.executable, "-m", "bartendro.web.server", "--sim", "15", "--start-from", str(DEMO_DB),
         "--db", str(db), "--port", str(port), "--host", "127.0.0.1", "--no-uploads"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(150):
            try:
                urllib.request.urlopen(f"{url}/api/status", timeout=1).read()
                break
            except OSError:
                assert proc.poll() is None, proc.stdout.read()
                time.sleep(0.1)
        else:
            raise AssertionError("the server didn't start")
        yield proc, url, port, db
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(10)


def stop(proc, within: float) -> float:
    t0 = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(within)
    except subprocess.TimeoutExpired:
        raise AssertionError(f"still running {within} s after SIGTERM") from None
    return time.monotonic() - t0


def test_the_service_stops_at_once_with_browsers_connected(server):
    # It used to wait for the WebSocket handlers for ever: every restart on the Pi ran into
    # systemd's 30 s limit and was killed.
    proc, _url, port, _db = server
    with connect(f"ws://127.0.0.1:{port}/ws") as ws, connect(f"ws://127.0.0.1:{port}/ws/sim") as sim:
        assert '"status"' in ws.recv(timeout=5) and '"pumps"' in sim.recv(timeout=5)
        assert stop(proc, within=10) < 8
    assert proc.returncode == 0


def test_stopping_mid_pour_waits_for_the_drink_and_logs_it(server):
    proc, url, port, db = server
    with sqlite3.connect(f"{DEMO_DB.resolve().as_uri()}?mode=ro", uri=True) as raw:
        margarita = raw.execute("SELECT id FROM drink WHERE name = 'Margarita'").fetchone()[0]
    with connect(f"ws://127.0.0.1:{port}/ws") as ws:
        ws.recv(timeout=5)
        req = urllib.request.Request(f"{url}/api/drink/{margarita}/make", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        assert urllib.request.urlopen(req, timeout=5).status == 202  # a Margarita: about 10 s
        time.sleep(1.5)
        took = stop(proc, within=28)
    out = proc.stdout.read()
    assert proc.returncode == 0, out
    assert 2 < took < 25 and "poured Margarita" in out
    with sqlite3.connect(db) as raw:
        assert raw.execute("SELECT count(*) FROM pour_log WHERE drink_id = ?", (margarita,)).fetchone()[0] == 1
