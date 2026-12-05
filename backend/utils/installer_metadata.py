"""Read what an installer says about itself without unpacking it.

Linux installers are Makeself shell archives with a `label=` line in the script
header and a zip of the game appended. macOS installers are xar archives whose
`Distribution` names the title and the packages. Windows installers built with
Inno Setup keep their file list in a compressed header. Only headers and file
lists are read, so file size matters little.
"""

import bz2
import itertools
import lzma
import re
import struct
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final, Protocol

from defusedxml import ElementTree as ET

from utils.pe_version_info import RT_RCDATA, read_resource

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

# A zip's end record, after a comment of at most 64 KiB, and the zip64 records before it.
ZIP_END_MAGIC: Final[bytes] = b"PK\x05\x06"
ZIP64_END_MAGIC: Final[bytes] = b"PK\x06\x06"
ZIP64_LOCATOR_MAGIC: Final[bytes] = b"PK\x06\x07"
ZIP_ENTRY_MAGIC: Final[bytes] = b"PK\x01\x02"
_ZIP_END: Final = struct.Struct("<4s4H2IH")
_ZIP64_END: Final = struct.Struct("<4sQ2H2I4Q")
_ZIP64_LOCATOR_SIZE: Final[int] = 20
_ZIP_ENTRY: Final = struct.Struct("<4s6H3I5H2I")
_ZIP_TAIL_SIZE: Final[int] = (
    _ZIP64_END.size + _ZIP64_LOCATOR_SIZE + _ZIP_END.size + 0xFFFF
)
_ZIP_UTF8_FLAG: Final[int] = 0x800
# A game of 100,000 files has a file list of a few MB.
_MAX_ZIP_DIRECTORY_SIZE: Final[int] = 16 * 1024 * 1024

# Inno Setup 5.1.5 and later keep the offset table in this RCDATA resource.
INNO_OFFSET_TABLE_RESOURCE: Final[int] = 11111
INNO_OFFSET_TABLE_MAGIC: Final[bytes] = b"rDlPtS\xcd\xe6\xd7{\x0b*"
# magic, revision, total size, setup program offset, size and CRC, header offset,
# data offset.
INNO_OFFSET_TABLE: Final = struct.Struct("<12s7I")
INNO_SETUP_ID_SIZE: Final[int] = 64
INNO_SETUP_ID_PREFIX: Final[bytes] = b"Inno Setup Setup Data ("
# CRC of the next two fields, stored size, and whether the block is compressed.
INNO_BLOCK_HEADER: Final = struct.Struct("<IIB")
# A block is stored as chunks of 4096 bytes, each after its CRC32.
INNO_CHUNK_SIZE: Final[int] = 4096
_INNO_CRC_SIZE: Final[int] = 4
# GOG headers decompress to about 1 MB; a mod kit's reaches 64 MB.
_MAX_INNO_STORED_SIZE: Final[int] = 64 * 1024 * 1024
_MAX_INNO_HEADER_SIZE: Final[int] = 64 * 1024 * 1024
_INNO_OUTPUT_STEP: Final[int] = 1024 * 1024
# Longer than any match searched for: a match starting this close to the end of
# what is decompressed so far waits for the next step, so it is not cut short.
_INNO_SEARCH_OVERLAP: Final[int] = 1024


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


class _MalformedArchive(Exception):
    pass


def _read_exact(fh: BinaryIO, offset: int, size: int) -> bytes:
    fh.seek(offset)
    data = fh.read(size)
    if len(data) != size:
        raise _MalformedArchive("truncated file")
    return data


def _zip_directory(fh: BinaryIO) -> bytes:
    size = fh.seek(0, 2)
    tail_size = min(size, _ZIP_TAIL_SIZE)
    tail = _read_exact(fh, size - tail_size, tail_size)
    end = tail.rfind(ZIP_END_MAGIC)
    if end < 0 or end + _ZIP_END.size > len(tail):
        raise _MalformedArchive("no zip end record")
    *_, directory_size, _, _ = _ZIP_END.unpack_from(tail, end)
    directory_end = end
    locator = end - _ZIP64_LOCATOR_SIZE
    if locator >= 0 and tail[locator : locator + 4] == ZIP64_LOCATOR_MAGIC:
        end64 = tail.rfind(ZIP64_END_MAGIC, 0, locator)
        if end64 < 0 or end64 + _ZIP64_END.size > locator:
            raise _MalformedArchive("no zip64 end record")
        directory_size = _ZIP64_END.unpack_from(tail, end64)[8]
        directory_end = end64
    # The file list sits just before the end records, wherever the zip starts.
    start = size - tail_size + directory_end - directory_size
    if start < 0 or directory_size > _MAX_ZIP_DIRECTORY_SIZE:
        raise _MalformedArchive("bad file list size")
    return _read_exact(fh, start, directory_size)


def read_zip_member_names(path: Path) -> list[str]:
    """The file names in a zip archive, or one appended to a script or program.

    Args:
        path: The archive, such as a Makeself installer with its zip payload.

    Returns:
        The names in the zip's file list, or an empty list when the file has no
        readable zip file list.
    """
    try:
        with path.open("rb") as fh:
            directory = _zip_directory(fh)
    except (_MalformedArchive, struct.error, OSError):
        return []

    names: list[str] = []
    offset = 0
    while offset + _ZIP_ENTRY.size <= len(directory):
        entry = _ZIP_ENTRY.unpack_from(directory, offset)
        if entry[0] != ZIP_ENTRY_MAGIC:
            break
        flags, name_size, extra_size, comment_size = entry[3], *entry[10:13]
        start = offset + _ZIP_ENTRY.size
        raw_name = directory[start : start + name_size]
        names.append(
            raw_name.decode("utf-8" if flags & _ZIP_UTF8_FLAG else "cp437", "replace")
        )
        offset = start + name_size + extra_size + comment_size
    return names


def _inno_header_offset(path: Path) -> int:
    table = read_resource(
        path, RT_RCDATA, INNO_OFFSET_TABLE_RESOURCE, INNO_OFFSET_TABLE.size + 64
    )
    if table is None or len(table) < INNO_OFFSET_TABLE.size:
        raise _MalformedArchive("no Inno Setup offset table")
    magic, *_, header_offset, _ = INNO_OFFSET_TABLE.unpack_from(table)
    if magic != INNO_OFFSET_TABLE_MAGIC:
        raise _MalformedArchive("unknown Inno Setup offset table")
    return int(header_offset)


def _inno_stored_chunks(fh: BinaryIO, offset: int) -> Iterator[bytes]:
    """The setup header block's stored bytes, chunk by chunk, CRCs checked."""
    setup_id = _read_exact(fh, offset, INNO_SETUP_ID_SIZE)
    if not setup_id.startswith(INNO_SETUP_ID_PREFIX):
        raise _MalformedArchive("no Inno Setup header")
    block_crc, stored_size, compressed = INNO_BLOCK_HEADER.unpack(
        _read_exact(fh, offset + INNO_SETUP_ID_SIZE, INNO_BLOCK_HEADER.size)
    )
    fields = INNO_BLOCK_HEADER.pack(0, stored_size, compressed)[_INNO_CRC_SIZE:]
    if zlib.crc32(fields) != block_crc or stored_size > _MAX_INNO_STORED_SIZE:
        raise _MalformedArchive("bad Inno Setup block")
    if not compressed:
        raise _MalformedArchive("uncompressed Inno Setup header")

    fh.seek(offset + INNO_SETUP_ID_SIZE + INNO_BLOCK_HEADER.size)
    remaining = stored_size
    while remaining > _INNO_CRC_SIZE:
        size = min(remaining, _INNO_CRC_SIZE + INNO_CHUNK_SIZE)
        chunk = fh.read(size)
        if len(chunk) != size:
            raise _MalformedArchive("truncated file")
        (crc,) = struct.unpack_from("<I", chunk)
        data = chunk[_INNO_CRC_SIZE:]
        if zlib.crc32(data) != crc:
            raise _MalformedArchive("bad Inno Setup chunk")
        yield data
        remaining -= size


def _inno_header(fh: BinaryIO, offset: int) -> Iterator[bytes]:
    """The setup header, decompressed a step at a time up to its size cap."""
    chunks = _inno_stored_chunks(fh, offset)
    first = next(chunks, b"")
    # Inno Setup 4.1.6 and later compress the header with raw LZMA1.
    if len(first) < 5:
        raise _MalformedArchive("no LZMA properties")
    properties, dict_size = first[0], int.from_bytes(first[1:5], "little")
    literal_bits, rest = properties % 9, properties // 9
    decompressor = lzma.LZMADecompressor(
        lzma.FORMAT_RAW,
        filters=[
            {
                "id": lzma.FILTER_LZMA1,
                "lc": literal_bits,
                "lp": rest % 5,
                "pb": rest // 5,
                "dict_size": dict_size,
            }
        ],
    )
    produced = 0
    for data in itertools.chain([first[5:]], chunks):
        while produced < _MAX_INNO_HEADER_SIZE and not decompressor.eof:
            out = decompressor.decompress(data, _INNO_OUTPUT_STEP)
            data = b""
            produced += len(out)
            yield out
            if decompressor.needs_input:
                break
        if produced >= _MAX_INNO_HEADER_SIZE or decompressor.eof:
            return


def find_in_inno_setup_header(path: Path, pattern: re.Pattern[bytes]) -> set[bytes]:
    """Search the setup header of an Inno Setup installer, which lists its files.

    Args:
        path: The installer executable.
        pattern: The pattern to search for, matching under 1 KiB; its first group
            is collected.

    Returns:
        The first group of every match, or an empty set when the file is not an
        Inno Setup 5.1.5 or later installer or its header cannot be read.
    """
    found: set[bytes] = set()
    try:
        offset = _inno_header_offset(path)
        with path.open("rb") as fh:
            carry = b""
            for out in _inno_header(fh, offset):
                window = carry + out
                settled = max(len(window) - _INNO_SEARCH_OVERLAP, 0)
                for match in pattern.finditer(window):
                    if match.start() >= settled:
                        break
                    found.add(match.group(1))
                carry = window[settled:]
            found.update(match.group(1) for match in pattern.finditer(carry))
    except (_MalformedArchive, struct.error, OSError, lzma.LZMAError):
        return set()
    return found
