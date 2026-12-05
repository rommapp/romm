"""Read the title a Linux or macOS installer carries in its own headers.

Linux installers are Makeself shell archives with a `label=` line in the script
header. macOS installers are xar archives whose `Distribution` names the title
and the packages. Only the headers are read, so file size does not matter.
"""

import bz2
import lzma
import re
import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final, Protocol

from defusedxml import ElementTree as ET

# The Makeself header sets its variables in the first few hundred bytes.
MAKESELF_HEADER_SIZE: Final[int] = 8 * 1024
_MAKESELF_LABEL: Final = re.compile(rb'^label="((?:[^"\\\n]|\\.)*)"$', re.MULTILINE)
_SHELL_ESCAPE: Final = re.compile(r"\\(.)")

XAR_MAGIC: Final[bytes] = b"xar!"
# magic, header size, version, compressed and uncompressed TOC lengths, checksum.
_XAR_HEADER: Final = struct.Struct(">4sHHQQI")
# A signed installer's TOC is a few KB; corrupt lengths must not pull in a whole file.
_MAX_XAR_TOC_SIZE: Final[int] = 1024 * 1024
_MAX_DISTRIBUTION_SIZE: Final[int] = 64 * 1024
XAR_DISTRIBUTION: Final[str] = "Distribution"


class _Decompressor(Protocol):
    def decompress(self, data: bytes, max_length: int = ...) -> bytes: ...


# xar names its encodings by MIME type; "x-gzip" data is a zlib stream.
_XAR_DECOMPRESSORS: Final[dict[str, Callable[[], _Decompressor] | None]] = {
    "application/octet-stream": None,
    "application/x-gzip": zlib.decompressobj,
    "application/x-bzip2": bz2.BZ2Decompressor,
    "application/x-lzma": lzma.LZMADecompressor,
    "application/x-xz": lzma.LZMADecompressor,
}


@dataclass(frozen=True)
class XarDistribution:
    title: str
    # The pkg-ref identifiers, such as com.gog.pkg-installer.
    package_ids: frozenset[str]


class _MalformedXar(Exception):
    pass


def read_makeself_label(path: Path) -> str | None:
    """The `label` a Makeself shell installer shows, or None when it has none."""
    try:
        with path.open("rb") as fh:
            header = fh.read(MAKESELF_HEADER_SIZE)
    except OSError:
        return None
    if not header.startswith(b"#!"):
        return None
    match = _MAKESELF_LABEL.search(header)
    if not match:
        return None
    return _SHELL_ESCAPE.sub(r"\1", match.group(1).decode("utf-8", "replace"))


def _read(fh: BinaryIO, offset: int, size: int) -> bytes:
    fh.seek(offset)
    data = fh.read(size)
    if len(data) != size:
        raise _MalformedXar("truncated file")
    return data


def _decompress(data: bytes, encoding: str, max_size: int) -> bytes:
    if encoding not in _XAR_DECOMPRESSORS:
        raise _MalformedXar(f"unknown encoding {encoding}")
    factory = _XAR_DECOMPRESSORS[encoding]
    if factory is None:
        return data
    # max_length + 1 tells a payload at the cap from one past it.
    out = factory().decompress(data, max_size + 1)
    if len(out) > max_size:
        raise _MalformedXar("payload too large")
    return out


def _distribution_bytes(fh: BinaryIO) -> bytes:
    magic, header_size, _, toc_size, toc_full_size, _ = _XAR_HEADER.unpack(
        _read(fh, 0, _XAR_HEADER.size)
    )
    if magic != XAR_MAGIC or toc_size > _MAX_XAR_TOC_SIZE:
        raise _MalformedXar("not a xar archive")
    toc = _decompress(
        _read(fh, header_size, toc_size),
        "application/x-gzip",
        min(toc_full_size, _MAX_XAR_TOC_SIZE),
    )
    heap = header_size + toc_size
    # The Distribution sits at the top of the archive, beside the payload package.
    for entry in ET.fromstring(toc).iterfind("toc/file"):
        data = entry.find("data")
        if entry.findtext("name") != XAR_DISTRIBUTION or data is None:
            continue
        length = int(data.findtext("length") or -1)
        if not 0 <= length <= _MAX_DISTRIBUTION_SIZE:
            raise _MalformedXar("bad Distribution length")
        encoding = data.find("encoding")
        return _decompress(
            _read(fh, heap + int(data.findtext("offset") or -1), length),
            encoding.get("style", "") if encoding is not None else "",
            _MAX_DISTRIBUTION_SIZE,
        )
    raise _MalformedXar("no Distribution")


def read_xar_distribution(path: Path) -> XarDistribution | None:
    """The title and package IDs of a macOS installer package.

    Args:
        path: The `.pkg` file to read.

    Returns:
        The Distribution's title and pkg-ref IDs, or None when the file is not a
        xar installer package or its Distribution cannot be read.
    """
    try:
        with path.open("rb") as fh:
            distribution = ET.fromstring(_distribution_bytes(fh))
    except (
        _MalformedXar,
        struct.error,
        OSError,  # bz2's corrupt-data error
        ValueError,  # defusedxml's refusals
        SyntaxError,  # ParseError
        zlib.error,
        lzma.LZMAError,
    ):
        return None
    return XarDistribution(
        title=(distribution.findtext("title") or "").strip(),
        package_ids=frozenset(
            ref.get("id", "") for ref in distribution.iter("pkg-ref") if ref.get("id")
        ),
    )
