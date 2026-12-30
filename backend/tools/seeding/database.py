from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import Connection, Table, func, insert, select
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.pool import ConnectionPoolEntry
from tools.seeding.problems import step

from handler.database.base_handler import sync_engine
from models.base import BaseModel

Insert = Callable[..., None]


def table(name: str) -> Table:
    return BaseModel.metadata.tables[name]


def next_id(conn: Connection, name: str) -> int:
    return (conn.scalar(select(func.max(table(name).c.id))) or 0) + 1


def bulk_insert(
    conn: Connection,
    model: type[BaseModel] | Table,
    rows: list[dict[str, Any]],
    chunk: int = 1000,
) -> None:
    """Insert rows as multi-VALUES statements.

    Not `executemany`: MariaDB Connector/Python's bulk path silently drops all
    but the first row when a column mixes NULL and non-NULL across the batch,
    which most of these tables do (optional provider ids, hashes, covers).
    One statement per chunk keeps the speed without that failure mode.
    """
    if not rows:
        return
    name = model.name if isinstance(model, Table) else model.__tablename__
    with step(f"inserting {len(rows)} rows into {name}"):
        for i in range(0, len(rows), chunk):
            conn.execute(insert(model).values(rows[i : i + chunk]))


def pin_utc_listener(
    postgresql: bool,
) -> Callable[[DBAPIConnection, ConnectionPoolEntry], None]:
    """A connect listener pinning sessions to UTC, so timestamps never hit a DST gap."""

    def listener(dbapi_conn: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
        cur = dbapi_conn.cursor()
        try:
            cur.execute(
                "SET TIME ZONE 'UTC'" if postgresql else "SET time_zone = '+00:00'"
            )
        finally:
            cur.close()
        # PostgreSQL's SET is transactional: the pool's rollback on return would undo it.
        dbapi_conn.commit()

    return listener


def advance_sequences(conn: Connection, models: Iterable[type[BaseModel]]) -> None:
    """Move each PostgreSQL id sequence past the explicit ids inserted here."""
    # Unlike AUTO_INCREMENT, a sequence ignores explicit ids. The sequence's own
    # last value keeps this from moving it back past ids the app already drew.
    from sqlalchemy import text

    for model in models:
        t = model.__tablename__
        # nosec B608 - table names come from the script's own models, not user input
        conn.execute(
            text(
                "SELECT setval(s.seq, GREATEST("  # nosec B608
                f"(SELECT COALESCE(MAX(id), 0) FROM {t}),"
                " COALESCE(pg_sequence_last_value(s.seq), 0)) + 1, false)"
                f" FROM (SELECT CAST(pg_get_serial_sequence('{t}', 'id') AS regclass)"
                " AS seq) AS s"
            )
        )


# The tables this script populates. roms_metadata and sibling_roms are views.
SEEDED_TABLES = (
    "play_sessions",
    "device_save_sync",
    "sync_sessions",
    "client_tokens",
    "collections_roms",
    "smart_collections",
    "collections",
    "rom_notes",
    "rom_user",
    "screenshots",
    "snapshots",
    "states",
    "saves",
    "track_meta",
    "rom_files",
    "roms",
    "firmware",
    "devices",
    "users",
    "platforms",
)


def _seed_tables(conn: Connection) -> list[str]:
    """The seeded tables plus every table whose foreign keys lead to one of them."""
    from sqlalchemy import inspect

    inspector = inspect(conn)
    referrers: dict[str, set[str]] = {}
    for name in inspector.get_table_names():
        for fk in inspector.get_foreign_keys(name):
            referrers.setdefault(fk["referred_table"], set()).add(name)

    tables = set(SEEDED_TABLES)
    pending = list(tables)
    while pending:
        for name in referrers.get(pending.pop(), set()) - tables:
            tables.add(name)
            pending.append(name)
    return sorted(tables)


def wipe(conn: Connection, postgresql: bool) -> None:
    """Empty the seeded tables with TRUNCATE, far faster than DELETE on a big library."""
    from sqlalchemy import text

    # TRUNCATE skips ON DELETE CASCADE, so the tables a cascade would have
    # emptied are truncated too.
    tables = _seed_tables(conn)
    print("Wiping existing rows from %d tables..." % len(tables))
    # nosec B608 - table names come from the database's own catalog, not user input
    if postgresql:
        conn.execute(text(f"TRUNCATE {', '.join(tables)}"))  # nosec B608
        return
    conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    try:
        for t in tables:
            conn.execute(text(f"TRUNCATE TABLE {t}"))  # nosec B608
    finally:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))


def analyze(postgresql: bool) -> None:
    """Refresh the planner statistics, which bulk inserts leave stale."""
    from sqlalchemy import text

    started = time.time()
    with sync_engine.connect() as conn:
        tables = _seed_tables(conn)
        print(f"Analyzing {len(tables)} tables...", flush=True)
        # nosec B608 - table names come from the database's own catalog, not user input
        if postgresql:
            conn.execute(text(f"ANALYZE {', '.join(tables)}"))  # nosec B608
        else:
            # MariaDB and MySQL answer with a status row per table.
            conn.execute(
                text(f"ANALYZE TABLE {', '.join(tables)}")
            ).fetchall()  # nosec B608
        conn.commit()
    print(f"  analyzed in {time.time() - started:.1f}s")
