"""Build minimal installers for each platform, standing in for real ones in tests."""

import bz2
import io
import lzma
import struct
import zipfile
import zlib
from collections.abc import Sequence
from xml.sax.saxutils import escape

from tests.pe_files import pe_file

from utils.installer_metadata import (
    INNO_BLOCK_HEADER,
    INNO_CHUNK_SIZE,
    INNO_OFFSET_TABLE,
    INNO_OFFSET_TABLE_MAGIC,
    INNO_OFFSET_TABLE_RESOURCE,
    INNO_SETUP_ID_SIZE,
    XAR_DISTRIBUTION,
    XAR_MAGIC,
)
from utils.pe_version_info import RT_RCDATA

_XAR_HEADER_SIZE = 28
_XAR_VERSION = 1
_XAR_CHECKSUM_NONE = 0
_ENCODERS = {
    "application/octet-stream": lambda data: data,
    "application/x-gzip": zlib.compress,
    "application/x-bzip2": bz2.compress,
}


def makeself_script(label: str | None) -> bytes:
    """The header of a Makeself installer, followed by a stand-in payload."""
    label_line = f'label="{label}"\n' if label is not None else ""
    return (
        "#!/bin/sh\n"
        "# This script was generated using Makeself 2.2.0\n"
        'CRCsum="2431933865"\n'
        f"{label_line}"
        'script="./startmojo.sh"\n'
        "exit 0\n"
    ).encode() + b"\0" * 64


def distribution_xml(title: str, package_id: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<installer-gui-script minSpecVersion="1">\n'
        f'  <pkg-ref id="{package_id}"/>\n'
        f"  <title>{escape(title)}</title>\n"
        f'  <pkg-ref id="{package_id}" version="0">#package.pkg</pkg-ref>\n'
        "</installer-gui-script>\n"
    ).encode()


def xar_package(
    distribution: bytes | None,
    encoding: str = "application/x-gzip",
    *,
    payload: bytes = b"payload",
    length: int | None = None,
) -> bytes:
    """A xar archive holding a payload file and, unless None, a Distribution.

    Args:
        distribution: The Distribution's XML.
        encoding: The MIME type the Distribution is stored with.
        payload: A file stored ahead of the Distribution in the heap.
        length: The Distribution length the TOC claims, when not the real one.
    """
    entries = [("package.pkg", payload, "application/octet-stream")]
    if distribution is not None:
        entries.append((XAR_DISTRIBUTION, _ENCODERS[encoding](distribution), encoding))

    heap = b""
    files = ""
    for file_id, (name, data, style) in enumerate(entries, start=1):
        claimed = (
            length if name == XAR_DISTRIBUTION and length is not None else len(data)
        )
        files += (
            f'<file id="{file_id}"><name>{name}</name><type>file</type>'
            f"<data><offset>{len(heap)}</offset><length>{claimed}</length>"
            f'<size>{len(data)}</size><encoding style="{style}"/></data></file>'
        )
        heap += data
    toc = f'<?xml version="1.0"?><xar><toc>{files}</toc></xar>'.encode()
    compressed_toc = zlib.compress(toc)
    header = struct.pack(
        ">4sHHQQI",
        XAR_MAGIC,
        _XAR_HEADER_SIZE,
        _XAR_VERSION,
        len(compressed_toc),
        len(toc),
        _XAR_CHECKSUM_NONE,
    )
    return header + compressed_toc + heap


def zip_archive(names: Sequence[str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, b"")
    return buffer.getvalue()


def makeself_installer(label: str, members: Sequence[str]) -> bytes:
    """A Makeself installer whose payload is a zip of `members`, as GOG builds them."""
    return makeself_script(label) + zip_archive(members)


_INNO_SETUP_ID = b"Inno Setup Setup Data (5.6.2) (u)"
_LZMA_LITERAL_BITS, _LZMA_LITERAL_POSITION_BITS, _LZMA_POSITION_BITS = 3, 0, 2
_LZMA_DICT_SIZE = 1 << 16


def _inno_strings(names: Sequence[str]) -> bytes:
    """Length-prefixed UTF-16 strings, as a Unicode Inno Setup header stores them."""
    return b"".join(
        struct.pack("<I", len(encoded)) + encoded
        for encoded in (name.encode("utf-16-le") for name in names)
    )


def inno_setup_header_block(
    names: Sequence[str],
    *,
    corrupt: bool = False,
    dict_size: int = _LZMA_DICT_SIZE,
) -> bytes:
    """The setup ID and the LZMA-compressed header block that lists `names`."""
    properties = (
        _LZMA_POSITION_BITS * 5 + _LZMA_LITERAL_POSITION_BITS
    ) * 9 + _LZMA_LITERAL_BITS
    compressed = (
        bytes([properties])
        + struct.pack("<I", dict_size)
        + lzma.compress(
            b"\0" * 64 + _inno_strings(names),
            format=lzma.FORMAT_RAW,
            filters=[
                {
                    "id": lzma.FILTER_LZMA1,
                    "lc": _LZMA_LITERAL_BITS,
                    "lp": _LZMA_LITERAL_POSITION_BITS,
                    "pb": _LZMA_POSITION_BITS,
                    "dict_size": _LZMA_DICT_SIZE,
                }
            ],
        )
    )
    stored = bytearray(
        b"".join(
            struct.pack("<I", zlib.crc32(chunk)) + chunk
            for chunk in (
                compressed[start : start + INNO_CHUNK_SIZE]
                for start in range(0, len(compressed), INNO_CHUNK_SIZE)
            )
        )
    )
    if corrupt:
        stored[-1] ^= 0xFF
    fields = INNO_BLOCK_HEADER.pack(0, len(stored), 1)[4:]
    return (
        _INNO_SETUP_ID.ljust(INNO_SETUP_ID_SIZE, b"\0")
        + INNO_BLOCK_HEADER.pack(zlib.crc32(fields), len(stored), 1)
        + bytes(stored)
    )


def inno_setup_installer(
    strings: dict[str, str],
    names: Sequence[str],
    *,
    corrupt: bool = False,
    dict_size: int = _LZMA_DICT_SIZE,
) -> bytes:
    """An Inno Setup installer with a version resource and a header listing `names`.

    Args:
        strings: The version resource's strings.
        names: The file names the setup header lists.
        corrupt: If True, a stored chunk fails its CRC check.
        dict_size: The LZMA dictionary size the header declares.
    """

    def executable(header_offset: int) -> bytes:
        table = INNO_OFFSET_TABLE.pack(
            INNO_OFFSET_TABLE_MAGIC, 1, 0, 0, 0, 0, header_offset, 0
        )
        return pe_file(
            strings,
            extra_resources=[
                (RT_RCDATA, INNO_OFFSET_TABLE_RESOURCE, table + b"\0" * 4)
            ],
        )

    # The table's own size does not depend on the offset it holds.
    header_offset = len(executable(0))
    return executable(header_offset) + inno_setup_header_block(
        names, corrupt=corrupt, dict_size=dict_size
    )
