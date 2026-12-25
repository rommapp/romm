"""Serves HTML5 games to a sandboxed frame, which can't send the session cookie."""

import hashlib
import json
import re
import secrets
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final, NamedTuple

from config import KIOSK_MODE
from handler.database import db_user_handler
from handler.redis_handler import as_text, sync_cache
from models.rom import HTML5_ENTRY_NAME_PATTERN, RomFile
from models.user import KIOSK_USER_ID, User

# Never renewed, so a leaked token expires. A game open for longer is relaunched.
TOKEN_TTL_SECONDS: Final = 24 * 60 * 60

INDEX_NAMES: Final = ("index.html", "index.htm")

# Served from the frontend's public folder. Gives a page storage its sandbox denies.
BRIDGE_TAG: Final = b'<script src="/html5-bridge.js"></script>'

# Without allow-same-origin, so a game can't act as the signed-in user. A page loads
# only from this server, and the player's own policy keeps its frame here too.
# No frame-ancestors either: a page the game frames has the opaque game above it.
CONTENT_SECURITY_POLICY: Final = "; ".join(
    (
        "sandbox allow-scripts allow-forms allow-modals allow-pointer-lock",
        "default-src 'self' data: blob: 'unsafe-inline' 'unsafe-eval'",
        "object-src 'none'",
        "form-action 'none'",
    )
)

_CHUNK_SIZE: Final = 1024 * 1024
# The bridge must run before the game's first script, so it goes as early as the
# markup allows without pushing the page into quirks mode.
_HEAD_TAG: Final = re.compile(rb"<head(?:\s[^>]*)?>", re.IGNORECASE)
_PREAMBLE: Final = re.compile(
    rb"\A(?:\xef\xbb\xbf)?"
    rb"(?:\s+|<!--.*?-->|<\?[^>]*>|<!doctype[^>]*>|<html(?:\s[^>]*)?>)*",
    re.IGNORECASE | re.DOTALL,
)
_UTF16_CODECS: Final = {b"\xff\xfe": "utf-16-le", b"\xfe\xff": "utf-16-be"}


class Html5Launch(NamedTuple):
    user_id: int
    rom_id: int
    # The library folder the game's paths are relative to.
    folder: str
    # Changes with the user's password, which ends the launch.
    credential: str


def credential_of(user: User) -> str:
    return hashlib.sha256((user.hashed_password or "").encode()).hexdigest()


def _token_key(token: str) -> str:
    return f"html5-launch:{token}"


def create_token(launch: Html5Launch) -> str:
    """A token that reads one game's files as one user."""
    token = secrets.token_urlsafe(32)
    sync_cache.set(_token_key(token), json.dumps(launch), ex=TOKEN_TTL_SECONDS)
    return token


def resolve_token(token: str) -> Html5Launch | None:
    """The launch a live token belongs to."""
    value = sync_cache.get(_token_key(token))
    return Html5Launch(*json.loads(as_text(value))) if value else None


def launch_user(launch: Html5Launch) -> User | None:
    """The user of a launch, or None once disabled or their password changed."""
    if launch.user_id == KIOSK_USER_ID:
        return User.kiosk_mode_user() if KIOSK_MODE else None
    user = db_user_handler.get_user(launch.user_id)
    if user is None or not user.enabled or credential_of(user) != launch.credential:
        return None
    return user


def game_files(files: Iterable[RomFile]) -> dict[str, RomFile]:
    """A game's files by their path inside its folder, or by name for a lone file."""
    return {
        (
            file.file_name
            if file.full_path == file.rom.full_path
            else file.file_name_for_download()
        ): file
        for file in files
    }


def find_entry(paths: Iterable[str]) -> str | None:
    """The page that starts the game: its index, or else its first top-level page."""
    pages = sorted(
        path
        for path in paths
        if "/" not in path and re.search(HTML5_ENTRY_NAME_PATTERN, path.lower())
    )
    return next(
        (page for name in INDEX_NAMES for page in pages if page.lower() == name),
        pages[0] if pages else None,
    )


def is_page(path: str) -> bool:
    return re.search(HTML5_ENTRY_NAME_PATTERN, path.lower()) is not None


def inject_bridge(html: bytes) -> bytes:
    """Add the storage bridge ahead of every script in a page's opening bytes."""
    codec = _UTF16_CODECS.get(html[:2])
    markup = html.decode(codec, "ignore").encode() if codec else html
    preamble = _PREAMBLE.match(markup)
    at = preamble.end() if preamble else 0
    if head := _HEAD_TAG.match(markup, at):
        at = head.end()
    if codec is None:
        return html[:at] + BRIDGE_TAG + html[at:]

    at = len(markup[:at].decode().encode(codec))
    return html[:at] + BRIDGE_TAG.decode().encode(codec) + html[at:]


def stream_page(disk_path: str | Path, *, bridged: bool = True) -> Iterator[bytes]:
    """A page's bytes in chunks, for games that inline all their assets.

    Args:
        bridged: Whether to add the storage bridge.
    """
    with open(disk_path, "rb") as page:
        opening = page.read(_CHUNK_SIZE)
        yield inject_bridge(opening) if bridged else opening
        while chunk := page.read(_CHUNK_SIZE):
            yield chunk
