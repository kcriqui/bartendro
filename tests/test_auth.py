"""The optional admin password (web/auth.py)."""

import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from bartendro import dbcli
from bartendro.bot import Bot
from bartendro.db import open_db, options
from bartendro.hw.driver import Driver
from bartendro.hw.simulator import SimBus
from bartendro.web import auth, create_app

# What works without logging in. A new route that isn't here must be behind the login.
OPEN = {
    "/", "/menu/{slug}", "/drink/{drink_id}", "/shots", "/lucky", "/manifest.webmanifest", "/robots.txt",
    "/generate_204", "/gen_204", "/hotspot-detect.html", "/library/test/success.html", "/connecttest.txt",
    "/ncsi.txt", "/success.txt", "/canonical.html",  # what phones ask a new Wi-Fi
    "/admin/login", "/admin/logout",
    "/api/status", "/api/reset", "/api/drink/{drink_id}/plan", "/api/drink/{drink_id}/make",
    "/api/shot/{number}", "/api/continue", "/api/cancel-pour",
    "/sim", "/api/sim/{number}/jam", "/api/sim/{number}/level",  # simulated pumps only
}


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "WRONG_GUESS_SECONDS", 0)
    monkeypatch.setattr(SimBus, "time_scale", 1000.0)
    sessions = open_db(tmp_path / "auth.db")
    bus = SimBus.with_dispensers(3)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, sessions)
    b.start()
    return lambda **kw: (create_app(b, "Testbot", **kw), sessions)


@pytest.fixture
def web(make_app):
    app, sessions = make_app()
    with TestClient(app, follow_redirects=False) as client:
        yield app, client, sessions


def set_password(sessions, password):
    with sessions() as s:
        options.set_password(s, password)
        s.commit()


def log_in(client, password, **more):
    return client.post("/admin/login", data={"password": password, **more})


def all_routes(app):
    """(method, path as declared, path to ask for) of every page and API call."""
    for route in _flat(app.routes):
        for method in route.methods - {"HEAD"}:
            yield method, route.path, re.sub(r"\{action\}", "delete", re.sub(r"\{\w+_?(id)?\}", "1", route.path))


def _flat(routes):
    for r in routes:
        if isinstance(r, APIRoute):
            yield r
        elif hasattr(r, "original_router"):  # newer FastAPI keeps included routers whole
            yield from _flat(r.original_router.routes)


def test_no_password_everything_is_open(web):
    _, client, _ = web
    for page in ("/admin", "/admin/drinks", "/admin/options", "/admin/log", "/admin/parties", "/admin/plan"):
        r = client.get(page)
        assert r.status_code == 200 and "Log out" not in r.text
    assert client.post("/api/levels/read").status_code == 200
    assert client.get("/admin/login").headers["location"] == "/admin"  # nothing to log in to


def test_with_a_password_only_the_guests_part_is_open(web):
    app, client, sessions = web
    set_password(sessions, "a test word")
    paths = {path for _, path, _ in all_routes(app)}
    assert paths >= OPEN - {"/sim"} and len(paths - OPEN) > 25  # the list is of real routes, and all were found
    for method, path, url in all_routes(app):
        r = client.request(method, url)
        if path in OPEN:
            assert (r.status_code != 401 or path == "/admin/login") and "/admin/login" not in r.headers.get("location", ""), path
        elif path.startswith("/admin"):
            assert r.status_code == 303 and r.headers["location"].startswith("/admin/login?next=/admin"), path
        else:
            assert r.status_code == 401 and "Log in" in r.json()["detail"], path
    assert client.post("/admin/drink/1/toggle/enabled", headers={"content-type": "application/json"}).status_code == 401


def test_log_in_and_out(web):
    _, client, sessions = web
    set_password(sessions, "a test word")
    r = client.get("/admin/log?days=3")
    assert client.get(r.headers["location"]).text.count('value="/admin/log?days=3"') == 1

    r = log_in(client, "wrong")
    assert r.status_code == 401 and "not the password" in r.text and "set-cookie" not in r.headers
    assert client.get("/admin").status_code == 303

    r = log_in(client, "a test word", next="/admin/log?days=3")
    assert r.status_code == 303 and r.headers["location"] == "/admin/log?days=3"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "a test word" not in cookie
    assert "Log out" in client.get("/admin").text
    assert client.post("/api/levels/read").status_code == 200

    client.post("/admin/logout")
    assert client.get("/admin").status_code == 303


