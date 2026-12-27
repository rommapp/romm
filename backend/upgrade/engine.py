"""What the runner needs from a database engine, whichever one it is."""

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from upgrade.archive import TableDigest

# Written before the first migration and dropped after the last step. It is in the
# database so that one swapped or restored by hand is never mistaken for ours.
MARKER_TABLE = "romm_upgrade_marker"
VERSION_TABLE = "alembic_version"

# Tables an older release or a killed revision left, which no model declares.
RETIRED_TABLES = frozenset({VERSION_TABLE})
LEFTOVER_PREFIXES = ("_alembic_tmp_",)
# Stands in for the revision while tables are missing, so no release starts on them.
HALF_RESTORED = "romm_half_restored"

type Progress = Callable[[int, int], None]


class Phase(StrEnum):
    # The backup is good, and the database is somewhere past it.
    MIGRATING = "migrating"
    # The database may be half put back, so only its backup can help it.
    RESTORING = "restoring"
    # The database is back, and may have been used since. Only files are left to do.
    RESTORED = "restored"
    # The upgrade is accepted, and only tidying up is left.
    FINISHED = "finished"


MARK_RESTORED = (
    f"UPDATE {MARKER_TABLE} SET phase = '{Phase.RESTORED.value}'"  # nosec B608
)


@dataclass(frozen=True)
class Marker:
    """Which step an upgrade is at, and the folder of the backup it started from."""

    phase: Phase
    backup: Path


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

    @property
    def family(self) -> str:
        """What a backup can be put back into: MariaDB and MySQL read each other's."""
        return family_of(self.engine.name)

    def owns(self, table: str) -> bool:
        """Whether RomM made this table, so an undo may drop it."""
        return table in self.own_tables or table.startswith(LEFTOVER_PREFIXES)

    @abstractmethod
    def size_bytes(self) -> int:
        """Roughly how many bytes of data the database holds, indexes left out."""

    @abstractmethod
    def dump(self, path: Path, progress: Progress | None = None) -> Snapshot:
        """Write the whole database to `path` from one consistent view of it."""

    def prove(self, path: Path) -> None:  # noqa: B027
        """Raise if the server would refuse to take the backup in `path` back.

        Only for servers that can't roll a failed restore back.
        """

    @abstractmethod
    def snapshot(self, tables: frozenset[str] | None = None) -> Snapshot:
        """Digest the database as it is now, without writing it anywhere."""

    @abstractmethod
    def restore(self, path: Path, dumped: Snapshot) -> None:
        """Put the database back to what `path` holds. Safe to run again if killed.

        The last thing it commits is the marker's step to RESTORED.
        """

    def cannot_put_back(self) -> list[str]:
        """What a restore would have to drop without the right to make it again."""
        return []

    @abstractmethod
    def migration_running(self) -> bool:
        """Whether a session on the server is still marked as the one migrating."""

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

    def read_marker(self) -> Marker | None:
        with self.engine.connect() as conn:
            if not sa.inspect(conn).has_table(MARKER_TABLE):
                return None
            row = conn.execute(
                sa.text(f"SELECT phase, backup FROM {MARKER_TABLE}")  # nosec B608
            ).first()
            return Marker(Phase(row[0]), Path(row[1])) if row else None

    def write_marker(self, marker: Marker) -> None:
        """Mark a database that has no marker yet; one without a row counts as none."""
        with self.engine.begin() as conn:
            conn.execute(sa.text(f"DROP TABLE IF EXISTS {MARKER_TABLE}"))
        with self.engine.begin() as conn:
            conn.execute(
                sa.text(
                    f"CREATE TABLE {MARKER_TABLE} "
                    "(id INTEGER PRIMARY KEY, phase VARCHAR(20), backup TEXT)"
                )
            )
            conn.execute(
                sa.text(
                    f"INSERT INTO {MARKER_TABLE} VALUES (1, :phase, :backup)"  # nosec B608
                ),
                {"phase": marker.phase.value, "backup": str(marker.backup)},
            )

    def set_phase(self, phase: Phase) -> None:
        """Move the marker on in one statement, so it is never missing in between."""
        with self.engine.begin() as conn:
            conn.execute(
                sa.text(f"UPDATE {MARKER_TABLE} SET phase = :phase"),  # nosec B608
                {"phase": phase.value},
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


def family_of(driver: str) -> str:
    return "mysql" if driver == "mariadb" else driver


def batched[T](rows: Iterator[T], size: int) -> Iterator[list[T]]:
    batch: list[T] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch
