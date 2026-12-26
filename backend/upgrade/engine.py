"""What the runner needs from a database engine, whichever one it is."""

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from upgrade.archive import TableDigest

# Written before the first migration and dropped after the last step, so a
# database that was swapped or restored by hand is never mistaken for ours.
MARKER_TABLE = "romm_upgrade_marker"

# Tables an older release or a killed revision left, which no model declares.
RETIRED_TABLES = frozenset({"alembic_version"})
LEFTOVER_PREFIXES = ("_alembic_tmp_",)

type Progress = Callable[[int, int], None]


@dataclass
class Snapshot:
    """What a backup holds: enough to prove a restore brought all of it back."""

    tables: dict[str, TableDigest] = field(default_factory=dict)
    ddl: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def content_equals(self, other: Snapshot) -> bool:
        return not self.differences(other)

    def differences(self, other: Snapshot) -> list[str]:
        found = []
        for name in sorted(self.tables.keys() | other.tables.keys()):
            mine, theirs = self.tables.get(name), other.tables.get(name)
            if mine is None or theirs is None:
                found.append(f"table {name} is only on one side")
            elif mine != theirs:
                found.append(f"table {name}: {mine.rows} rows against {theirs.rows}")
        return found

    def ddl_differences(self, other: Snapshot) -> list[str]:
        return [
            name
            for name in sorted(self.ddl.keys() | other.ddl.keys())
            if self.ddl.get(name) != other.ddl.get(name)
        ]


def ddl_hash(ddl: str) -> str:
    return hashlib.blake2b(ddl.encode(), digest_size=16).hexdigest()


class Engine(ABC):
    """Backup, restore and locking for one database engine."""

    def __init__(self, engine: sa.Engine, own_tables: frozenset[str]) -> None:
        self.engine = engine
        self.own_tables = own_tables | RETIRED_TABLES

    def owns(self, table: str) -> bool:
        """Whether RomM made this table, so an undo may drop it."""
        return table in self.own_tables or table.startswith(LEFTOVER_PREFIXES)

    @abstractmethod
    def size_bytes(self) -> int:
        """Roughly how many bytes of data the database holds, indexes left out."""

    @abstractmethod
    def dump(self, path: Path, progress: Progress | None = None) -> Snapshot:
        """Write the whole database to `path` from one consistent view of it."""

    @abstractmethod
    def snapshot(self, tables: frozenset[str] | None = None) -> Snapshot:
        """Digest the database as it is now, without writing it anywhere."""

    @abstractmethod
    def restore(self, path: Path, dumped: Snapshot) -> None:
        """Put the database back to what `path` holds. Safe to run again if killed."""

    @abstractmethod
    def end_stray_migration(self) -> None:
        """Stop a statement a killed migration left running on the server."""

    @abstractmethod
    def hold_lock(self) -> sa.Connection | None:
        """Take the one-upgrade-at-a-time lock, or None when another holder has it."""

    @abstractmethod
    def lift_limits(self, conn: sa.Connection) -> None:
        """Turn off server time limits a long copy would run into."""

    # Marker

    def read_marker(self) -> str | None:
        with self.engine.connect() as conn:
            if not sa.inspect(conn).has_table(MARKER_TABLE):
                return None
            row = conn.execute(
                sa.text(f"SELECT backup_id FROM {MARKER_TABLE}")  # nosec B608
            ).first()
            return str(row[0]) if row else None

    def write_marker(self, backup_id: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(sa.text(f"DROP TABLE IF EXISTS {MARKER_TABLE}"))
        with self.engine.begin() as conn:
            conn.execute(
                sa.text(
                    f"CREATE TABLE {MARKER_TABLE} (backup_id VARCHAR(100) PRIMARY KEY)"
                )
            )
            conn.execute(
                sa.text(f"INSERT INTO {MARKER_TABLE} VALUES (:id)"),  # nosec B608
                {"id": backup_id},
            )

    def drop_marker(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(sa.text(f"DROP TABLE IF EXISTS {MARKER_TABLE}"))

    # Shared reads

    def revisions(self) -> set[str]:
        with self.engine.connect() as conn:
            if not sa.inspect(conn).has_table("alembic_version"):
                return set()
            rows = conn.execute(sa.text("SELECT version_num FROM alembic_version"))
            return {str(row[0]) for row in rows}

    def scalar(self, sql: str) -> Any:
        with self.engine.connect() as conn:
            return conn.execute(sa.text(sql)).scalar()


def batched[T](rows: Iterator[T], size: int) -> Iterator[list[T]]:
    batch: list[T] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch
