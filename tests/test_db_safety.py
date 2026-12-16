"""The database under the running app: references stay enforced, a database damaged while
they weren't still opens, and a pour that ends while a page loads doesn't lock anything."""

import sqlite3
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text

from bartendro import bot as bot_mod
from bartendro import db as db_mod
from bartendro.bot import Bot, State
from bartendro.db import open_db
from bartendro.db.importer import import_legacy
from bartendro.db.models import Dispenser, Drink, Ingredient, Party, PartyDrink, PourLog
from bartendro.dbcli import main as dbcli
from bartendro.hw.driver import Driver
from bartendro.hw.simulator import SimBus
from bartendro.web import create_app

DEFAULT_DB = Path(__file__).parent.parent / "ui" / "bartendro.db.default"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(SimBus, "time_scale", 1000.0)
    monkeypatch.setattr(bot_mod, "LED_DONE_SECONDS", 0.01)


def make_bot(sessions) -> Bot:
    bus = SimBus.with_dispensers(15)
    driver = Driver(bus.serial, bus.router)
    driver.discover()
    b = Bot(driver, sessions)
    b.start()
    return b


def filled(path):
    sessions = open_db(path)
    with sessions() as s:
        import_legacy(DEFAULT_DB, s)
    return sessions


def pragma(sessions, name):
    with sessions() as s:
        return s.execute(text(f"PRAGMA {name}")).scalar()


# ----------------------------------------------------------------- references

def test_foreign_keys_are_enforced_after_opening(tmp_path):
    # The migration code switches them off and on again; "on" used to be ignored (a transaction
    # was still open), and the app then ran on that connection with them off.
    path = tmp_path / "a.db"
    assert pragma(open_db(path), "foreign_keys") == 1  # a new database
    sessions = open_db(path)  # the next start
    assert pragma(sessions, "foreign_keys") == 1
    with sessions() as a, sessions() as b:  # and on every pooled connection
        assert a.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert b.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_deleting_a_poured_drink_leaves_nothing_dangling_and_the_bot_restarts(tmp_path):
    path = tmp_path / "bot.db"
    sessions = filled(path)
    b = make_bot(sessions)
    with sessions() as s:
        drink = s.scalar(select(Drink.id).where(Drink.name == "Black Russian"))
        party = Party(name="Test")
        s.add(party)
        s.flush()
        s.add(PartyDrink(party_id=party.id, drink_id=drink))
        s.commit()
    b.make_drink(drink)
    with TestClient(create_app(b, "Testbot")) as client:
        assert client.post(f"/admin/drink/{drink}", data={"delete": "1"}).status_code in (200, 303)
    with sessions() as s:
        assert s.scalars(select(PourLog)).one().drink_id is None  # the pour stays in the stats
        assert s.scalars(select(PartyDrink)).all() == []
        assert s.execute(text("PRAGMA foreign_key_check")).all() == []
    sessions = open_db(path)  # the next start
    assert make_bot(sessions).state is State.READY


def test_deleting_an_ingredient_that_was_poured_as_a_shot(tmp_path):
    sessions = filled(tmp_path / "bot.db")
    b = make_bot(sessions)
    with sessions() as s:
        spare = Ingredient(name="Spare Rum", abv=40)
        s.add(spare)
        s.flush()
        s.get(Dispenser, 15).ingredient_id = spare.id
        s.commit()
        spare_id = spare.id
    b.shot(15)
    with sessions() as s:
        s.get(Dispenser, 15).ingredient_id = None
        s.commit()
    with TestClient(create_app(b, "Testbot")) as client:
        assert client.post(f"/admin/ingredient/{spare_id}", data={"delete": "1"},
                           follow_redirects=False).status_code == 303
    with sessions() as s:
        assert s.get(Ingredient, spare_id) is None
        assert s.scalars(select(PourLog)).one().ingredient_id is None


def test_a_database_with_dangling_rows_is_repaired_at_the_next_start(tmp_path, caplog):
    # what deleting a poured drink left behind while the references weren't enforced
    path = tmp_path / "bot.db"
    sessions = filled(path)
    with sessions() as s:
        drink = s.scalar(select(Drink.id).where(Drink.name == "Black Russian"))
        party = Party(name="Test")
        s.add(party)
        s.flush()
        s.add_all([PartyDrink(party_id=party.id, drink_id=drink), PourLog(drink_id=drink, size_ml=150)])
        s.commit()
    sessions.kw["bind"].dispose()
    raw = sqlite3.connect(path)
    raw.execute("DELETE FROM drink WHERE id = ?", (drink,))  # no enforcement on this connection
    raw.commit()
    raw.close()
    with caplog.at_level("WARNING"):
        sessions = open_db(path)  # used to raise "migration left broken references", every start
    assert "broken reference" in caplog.text
    with sessions() as s:
        assert s.execute(text("PRAGMA foreign_key_check")).all() == []
        assert s.scalars(select(PourLog)).one().drink_id is None
        assert s.scalars(select(PartyDrink)).all() == []
        assert s.scalar(select(Drink.id).where(Drink.name == "White Russian")) is not None


# ------------------------------------------------------------------- locking

