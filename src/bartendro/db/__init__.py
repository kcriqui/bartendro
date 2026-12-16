"""SQLite database: open it, bring its schema up to date with Alembic, make sessions."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sqlite3
import threading
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, inspect
from sqlalchemy.orm import Session, sessionmaker

log = logging.getLogger(__name__)
MIGRATIONS = Path(__file__).parent / "migrations"


class Changes:
    """Tells when the database has changed, so what was worked out from it (the web app's
    drink lists) can be kept until then: version() is SQLite's own count of the commits that
    changed the file, by this program's pages and bot and by other programs alike
    (`bartendro-db load-recipes` while the bot runs).

    One kind of commit is left out on purpose: a row added to the pour log. Nothing on the menu
    comes from it, and it is written after every drink, just before the guest goes back to the
    menu. SQLite doesn't count the commits of the connection that asks, so quiet() gives a
    session on the very connection that version() asks on. Use it for the pour log only."""

    def __init__(self, sessions: sessionmaker[Session]):
        self._conn = sessions.kw["bind"].connect()  # ours for good: it never goes back to the pool
        self._raw = self._conn.connection.driver_connection
        self._lock = threading.Lock()  # one thread at a time on that connection

    def version(self) -> int:
        """A number that is different after the database changed (PRAGMA data_version)."""
        with self._lock:
            return self._raw.execute("PRAGMA data_version").fetchone()[0]

    @contextlib.contextmanager
    def quiet(self):
        """A session whose commits version() doesn't count."""
        with self._lock:
            try:
                with Session(self._conn) as s:
                    yield s
            finally:
                if self._raw.in_transaction:  # after a COMMIT that failed (see make_engine)
                    self._raw.rollback()


def make_engine(path: str | Path) -> Engine:
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        # Let SQLAlchemy run the transactions: Python's sqlite3 module otherwise skips BEGIN
        # before DDL, so a failed migration would leave a half-changed schema.
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    @event.listens_for(engine, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

    @event.listens_for(engine, "checkin")
    def _no_open_transaction(dbapi_conn, _record):
        # After a COMMIT that failed, SQLAlchemy counts the transaction as over and skips the
        # pool's rollback, but SQLite still has it open: the next BEGIN on this connection
        # would fail ("cannot start a transaction within a transaction").
        if dbapi_conn is not None and dbapi_conn.in_transaction:
            dbapi_conn.rollback()

    return engine


def remove_database(path: str | Path) -> None:
    """Delete a database file and what SQLite keeps beside it. A leftover -wal file next to a
    new database of the same name would be taken for that database's own."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def copy_database(src: str | Path, dst: str | Path) -> None:
    """Copy a database that may be in use to `dst` (replaced) as one plain file. A copy of
    just the file can miss the last commits (they are in <file>-wal) or catch it half-written.
    The copy is made beside `dst` and swapped in when it is complete, so what was at `dst` is
    still there if the copy fails."""
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        raise FileNotFoundError(f"{src} does not exist")
    if dst.exists() and src.samefile(dst):  # replacing it would delete the database
        raise shutil.SameFileError(f"{dst} is the database itself: give another file to copy it to")
    uri = src.resolve().as_uri()
    # In a folder we can't write to (a container image), SQLite can't read a write-ahead-log
    # database the normal way; nobody else can be writing it there either.
    how = "mode=ro" if os.access(src.resolve().parent, os.W_OK) else "immutable=1"
    partial = dst.with_name(dst.name + ".partial")
    remove_database(partial)  # left by a copy that was killed
    try:
        with contextlib.closing(sqlite3.connect(f"{uri}?{how}", uri=True)) as a, \
                contextlib.closing(sqlite3.connect(partial)) as b:
            a.backup(b)
            b.execute("PRAGMA journal_mode=DELETE")
        for suffix in ("-wal", "-shm", "-journal"):  # the old dst's: they'd be taken for the new one's
            Path(f"{dst}{suffix}").unlink(missing_ok=True)
        os.replace(partial, dst)
    finally:
        remove_database(partial)


def _alembic_config(engine: Engine):
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.attributes["engine"] = engine
    return cfg


def upgrade(engine: Engine, revision: str = "head") -> None:
    """Create the tables, or migrate an existing database to the current schema."""
    from alembic import command

    if "ingredient" not in inspect(engine).get_table_names() and \
            "booze" in inspect(engine).get_table_names():
        raise RuntimeError("this is an old (Python 2) bartendro.db - use `bartendro-db import` "
                           "to copy it into a new database instead")
    _write_ahead_log(engine)
    command.upgrade(_alembic_config(engine), revision)


def _write_ahead_log(engine: Engine) -> None:
    """Switch the database file to SQLite's write-ahead log (the file remembers it): readers and
    the one writer then don't block each other. In the default mode a page that was loading
    when a pour ended could lock the pour-log commit out for 5 s, after which the commit failed
    (page handlers read on two connections at once). The last commits live in <file>-wal until
    SQLite folds them in: copy a database with copy_database(), not by copying the file."""
    with engine.connect() as conn:
        raw = conn.connection.driver_connection  # outside any transaction
        try:
            mode = raw.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        except sqlite3.OperationalError as e:
            mode = f"unchanged ({e})"
        if mode != "wal":  # a file system that can't do it: works as before, with the old risk
            log.warning("database journal mode is %s, not wal", mode)


def current_revision(engine: Engine) -> str | None:
    from alembic.runtime.migration import MigrationContext

    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def open_db(path: str | Path, migrate: bool = True) -> sessionmaker[Session]:
    """Open (creating if needed) the database at `path` and return a session factory."""
    engine = make_engine(path)
    if migrate:
        upgrade(engine)
    return sessionmaker(engine)
