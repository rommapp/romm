"""Build minimal Linux and macOS installers, standing in for real ones in tests."""

import bz2
import struct
import zlib
from xml.sax.saxutils import escape

from utils.installer_metadata import XAR_DISTRIBUTION, XAR_MAGIC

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
