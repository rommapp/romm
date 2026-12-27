"""Opens tar files so that memory and time follow the file, not its headers."""

import bz2
import gzip
import lzma
import tarfile
from collections.abc import Callable
from compression import zstd
from pathlib import Path
from typing import IO, Any, Final, Self, cast

from utils.zip_bounds import MAX_ARCHIVE_MEMBERS

# Records read for one member: its header plus long names, PAX records and
# sparse maps. Real ones are a few KB.
_MAX_MEMBER_HEADER_BYTES: Final = 1024 * 1024
# Header bytes across the whole archive beyond a normal member's few blocks.
_MAX_EXTRA_HEADER_BYTES: Final = 64 * 1024 * 1024
_NORMAL_HEADER_BYTES: Final = 4 * tarfile.BLOCKSIZE

_SKIP_CHUNK_BYTES: Final = 256 * 1024

_OPENER_BY_MAGIC: Final[dict[bytes, Callable[[Path], IO[bytes]]]] = {
    b"\x1f\x8b\x08": lambda path: cast(IO[bytes], gzip.GzipFile(path)),
    b"BZh": lambda path: cast(IO[bytes], bz2.BZ2File(path)),
    b"\xfd7zXZ": lambda path: cast(IO[bytes], lzma.LZMAFile(path)),
    b"\x5d\x00\x00\x80": lambda path: cast(IO[bytes], lzma.LZMAFile(path)),
    b"\x28\xb5\x2f\xfd": lambda path: cast(IO[bytes], zstd.ZstdFile(path)),
}


def _open_decompressed(file_path: Path) -> tuple[IO[bytes], bool]:
    """The tar bytes of a file, and whether they are decompressed on the way."""
    with open(file_path, "rb") as f:
        head = f.read(8)
    for signature, opener in _OPENER_BY_MAGIC.items():
        if head.startswith(signature):
            return opener(file_path), True
    return open(file_path, "rb"), False


class _TarSource:
    """The reads tarfile makes, budgeted while it parses a header."""

    def __init__(self, file_path: Path, check_deadline: Callable[[], None]) -> None:
        self._stream, self._compressed = _open_decompressed(file_path)
        self._check_deadline = check_deadline
        self.header_budget: int | None = None

    def read(self, size: int) -> bytes:
        self._check_deadline()
        if self.header_budget is not None:
            self.header_budget -= size
            if self.header_budget < 0:
                raise tarfile.ReadError("a member's header is too large")
        return self._stream.read(size)

    def seek(self, position: int) -> int:
        if not self._compressed:
            return self._stream.seek(position)
        if position < self._stream.tell():
            self._stream.seek(0)
        # A forward seek decompresses all it passes, so it goes in steps.
        while (left := position - self._stream.tell()) > 0:
            self._check_deadline()
            if not self._stream.read(min(left, _SKIP_CHUNK_BYTES)):
                break
        return self._stream.tell()

    def tell(self) -> int:
        return self._stream.tell()

    def close(self) -> None:
        self._stream.close()


class _BoundedTarFile(tarfile.TarFile):
    """A TarFile that refuses endless members and oversized headers."""

    _members_read = 0
    _extra_header_bytes = 0

    def next(self) -> tarfile.TarInfo | None:
        if self.firstmember is not None:  # type: ignore[attr-defined]
            return super().next()
        source = cast(_TarSource, self.fileobj)
        # The previous member's data is skipped before the budget starts, and
        # read up to its last byte so a cut short file isn't taken for its end.
        if self.offset and self.offset != source.tell():
            source.seek(self.offset - 1)
            if not source.read(1):
                raise tarfile.ReadError("unexpected end of data")
        source.header_budget = _MAX_MEMBER_HEADER_BYTES
        try:
            member = super().next()
        # tarfile recurses into chained headers and lets a bad number through.
        except (RecursionError, ValueError, OverflowError) as exc:
            raise tarfile.ReadError(f"unreadable member header: {exc}") from exc
        finally:
            used = _MAX_MEMBER_HEADER_BYTES - source.header_budget
            source.header_budget = None
        if member is None:
            return None
        self._members_read += 1
        self._extra_header_bytes += max(0, used - _NORMAL_HEADER_BYTES)
        if (
            self._members_read > MAX_ARCHIVE_MEMBERS
            or self._extra_header_bytes > _MAX_EXTRA_HEADER_BYTES
        ):
            raise tarfile.ReadError("the archive lists too many members")
        # Every member would otherwise keep a copy of the global headers.
        member.pax_headers = {}
        return member

    def close(self) -> None:
        super().close()
        if self.fileobj is not None:
            self.fileobj.close()

    @classmethod
    def open_path(
        cls, file_path: Path, check_deadline: Callable[[], None], *, stream: bool
    ) -> Self:
        source = _TarSource(file_path, check_deadline)
        try:
            return cls(fileobj=cast(Any, source), mode="r", stream=stream)
        except BaseException:
            source.close()
            raise


def open_tar(
    file_path: Path, check_deadline: Callable[[], None], *, stream: bool = True
) -> tarfile.TarFile:
    """Open a plain or gzip, bzip2, xz or zstd compressed tar for reading.

    Args:
        check_deadline: Called between reads, raising to give up on the file.
        stream: Whether members are walked once, in order, without being kept.

    Raises:
        tarfile.TarError: the file isn't a tar, now or on a later read, or its
            headers are out of bounds.
    """
    return _BoundedTarFile.open_path(file_path, check_deadline, stream=stream)
