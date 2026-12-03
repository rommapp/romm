"""Read-only SQLite files of key-value tables, for lookups an import rebuilds whole.

A build renames a finished file over the old one, so readers never see a partial store.
"""

import json
import os
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Iterator
from compression import zstd
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

from logger.logger import log

# Level 3 costs less per read than the `json.loads` that follows it.
COMPRESSION_LEVEL: Final[int] = 3

# Below this size, a frame header and a poor ratio cost more than they save, so
# the title and product id indexes, which hold only ids, stay plain JSON.
COMPRESS_MIN_BYTES: Final[int] = 256

# Zstandard frame magic, from RFC 8878 section 3.1.1.
_ZSTD_MAGIC: Final[bytes] = b"\x28\xb5\x2f\xfd"

WRITE_BATCH_SIZE: Final[int] = 2000

# A build writes constantly, so a temporary file idle this long is one a killed
# process left behind.
STALE_BUILD_SECONDS: Final[int] = 3600

_compressor = zstd.ZstdCompressor(level=COMPRESSION_LEVEL)

_stores: "weakref.WeakSet[DumpStore]" = weakref.WeakSet()


def _reset_stores_after_fork() -> None:
    # A forked child must not use the parent's connection, nor a lock another
    # thread held at the moment of the fork.
    for store in _stores:
        store._lock = threading.Lock()
        store._conn = None


os.register_at_fork(after_in_child=_reset_stores_after_fork)


class EmptyDumpError(RuntimeError):
    """A build finished without a single row in the store's required table."""


def encode(value: Any) -> bytes:
    """Serialize a dump record, compressing it when it is large enough to pay off.

    Args:
        value: The record to store, as JSON-serializable data.

    Returns:
        The bytes to write into the store.
    """
    payload = json.dumps(value, separators=(",", ":")).encode()
    if len(payload) < COMPRESS_MIN_BYTES:
        return payload

    return _compressor.compress(payload, zstd.ZstdCompressor.FLUSH_FRAME)


def decode(raw: bytes | None) -> Any:
    """Deserialize a dump record, whether or not it was stored compressed.

    Args:
        raw: The stored value, or None when the key is absent.

    Returns:
        The record, or None when there was nothing stored.
    """
    if not raw:
        return None

    if raw.startswith(_ZSTD_MAGIC):
        raw = zstd.decompress(raw)

    return json.loads(raw)


class DumpWriter:
    """Batches the rows of a store being built."""

    def __init__(self, conn: sqlite3.Connection, tables: tuple[str, ...]) -> None:
        self._conn = conn
        self._pending: dict[str, list[tuple[str, bytes]]] = {t: [] for t in tables}
        self._queued = 0

    def put(self, table: str, key: str, value: Any) -> None:
        """Queue a record, replacing any earlier one under the same key."""
        self._pending[table].append((key, encode(value)))
        self._queued += 1
        if self._queued >= WRITE_BATCH_SIZE:
            self.flush()

    def flush(self) -> None:
        for table, rows in self._pending.items():
            if rows:
                self._conn.executemany(
                    f"INSERT OR REPLACE INTO {table} (key, value) VALUES (?, ?)",  # nosec B608
                    rows,
                )
                rows.clear()
        self._queued = 0