def test_a_pour_that_ends_while_a_page_loads_is_logged_at_once(tmp_path):
    # A page handler holds a read on one connection and asks for a second (page() does) while
    # the pour thread commits the pour log. In rollback-journal mode neither could move for 5 s,
    # then the commit failed: no log row, the bot in ERROR, the page a 500.
    sessions = filled(tmp_path / "bot.db")
    assert pragma(sessions, "journal_mode") == "wal"
    done = {}

    def log_the_pour():
        t0 = time.monotonic()
        try:
            with sessions() as s:
                s.add(PourLog(size_ml=100))
                s.commit()
            done["pour"] = time.monotonic() - t0
        except Exception as e:  # noqa: BLE001
            done["error"] = e

    with sessions() as page:
        page.scalars(select(Drink)).first()  # the handler's read is open
        t = threading.Thread(target=log_the_pour)
        t.start()
        time.sleep(0.2)  # the commit is waiting for the reader (or, now, done)
        with sessions() as second:
            assert second.scalars(select(Drink)).first() is not None
        t.join(10)
    assert "error" not in done and done["pour"] < 1.0


def test_a_pour_that_cant_be_logged_is_still_a_poured_drink(tmp_path, monkeypatch, caplog):
    sessions = filled(tmp_path / "bot.db")
    b = make_bot(sessions)
    events = []
    b.subscribe(events.append)

    def full(*a, **kw):
        raise OSError("database or disk is full")
    monkeypatch.setattr(bot_mod, "PourLog", full)
    with sessions() as s:
        drink = s.scalar(select(Drink.id).where(Drink.name == "Black Russian"))
    b.make_drink(drink)
    assert b.state is State.READY and "done" in [e["type"] for e in events]
    assert "could not log the pour" in caplog.text


def test_a_failed_commit_does_not_break_the_next_one(tmp_path):
    sessions = open_db(tmp_path / "a.db")
    fail = [True]

    @event.listens_for(sessions.kw["bind"], "commit")
    def _fail(_conn):
        if fail[0]:
            fail[0] = False
            raise OSError("disk I/O error")  # the COMMIT never reaches SQLite: its transaction stays open

    with pytest.raises(OSError), sessions() as s:
        s.add(PourLog(size_ml=1))
        s.commit()
    # SQLAlchemy counts that transaction as over and hands the connection back as it is:
    # BEGIN on it used to fail, "cannot start a transaction within a transaction"
    with sessions() as s:
        s.add(PourLog(size_ml=2))
        s.commit()
        assert [row.size_ml for row in s.scalars(select(PourLog))] == [2]


# ------------------------------------------------------------ copies of the file

def test_copying_a_database_that_is_in_use(tmp_path):
    src, dst = tmp_path / "live.db", tmp_path / "copy.db"
    sessions = filled(src)
    with sessions() as s:
        s.add(PourLog(size_ml=42))
        s.commit()
        assert src.with_name("live.db-wal").exists()  # the last commits are in here, not in live.db
        dst.write_bytes(b"old copy")
        dst.with_name("copy.db-wal").write_bytes(b"stale")  # left by a copy that was killed
        db_mod.copy_database(src, dst)
    assert not dst.with_name("copy.db-wal").exists()
    with sqlite3.connect(dst) as raw:
        assert raw.execute("SELECT size_ml FROM pour_log").fetchall() == [(42.0,)]
        assert raw.execute("PRAGMA journal_mode").fetchone() == ("delete",)  # one plain file


def test_copying_a_database_onto_itself_is_refused(tmp_path, capsys):
    # it used to delete the destination first: the database was gone
    src, link = tmp_path / "bot.db", tmp_path / "same.db"
    filled(src).kw["bind"].dispose()
    link.symlink_to(src)
    for dst in (src, tmp_path / "." / "bot.db", link):
        with pytest.raises(OSError, match="is the database itself"):
            db_mod.copy_database(src, dst)
    assert dbcli(["--db", str(src), "backup", str(src)]) == 2
    assert "is the database itself" in capsys.readouterr().err
    with sqlite3.connect(src) as raw:
        assert raw.execute("SELECT count(*) FROM drink").fetchone()[0] > 10


def test_a_copy_that_fails_keeps_the_old_copy(tmp_path):
    src, dst = tmp_path / "broken.db", tmp_path / "backup.db"
    src.write_bytes(b"not a database " * 500)
    filled(dst).kw["bind"].dispose()
    with pytest.raises(sqlite3.Error):
        db_mod.copy_database(src, dst)
    with sqlite3.connect(dst) as raw:
        assert raw.execute("SELECT count(*) FROM drink").fetchone()[0] > 10
    assert sorted(f.name for f in tmp_path.iterdir() if "partial" in f.name) == []


def test_dbcli_backup(tmp_path, capsys):
    src, dst = tmp_path / "bot.db", tmp_path / "out" / "backup.db"
    filled(src)
    dst.parent.mkdir()
    assert dbcli(["--db", str(src), "backup", str(dst)]) == 0
    assert "backup.db" in capsys.readouterr().out
    with sqlite3.connect(dst) as raw:
        assert raw.execute("SELECT count(*) FROM drink").fetchone()[0] > 10
    assert dbcli(["--db", str(tmp_path / "nothing.db"), "backup", str(dst)]) == 2


def test_copying_from_a_folder_that_cant_be_written(tmp_path):
    folder = tmp_path / "image"
    folder.mkdir()
    filled(folder / "demo.db").kw["bind"].dispose()  # a write-ahead-log database, closed
    folder.chmod(0o555)
    try:
        db_mod.copy_database(folder / "demo.db", tmp_path / "copy.db")
    finally:
        folder.chmod(0o755)
    with sqlite3.connect(tmp_path / "copy.db") as raw:
        assert raw.execute("SELECT count(*) FROM drink").fetchone()[0] > 10
