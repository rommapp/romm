"""Limits on zips users send; importing it adds Deflate64 to `zipfile`."""

import lzma
import os
import zipfile
import zlib
from compression import zstd
from typing import IO, Any, Final

import zipfile_inflate64  # noqa: F401  # patches zipfile to support Deflate64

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


_inflate64_get_compressor = zipfile._get_compressor  # type: ignore[attr-defined]


def _get_compressor(compress_type: int, compresslevel: int | None = None) -> object:
    # zipfile_inflate64's patch takes only compress_type, but CPython passes
    # compresslevel too, so every zip write would raise TypeError without this.
    return _inflate64_get_compressor(compress_type)


def uses_deflate64(info: zipfile.ZipInfo) -> bool:
    """Whether a member is Deflate64, which inflates without a limit and so is
    only read from the library, never from a user's upload."""
    deflate64: int = zipfile.ZIP_DEFLATED64  # type: ignore[attr-defined]
    return info.compress_type == deflate64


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


zipfile._get_compressor = _get_compressor  # type: ignore[attr-defined]