class DumpStore:
    """One read-only SQLite file of key-value tables, swapped in whole by a build.

    Bump `revision`, part of the file name, when a build changes what a table holds.
    A build that leaves `required_table` empty fails, keeping the previous file.
    """

    def __init__(
        self,
        directory: Path,
        name: str,
        revision: str,
        tables: tuple[str, ...],
        required_table: str | None = None,
    ) -> None:
        if required_table is not None and required_table not in tables:
            raise ValueError(f"{name} has no table {required_table!r}")

        self.directory = directory
        self.name = name
        self.revision = revision
        self.tables = tables
        self.required_table = required_table
        # One connection per process, so a rebuild leaves at most one stale file open.
        self._lock = threading.Lock()
        self._conn: tuple[tuple[int, int], sqlite3.Connection] | None = None
        _stores.add(self)

    @property
    def path(self) -> Path:
        return self.directory / f"{self.name}.{self.revision}.sqlite"

    def exists(self) -> bool:
        return self.path.is_file()

    def get(self, table: str, key: str) -> Any:
        """Read one record, or None when the key or the whole store is absent."""
        if table not in self.tables:
            raise ValueError(f"{self.name} has no table {table!r}")

        with self._lock:
            try:
                conn = self._connection()
                if conn is None:
                    return None

                row = conn.execute(
                    f"SELECT value FROM {table} WHERE key = ?", (key,)  # nosec B608
                ).fetchone()
            except sqlite3.DatabaseError as exc:
                log.error(f"Could not read {self.path}: {exc}")
                self._close()
                return None

        return decode(row[0]) if row else None

    def _connection(self) -> sqlite3.Connection | None:
        """The connection to the current file, reopened once a build swaps it.

        The caller holds `_lock`.
        """
        try:
            stat = os.stat(self.path)
        except FileNotFoundError:
            self._close()
            return None

        identity = (stat.st_dev, stat.st_ino)
        if self._conn is not None and self._conn[0] == identity:
            return self._conn[1]

        self._close()
        # The file is never written in place, so SQLite can skip locking it.
        uri = f"{self.path.resolve().as_uri()}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self._conn = (identity, conn)
        return conn

    def _close(self) -> None:
        """Close the open connection, releasing a replaced file. The caller holds `_lock`."""
        if self._conn is not None:
            self._conn[1].close()
            self._conn = None

    @contextmanager
    def build(self) -> Iterator[DumpWriter]:
        """Write a new file and swap it in once the block finishes without error."""
        self.directory.mkdir(parents=True, exist_ok=True)
        self._drop_abandoned_builds()

        tmp_path = self.directory / f".{self.path.name}.{uuid.uuid4().hex}.tmp"
        # Nothing else opens the file, and locks can fail on a network share.
        conn = sqlite3.connect(f"{tmp_path.resolve().as_uri()}?nolock=1", uri=True)
        try:
            # A failed build throws its file away, so it needs no journal.
            conn.execute("PRAGMA journal_mode = OFF")
            conn.execute("PRAGMA synchronous = OFF")
            # A rowid table packs rows densely in any key order; WITHOUT ROWID
            # splits pages and spills records over ~1KB onto overflow pages.
            for table in self.tables:
                conn.execute(
                    f"CREATE TABLE {table} (key TEXT PRIMARY KEY, value BLOB NOT NULL)"
                )

            writer = DumpWriter(conn, self.tables)
            yield writer
            writer.flush()
            if (
                self.required_table is not None
                and not conn.execute(
                    f"SELECT 1 FROM {self.required_table} LIMIT 1"  # nosec B608
                ).fetchone()
            ):
                raise EmptyDumpError(
                    f"{self.name} build wrote no {self.required_table} rows"
                )
            conn.commit()
            conn.close()

            with open(tmp_path, "rb") as f:
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
        except BaseException:
            conn.close()
            tmp_path.unlink(missing_ok=True)
            raise

        with self._lock:
            self._close()
        self.drop_other_revisions()

    def drop_other_revisions(self) -> list[Path]:
        """Delete the files that earlier revisions of this store left, and return their paths."""
        dropped = []
        for path in self.directory.glob(f"{self.name}.*.sqlite"):
            if path != self.path:
                path.unlink(missing_ok=True)
                dropped.append(path)
        return dropped

    def _drop_abandoned_builds(self) -> None:
        cutoff = time.time() - STALE_BUILD_SECONDS
        for path in self.directory.glob(f".{self.name}.*.tmp"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except FileNotFoundError:
                continue
