"""Serves HTML5 games to a sandboxed frame, which can't send the session cookie."""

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

# Each file the game loads renews its token, so this bounds an idle game.
TOKEN_TTL_SECONDS: Final = 12 * 60 * 60

INDEX_NAMES: Final = ("index.html", "index.htm")

# Served from the frontend's public folder. Gives a page storage its sandbox denies.
BRIDGE_TAG: Final = b'<script src="/html5-bridge.js"></script>'

# Without allow-same-origin, so a game can't act as the signed-in user. Only this
# server is reachable, which keeps a game from reporting home or probing the LAN.
CONTENT_SECURITY_POLICY: Final = "; ".join(
    (
        "sandbox allow-scripts allow-forms allow-modals allow-pointer-lock",
        "default-src 'self' data: blob: 'unsafe-inline' 'unsafe-eval'",
        "object-src 'none'",
        "form-action 'none'",
        "frame-ancestors 'self'",
    )
)

_CHUNK_SIZE: Final = 1024 * 1024
# The bridge must run before the game's first script, so it goes as early as the
# markup allows without pushing the page into quirks mode.
_HEAD_TAG: Final = re.compile(rb"<head(?:\s[^>]*)?>", re.IGNORECASE)
_PREAMBLE: Final = re.compile(
    rb"\A(?:\xef\xbb\xbf)?(?:\s+|<!--.*?-->|<!doctype[^>]*>|<html(?:\s[^>]*)?>)*",
    re.IGNORECASE | re.DOTALL,
)


class Html5Launch(NamedTuple):
    user_id: int
    rom_id: int


def _token_key(token: str) -> str:
    return f"html5-launch:{token}"


def create_token(launch: Html5Launch) -> str:
    """A token that reads one game's files as one user."""
    token = secrets.token_urlsafe(32)
    sync_cache.set(_token_key(token), json.dumps(launch), ex=TOKEN_TTL_SECONDS)
    return token


def resolve_token(token: str) -> Html5Launch | None:
    """The launch a live token belongs to, renewing the token."""
    value = sync_cache.getex(_token_key(token), ex=TOKEN_TTL_SECONDS)
    return Html5Launch(*json.loads(as_text(value))) if value else None


def launch_user(user_id: int) -> User | None:
    """The user a launch belongs to, or None once they can no longer sign in."""
    if user_id == KIOSK_USER_ID:
        return User.kiosk_mode_user() if KIOSK_MODE else None
    user = db_user_handler.get_user(user_id)
    return user if user and user.enabled else None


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
    preamble = _PREAMBLE.match(html)
    at = preamble.end() if preamble else 0
    if head := _HEAD_TAG.match(html, at):
        at = head.end()
    return html[:at] + BRIDGE_TAG + html[at:]


def stream_page(disk_path: str | Path) -> Iterator[bytes]:
    """A page's bytes with the bridge added, for games that inline all their assets."""
    with open(disk_path, "rb") as page:
        yield inject_bridge(page.read(_CHUNK_SIZE))
        while chunk := page.read(_CHUNK_SIZE):
            yield chunk
