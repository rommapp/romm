"""Checks an upgraded database with the new code before the upgrade is accepted."""

import sys
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.orm import Session

from logger.logger import log
from models import load_all_models
from models.base import BaseModel
from upgrade.locks import take_migration_lock
from upgrade.store import Backup
from utils.database import get_db_url

# Rows a migration must never take away.
KEPT_TABLES = ("users", "platforms", "saves", "states", "screenshots", "collections")
SAMPLE = 200


def lost_rows(conn: sa.Connection, backup: Backup) -> list[str]:
    problems = []
    for table in KEPT_TABLES:
        before = backup.snapshot.tables.get(table)
        if before is None:
            continue
        after = conn.scalar(sa.select(sa.func.count()).select_from(sa.table(table)))
        if (after or 0) < before.rows:
            problems.append(f"{table} went from {before.rows} rows to {after}")
    return problems


def unreadable_models(session: Session) -> list[str]:
    """Models whose oldest or newest rows the new code cannot load."""
    problems = []
    for mapper in BaseModel.registry.mappers:
        keys = mapper.primary_key
        for order in (keys, [key.desc() for key in keys]):
            try:
                statement = sa.select(mapper.class_).order_by(*order).limit(SAMPLE)
                for _ in session.scalars(statement).unique():
                    pass
            except Exception as exc:
                session.rollback()
                problems.append(f"{mapper.class_.__name__} can't be read: {exc}")
                break
            finally:
                session.expunge_all()
    return problems


def main() -> int:
    backup = Backup.load(Path(sys.argv[1]))
    load_all_models()
    engine = sa.create_engine(get_db_url())
    with engine.connect() as conn, Session(conn) as session:
        take_migration_lock(conn)
        problems = lost_rows(conn, backup) + unreadable_models(session)
        roms = backup.snapshot.tables.get("roms")
        now = conn.scalar(sa.text("SELECT COUNT(*) FROM roms")) or 0
        if roms and now < roms.rows:
            log.info(f"{roms.rows - now} duplicate ROM entries were merged")
    for problem in problems:
        log.error(f"DataError: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
