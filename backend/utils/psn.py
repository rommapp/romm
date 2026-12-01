import re
from pathlib import Path
from typing import Final

PKG_MAGIC: Final = b"\x7fPKG"
PKG_CONTENT_ID_OFFSET: Final = 0x30
PKG_CONTENT_ID_LENGTH: Final = 0x24
RAP_SIZE: Final = 16

CONTENT_ID_REGEX: Final = re.compile(r"^[A-Z]{2}\d{4}-[A-Z0-9]{9}_\d{2}-[A-Z0-9]{16}$")


def read_pkg_content_id(path: Path) -> str | None:
    """Return the content ID from the header of a PS3, PSP or PS Vita package, or None."""
    try:
        with path.open("rb") as f:
            header = f.read(PKG_CONTENT_ID_OFFSET + PKG_CONTENT_ID_LENGTH)
    except OSError:
        return None
    if not header.startswith(PKG_MAGIC):
        return None
    raw = header[PKG_CONTENT_ID_OFFSET:].split(b"\0", 1)[0]
    content_id = raw.decode("ascii", "replace")
    return content_id if CONTENT_ID_REGEX.match(content_id) else None


def read_rap_key(path: Path) -> str | None:
    """Return the 16-byte key of a `.rap` license as uppercase hex, or None."""
    try:
        with path.open("rb") as f:
            data = f.read(RAP_SIZE + 1)
    except OSError:
        return None
    return data.hex().upper() if len(data) == RAP_SIZE else None
