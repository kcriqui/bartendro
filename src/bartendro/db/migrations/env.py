"""Alembic environment. Run through bartendro.db.upgrade() (or `bartendro-db upgrade`), which
passes the engine in; there is no alembic.ini.

New migration after changing models.py (from the repo root):
    bartendro-db --db scratch.db revision -m "what changed"

SQLite can't ALTER most things, so migrations rebuild tables (batch mode: copy, drop, rename).
Dropping a table that other tables point at must not trip foreign keys (or cascade-delete
rows), so enforcement is off while migrating - SQLite's documented procedure - and the
foreign keys are checked before committing. All migrations run in one transaction
(make_engine emits a real BEGIN), so a failure leaves the database as it was.

Enforcement must be back on afterwards: this connection goes back to the pool and the app runs
on it. SQLite ignores the PRAGMA inside a transaction, so the one left open here is ended first
(until 2026-12-15 it wasn't, the app ran with references unenforced, and deleting a drink that
had been poured left rows pointing at nothing). Rows like that are repaired before migrating,
the way the references' own ON DELETE rules would have; only a reference the migration itself
breaks stops the upgrade.
"""

import logging

from alembic import context

from bartendro.db.models import Base

log = logging.getLogger("bartendro.db")
config = context.config
engine = config.attributes["engine"]


def broken_references(conn) -> set[tuple]:
    """(table, rowid, table referred to, number of the foreign key) per row pointing at nothing."""
    return {tuple(row) for row in conn.exec_driver_sql("PRAGMA foreign_key_check")}


def repair_references(conn) -> set[tuple]:
    """Do what each broken reference's ON DELETE rule says (SET NULL: clear it; CASCADE: delete
    the row). Returns what is left: references with no rule."""
    for _ in range(5):  # a deleted row can leave others pointing at it
        broken = broken_references(conn)
        fixed = 0
        for table, rowid, parent, fk in sorted(broken, key=str):
            keys = [r for r in conn.exec_driver_sql(f'PRAGMA foreign_key_list("{table}")') if r[0] == fk]
            rule = keys[0][6].upper() if keys and rowid is not None else ""
            if rule == "SET NULL":
                sets = ", ".join(f'"{r[3]}" = NULL' for r in keys)
                conn.exec_driver_sql(f'UPDATE "{table}" SET {sets} WHERE rowid = ?', (rowid,))
            elif rule == "CASCADE":
                conn.exec_driver_sql(f'DELETE FROM "{table}" WHERE rowid = ?', (rowid,))
            else:
                continue
            fixed += 1
            log.warning("repaired a broken reference: %s row %s pointed at a %s that is gone (%s)",
                        table, rowid, parent, rule.lower())
        if not fixed:
            return broken
    return broken_references(conn)

with engine.connect() as connection:
    raw = connection.connection.driver_connection  # sqlite3 connection, outside any transaction
    raw.execute("PRAGMA foreign_keys=OFF")         # can't be changed inside a transaction
    try:
        # left over by a migration that failed half way under an older version of this file
        for (name,) in raw.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                   "AND name LIKE '\\_alembic\\_tmp\\_%' ESCAPE '\\'").fetchall():
            raw.execute(f'DROP TABLE "{name}"')
        context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
        with context.begin_transaction():
            before = repair_references(connection)
            for table, rowid, parent, _fk in sorted(before, key=str):
                log.warning("broken reference left alone: %s row %s points at a %s that is gone",
                            table, rowid, parent)
            context.run_migrations()
            # rows keep their rowid through a batch rebuild (INSERT ... SELECT of every column
            # of tables with an integer primary key), so what was broken before compares equal
            problems = sorted(broken_references(connection) - before, key=str)
            if problems:
                raise RuntimeError(f"migration left broken references: {problems[:5]}")
        if connection.in_transaction():
            connection.commit()  # the repairs, when there was nothing to migrate
    finally:
        if connection.in_transaction():
            connection.rollback()  # or the PRAGMA below is ignored
        raw.execute("PRAGMA foreign_keys=ON")
    if raw.execute("PRAGMA foreign_keys").fetchone()[0] != 1:  # not in the finally: would hide an error
        raise RuntimeError("could not switch foreign key enforcement back on")
