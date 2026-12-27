r"""The backup file: one zstd-compressed SQL script, readable by `mariadb` or `psql`.

Every statement ends on a line of its own (`END_MARK`), so the restore never has to
parse SQL. PostgreSQL's COPY is one line after `COPY_MARK`, then its rows up to `\\.`.
"""

import hashlib
import os
from collections.abc import Callable, Iterator
from compression import zstd
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Self

END_MARK = b"-- romm:end"
COPY_MARK = b"-- romm:copy"
FOOTER = b"-- romm:complete"
COPY_END = b"\\."
_MASK = (1 << 128) - 1


class BackupError(Exception):
    """The database or its files could not be backed up."""


class ArchiveCorruptError(BackupError):
    """A backup file is truncated or was changed after it was written."""


@dataclass
class TableDigest:
    """How many rows a table held, and a checksum that ignores their order."""

    rows: int = 0
    checksum: int = 0

    def add(self, row: bytes) -> None:
        digest = hashlib.blake2b(row, digest_size=16).digest()
        self.rows += 1
        self.checksum = (self.checksum + int.from_bytes(digest)) & _MASK

    def as_list(self) -> list[int | str]:
        return [self.rows, f"{self.checksum:032x}"]


@dataclass
class Statement:
    """One statement to run, with the COPY rows that follow it, if any."""

    sql: str
    copy_lines: Iterator[bytes] | None = field(default=None)


class ArchiveWriter:
    def __init__(self, path: Path) -> None:
        self._raw = path.open("xb")
        make_private(self._raw.fileno(), 0o600)
        self._out = zstd.ZstdFile(self._raw, "wb", level=3)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if exc is None:
                self._out.write(FOOTER + b"\n")
            self._out.close()
            if exc is None:
                self._raw.flush()
                os.fsync(self._raw.fileno())
        finally:
            self._raw.close()

    def comment(self, text: str) -> None:
        self._out.write(b"-- " + text.replace("\n", " ").encode() + b"\n")

    def client_line(self, text: str) -> None:
        """A line only the command-line client acts on, such as DELIMITER."""
        self._out.write(text.encode() + b"\n")

    def statement(self, sql: str, terminator: str = ";") -> None:
        body = sql.encode()
        if END_MARK in body.split(b"\n"):
            raise BackupError("A database object contains the backup's own end marker")
        self._out.write(body + terminator.encode() + b"\n" + END_MARK + b"\n")

    @contextmanager
    def copy(self, sql: str) -> Iterator[Callable[[bytes], object]]:
        """Yields what writes one COPY line."""
        self._out.write(COPY_MARK + b"\n" + sql.encode() + b";\n")
        yield self._out.write
        self._out.write(COPY_END + b"\n")


def read_statements(path: Path, terminators: tuple[str, ...]) -> Iterator[Statement]:
    """Yield the script's statements in order, raising when it stops short."""
    with zstd.open(path, "rb") as stream:
        pending: list[bytes] = []
        complete = False
        for line in stream:
            stripped = line.rstrip(b"\n")
            if stripped == END_MARK:
                sql = b"".join(pending).rstrip(b"\n").decode()
                pending = []
                for terminator in terminators:
                    if sql.endswith(terminator):
                        sql = sql.removesuffix(terminator)
                        break
                yield Statement(sql)
            elif not pending and stripped == COPY_MARK:
                copy_sql = stream.readline().rstrip(b"\n").removesuffix(b";").decode()
                rows = _copy_lines(stream)
                yield Statement(copy_sql, rows)
                # A caller that skipped the rows still has to be moved past them.
                for _ in rows:
                    pass
            elif not pending and stripped == FOOTER:
                complete = True
            elif not pending and (
                line.startswith((b"-- ", b"DELIMITER ")) or not stripped
            ):
                continue
            else:
                pending.append(line)
        if not complete or pending:
            raise ArchiveCorruptError(f"{path} is incomplete")


def _copy_lines(stream: zstd.ZstdFile) -> Iterator[bytes]:
    for line in stream:
        if line.rstrip(b"\n") == COPY_END:
            return
        yield line
    raise ArchiveCorruptError("The backup ends in the middle of a table")


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def make_private(path: Path | int, mode: int) -> None:
    """Close a file or folder to others, where the disk and its owner allow it."""
    with suppress(OSError):
        os.chmod(path, mode)


def fsync_dir(path: Path) -> None:
    """Make a rename last. Network shares often refuse, and then nothing can be done."""
    with suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
