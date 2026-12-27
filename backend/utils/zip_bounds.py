"""Bounds every zip read by the bytes in the file rather than by what it declares.

Importing this module patches `zipfile`, so each `ZipFile` in the process gets
Deflate64 support, a member limit and bounded reads.
"""

import lzma
import os
import zipfile
import zlib
from compression import zstd
from typing import IO, Any, Final

import inflate64
import zipfile_inflate64  # noqa: F401  # patches zipfile to support Deflate64

# Far above any real game set, and still a few hundred MB of member records.
MAX_ARCHIVE_MEMBERS: Final = 200_000

# One Deflate64 code can stand for 64 KiB, so input is inflated in small pieces.
_DEFLATE64_INPUT_BYTES: Final = 256


# What reading a damaged or unsupported member raises, besides BadZipFile.
ZIP_MEMBER_ERRORS: Final = (
    EOFError,
    OSError,
    RuntimeError,
    ValueError,
    lzma.LZMAError,
    zlib.error,
    zstd.ZstdError,
)


class ArchiveTooLarge(ValueError):
    """A zip archive past the budget it is read against."""


class _BoundedInflate64:
    """A Deflate64 decompressor that honours `max_length`, as zipfile's others do."""

    def __init__(self) -> None:
        self._inflater = inflate64.Inflater()
        self._pending = b""

    @property
    def eof(self) -> bool:
        return bool(self._inflater.eof)

    @property
    def needs_input(self) -> bool:
        return not self._pending

    def decompress(self, data: bytes, max_length: int = -1) -> bytes:
        pending = self._pending + data
        out = bytearray()
        pos = 0
        while pos < len(pending) and not self.eof:
            if 0 <= max_length <= len(out):
                break
            out += self._inflater.inflate(pending[pos : pos + _DEFLATE64_INPUT_BYTES])
            pos += _DEFLATE64_INPUT_BYTES
        self._pending = b"" if self.eof else pending[pos:]
        return bytes(out)


_get_decompressor = zipfile._get_decompressor  # type: ignore[attr-defined]
_inflate64_get_compressor = zipfile._get_compressor  # type: ignore[attr-defined]
_read_directory = zipfile.ZipFile._RealGetContents  # type: ignore[attr-defined]


def _get_bounded_decompressor(compress_type: int) -> object:
    if compress_type == zipfile.ZIP_DEFLATED64:  # type: ignore[attr-defined]
        return _BoundedInflate64()
    return _get_decompressor(compress_type)


def _get_compressor(compress_type: int, compresslevel: int | None = None) -> object:
    # zipfile_inflate64's patch takes only compress_type, but CPython passes
    # compresslevel too, so every zip write would raise TypeError without this.
    return _inflate64_get_compressor(compress_type)


def holds_more_members(source: str | os.PathLike[str] | IO[bytes], limit: int) -> bool:
    """Whether a zip lists over `limit` members, without building a record for each.

    A seekable stream is left where it was. False for a file that isn't a zip.
    """
    if isinstance(source, str | os.PathLike):
        with open(source, "rb") as stream:
            return _directory_outgrows(stream, limit)
    position = source.tell()
    try:
        return _directory_outgrows(source, limit)
    finally:
        source.seek(position)


def _directory_outgrows(stream: IO[bytes], limit: int) -> bool:
    try:
        end: list[Any] | None = zipfile._EndRecData(stream)  # type: ignore[attr-defined]
    except OSError:
        return False
    if not end:
        return False
    size: int = end[zipfile._ECD_SIZE]  # type: ignore[attr-defined]
    header_size: int = zipfile.sizeCentralDir  # type: ignore[attr-defined]
    if size // header_size <= limit:
        return False
    # The declared entry count is free text that zipfile ignores, so walk the
    # directory the way it does.
    start = sum(zipfile._handle_prepended_data(end))  # type: ignore[attr-defined]
    if start < 0:
        return False
    stream.seek(start)
    read = members = 0
    while read < size:
        header = stream.read(header_size)
        if len(header) < header_size or header[:4] != zipfile.stringCentralDir:  # type: ignore[attr-defined]
            return False
        members += 1
        if members > limit:
            return True
        # Name, extra field and comment lengths sit together at offset 28.
        variable = sum(
            int.from_bytes(header[at : at + 2], "little") for at in (28, 30, 32)
        )
        stream.seek(variable, os.SEEK_CUR)
        read += header_size + variable
    return False


def _read_bounded_directory(archive: zipfile.ZipFile) -> None:
    assert archive.fp is not None
    if holds_more_members(archive.fp, MAX_ARCHIVE_MEMBERS):
        # The error every caller already handles for a zip it can't open.
        raise zipfile.BadZipFile(
            f"the archive holds more than {MAX_ARCHIVE_MEMBERS} members"
        )
    _read_directory(archive)


zipfile._get_decompressor = _get_bounded_decompressor  # type: ignore[attr-defined]
zipfile._get_compressor = _get_compressor  # type: ignore[attr-defined]
zipfile.ZipFile._RealGetContents = _read_bounded_directory  # type: ignore[attr-defined]
