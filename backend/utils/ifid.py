"""Reads the IFID, interactive fiction's universal game ID, from a story file.

Follows the Treaty of Babel's reference tool (iftechfoundation/babel-tool), since
a synthesized ID only matches IFDB's when it is built the same way.
"""

import os
import re
from typing import BinaryIO, Final

# Bigger than any known story file. A Blorb's pictures and sounds don't count towards it.
MAX_STORY_BYTES: Final[int] = 32 * 1024 * 1024
MAX_BLORB_METADATA_BYTES: Final[int] = 1024 * 1024
# A resource takes one chunk, so a real Blorb stays far below this.
MAX_BLORB_CHUNKS: Final[int] = 20_000

_IFID_REGEX: Final = re.compile(r"^[A-Z0-9-]{8,63}$")
_UUID_MARKER: Final = re.compile(rb"UUID://([0-9A-Z-]+)//")
_IFICTION_IFID: Final = re.compile(rb"<ifid>\s*([^<\s]+)\s*</ifid>", re.IGNORECASE)
_NON_ALPHANUMERIC: Final = re.compile(rb"[^0-9A-Za-z]")
# Serials are dates (YYMMDD); these years predate games that carry a UUID.
_VINTAGE_SERIAL: Final = re.compile(rb"^(?:[89]|0[0-5])")

_ZCODE_HEADER_BYTES: Final[int] = 0x40
_GLULX_HEADER_BYTES: Final[int] = 256


def _valid_ifid(ifid: str) -> str | None:
    ifid = ifid.upper()
    return ifid if _IFID_REGEX.match(ifid) else None


def _word(data: bytes, offset: int, size: int = 2) -> int:
    return int.from_bytes(data[offset : offset + size], "big")


def _serial(raw: bytes) -> str:
    return _NON_ALPHANUMERIC.sub(b"-", raw).decode("ascii")


def _embedded_uuid(data: bytes) -> str | None:
    marker = _UUID_MARKER.search(data)
    return _valid_ifid(marker[1].decode("ascii")) if marker else None


def _is_zcode(data: bytes) -> bool:
    return (
        len(data) >= _ZCODE_HEADER_BYTES
        and 1 <= data[0] <= 8
        and all(
            _ZCODE_HEADER_BYTES <= _word(data, offset) <= len(data)
            for offset in range(4, 15, 2)
        )
    )


def _zcode_ifid(data: bytes) -> str | None:
    raw_serial = data[0x12:0x18]
    if not _VINTAGE_SERIAL.match(raw_serial) and (uuid := _embedded_uuid(data)):
        return uuid
    serial = _serial(raw_serial)
    ifid = f"ZCODE-{_word(data, 2)}-{serial}"
    # The checksum tells apart games built since 1990; IDs of 1980s games leave it out.
    if serial != "000000" and serial[0].isdigit() and serial[0] != "8":
        ifid += f"-{_word(data, 0x1C):04X}"
    return _valid_ifid(ifid)


def _glulx_ifid(data: bytes) -> str | None:
    if uuid := _embedded_uuid(data):
        return uuid
    checksum = _word(data, 32, 4)
    if data[36:40] == b"Info":
        return _valid_ifid(
            f"GLULX-{_word(data, 52)}-{_serial(data[54:60])}-{checksum:04X}"
        )
    return _valid_ifid(f"GLULX-{_word(data, 12, 4):08X}-{checksum:08X}")


def _story_ifid(data: bytes) -> str | None:
    if len(data) > MAX_STORY_BYTES:
        return None
    if data[:4] == b"Glul" and len(data) >= _GLULX_HEADER_BYTES:
        return _glulx_ifid(data)
    return _zcode_ifid(data) if _is_zcode(data) else None


def _blorb_ifid(blorb: BinaryIO) -> str | None:
    """The IFID in a Blorb's metadata chunk, or in the story it wraps."""
    story_ifid: str | None = None
    for _ in range(MAX_BLORB_CHUNKS):
        header = blorb.read(8)
        if len(header) < 8:
            break
        size = _word(header, 4, 4)
        end = blorb.tell() + size + size % 2
        match header[:4]:
            case b"IFmd" if size <= MAX_BLORB_METADATA_BYTES:
                ifid = _IFICTION_IFID.search(blorb.read(size))
                if ifid and (valid := _valid_ifid(ifid[1].decode("ascii", "ignore"))):
                    return valid
            case b"ZCOD" | b"GLUL" if size <= MAX_STORY_BYTES:
                story_ifid = _story_ifid(blorb.read(size))
        blorb.seek(end)
    return story_ifid


def read_ifid(story: BinaryIO) -> str | None:
    """The IFID of a Z-code, Glulx or Blorb story, or None for any other file."""
    story.seek(0)
    header = story.read(12)
    if header[:4] == b"FORM" and header[8:12] == b"IFRS":
        return _blorb_ifid(story)
    is_glulx = header[:4] == b"Glul"
    if not is_glulx and not (header and 1 <= header[0] <= 8):
        return None
    story.seek(0, os.SEEK_END)
    if story.tell() > MAX_STORY_BYTES:
        return None
    story.seek(0)
    return _story_ifid(story.read())
