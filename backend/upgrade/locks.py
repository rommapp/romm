"""Database locks that outlast a killed client for as long as its statement runs."""

import hashlib

import sqlalchemy as sa


def lock_name(purpose: str, database: str | None) -> str:
    """A MariaDB/MySQL lock name, which is server-wide, so it names the database."""
    return f"romm_{purpose}_{hashlib.sha256(str(database).encode()).hexdigest()[:16]}"


def lock_key(purpose: str) -> int:
    """A PostgreSQL advisory lock key, which is already local to the database."""
    digest = hashlib.sha256(f"romm {purpose}".encode()).digest()
    return int.from_bytes(digest[:4]) >> 1


def take_migration_lock(conn: sa.Connection) -> None:
    """Mark this session as the one migrating, so an undo can find and stop it."""
    if conn.dialect.name == "postgresql":
        sql = f"SELECT pg_try_advisory_lock({lock_key('migrate')})"
    else:
        sql = f"SELECT GET_LOCK('{lock_name('migrate', conn.engine.url.database)}', 0)"
    conn.exec_driver_sql(sql).close()
    # The lock belongs to the session, and Alembic opens its own transaction.
    conn.rollback()