@pytest.mark.parametrize("elsewhere", ["https://example.com", "//example.com", "/administrator", "/", "/adm\\x"])
def test_login_never_leads_to_another_site(web, elsewhere):
    _, client, sessions = web
    set_password(sessions, "a test word")
    assert log_in(client, "a test word", next=elsewhere).headers["location"] == "/admin"


@pytest.mark.parametrize("cookie", ["", "x", ".", "99999999999.", "99999999999.abc", "\u00b2.abc", "9" * 5000 + ".a"])
def test_made_up_cookies(web, cookie):
    _, client, sessions = web
    set_password(sessions, "a test word")
    r = client.get("/admin", headers={"cookie": f"{auth.LOGIN_COOKIE}={cookie}".encode()})
    assert r.status_code == 303


def test_login_runs_out_and_its_date_cant_be_changed(web, monkeypatch):
    _, client, sessions = web
    set_password(sessions, "a test word")
    log_in(client, "a test word")
    cookie = client.cookies[auth.LOGIN_COOKIE]
    now = auth.time.time()
    monkeypatch.setattr(auth.time, "time", lambda: now + auth.LOGIN_HOURS * 3600 + 5)
    client.cookies.clear()
    for value in (cookie, f"{int(now) + 10**6}.{cookie.partition('.')[2]}"):
        assert client.get("/admin", headers={"cookie": f"{auth.LOGIN_COOKIE}={value}"}).status_code == 303


def test_set_change_and_remove_from_the_options_page(web):
    app, client, sessions = web
    r = client.post("/admin/password", data={"password": "one", "again": "two"})
    assert "differ" in r.headers["location"]
    assert client.get("/admin").status_code == 200  # still none

    r = client.post("/admin/password", data={"password": "one", "again": "one"})
    assert client.get(r.headers["location"]).status_code == 200  # whoever set it stays logged in
    page = client.get("/admin/options").text
    with sessions() as s:
        assert options.get(s, "login_password_hash") not in page and "scrypt" not in page
    other = TestClient(app, follow_redirects=False)
    assert other.get("/admin").status_code == 303
    assert other.post("/admin/password", data={"password": "", "again": ""}).status_code == 303
    assert other.get("/admin").status_code == 303  # that didn't remove it
    log_in(other, "one")
    assert other.get("/admin").status_code == 200

    client.post("/admin/password", data={"password": "two", "again": "two"})
    assert client.get("/admin").status_code == 200
    assert other.get("/admin").status_code == 303  # a new password logs the others out

    client.post("/admin/options", data={"drink_size": "160"})  # saving the options leaves it alone
    assert other.get("/admin").status_code == 303

    client.post("/admin/password", data={"password": "", "again": ""})
    assert other.get("/admin").status_code == 200


def test_one_guess_at_a_time(web):
    _, client, sessions = web
    set_password(sessions, "a test word")
    with auth._checking:
        assert log_in(client, "a test word").status_code == 429
    assert log_in(client, "a test word").status_code == 303


def test_a_public_copy_cant_be_locked_by_a_visitor(make_app):
    app, sessions = make_app(allow_uploads=False)
    with TestClient(app) as client:
        assert "New password" not in client.get("/admin/options").text
        assert client.post("/admin/password", data={"password": "x", "again": "x"}).status_code == 403
    with sessions() as s:
        assert options.get(s, "login_password_hash") == ""


def test_set_password_command(tmp_path, monkeypatch, capsys):
    db = tmp_path / "cli.db"

    def run(*typed):
        answers = iter(typed)
        monkeypatch.setattr(dbcli.getpass, "getpass", lambda _prompt: next(answers))
        code = dbcli.main(["--db", str(db), "set-password"])
        with open_db(db)() as s:
            return code, bool(options.get(s, "login_password_hash")), options.check_password(s, "one")

    assert run("one", "one") == (0, True, True)
    assert run("two", "too") == (1, True, True)
    assert run("", "") == (0, False, False)
    assert "Admin is open" in capsys.readouterr().out
