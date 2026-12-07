"""Arcade Database (adb.arcadeitalia.net) by motoschifo, matched by MAME romset short name.

Replies are cached in Redis, unknown names included, so a rescan asks again only
once the entry expires.
"""

import json
import re
from typing import Final, NotRequired, TypedDict, cast

from adapters.services.arcadedb import ARCADEDB_BASE_URL, ArcadeDBService
from adapters.services.arcadedb_types import ArcadeDBGame
from config import ARCADEDB_API_ENABLED
from handler.redis_handler import async_cache
from logger.logger import log
from models.base import compute_file_name_no_ext, compute_file_name_no_tags
from models.rom import ARCADEDB_ID_MAX_LENGTH
from utils.arcade_platforms import MAME_SHORTNAME_PLATFORMS
from utils.datetime import parse_utc_timestamp

from .base_handler import BaseRom, MetadataHandler

ARCADEDB_PLATFORMS: Final = MAME_SHORTNAME_PLATFORMS

# MAME short names are lowercase letters, digits and underscores. Anything
# else can't be a romset, so it never costs a request.
ROMSET_NAME_REGEX: Final = re.compile(rf"^[a-z0-9_]{{1,{ARCADEDB_ID_MAX_LENGTH}}}$")

ARCADEDB_CACHE_KEY: Final = "romm:arcadedb:{game_name}"
ARCADEDB_CACHE_TTL_SECONDS: Final = 30 * 24 * 60 * 60
# Stored for a name the service doesn't know, so it isn't asked again.
_MISS: Final = "{}"

ARCADEDB_HEARTBEAT_ROMSET: Final = "pacman"
# ROMs whose artwork was skipped while requests were paused, for the next scan.
ARCADEDB_MEDIA_PENDING_KEY: Final = "romm:arcadedb:media_pending"

# The history opens with a "published N years ago:" line, which goes stale, and
# heads its later sections (technical notes, ports) like "- TECHNICAL -".
_HISTORY_AGE_LINE: Final = re.compile(r"^[^\n]*\bago:\s*\n+")
_HISTORY_SECTION_HEADING: Final = re.compile(r"^- [A-Z][A-Z &/]* -$", re.MULTILINE)


class ArcadeDBMetadata(TypedDict):
    # Shared keys keep the other providers' names and shapes.
    genres: NotRequired[list[str]]
    companies: NotRequired[list[str]]
    franchises: NotRequired[list[str]]
    player_count: NotRequired[str]
    first_release_date: NotRequired[int]
    # Arcade-specific.
    arcadedb_url: NotRequired[str]
    game_name: NotRequired[str]
    parent: NotRequired[str]
    title: NotRequired[str]
    year: NotRequired[str]
    players: NotRequired[int]
    player_modes: NotRequired[str]
    controls: NotRequired[str]
    buttons: NotRequired[int]
    screen_orientation: NotRequired[str]
    screen_resolution: NotRequired[str]
    emulation_status: NotRequired[str]
    mame_version: NotRequired[str]
    rating: NotRequired[int]
    languages: NotRequired[list[str]]
    history: NotRequired[str]
    history_copyright_short: NotRequired[str]
    history_copyright_long: NotRequired[str]
    youtube_video_id: NotRequired[str]


class ArcadeDBRom(BaseRom):
    arcadedb_id: str | None
    arcadedb_metadata: NotRequired[ArcadeDBMetadata]


def romset_name(fs_name: str) -> str | None:
    """The MAME short name a file or folder name stands for, if it can be one."""
    name = compute_file_name_no_ext(fs_name.strip()).lower()
    return name if ROMSET_NAME_REGEX.fullmatch(name) else None


async def mark_media_pending(rom_id: int) -> None:
    await async_cache.sadd(ARCADEDB_MEDIA_PENDING_KEY, str(rom_id))


async def clear_media_pending(rom_id: int) -> None:
    await async_cache.srem(ARCADEDB_MEDIA_PENDING_KEY, str(rom_id))


async def is_media_pending(rom_id: int) -> bool:
    return bool(await async_cache.sismember(ARCADEDB_MEDIA_PENDING_KEY, str(rom_id)))


def clean_history(history: str) -> str:
    """The history text without its opening "published N years ago" line."""
    text = history.replace("\r\n", "\n").strip()
    return _HISTORY_AGE_LINE.sub("", text, count=1).strip()


def history_summary(history: str, copyright_line: str) -> str:
    """The history's opening section, credited, for use as a summary."""
    text = clean_history(history)
    heading = _HISTORY_SECTION_HEADING.search(text)
    intro = (text[: heading.start()] if heading else text).strip()
    if not intro:
        return ""
    return f"{intro}\n\n{copyright_line}" if copyright_line else intro


def _split_list(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def build_arcadedb_rom(game: ArcadeDBGame) -> ArcadeDBRom:
    game_name = game.get("game_name") or ""
    if not game_name:
        return ArcadeDBRom(arcadedb_id=None)

    title = game.get("title") or ""
    history = clean_history(game.get("history") or "")
    copyright_short = game.get("history_copyright_short") or ""
    genre = game.get("genre") or ""
    manufacturer = game.get("manufacturer") or ""
    series = game.get("serie") or ""

    metadata = ArcadeDBMetadata(
        arcadedb_url=game.get("url") or f"{ARCADEDB_BASE_URL}/?mame={game_name}",
        game_name=game_name,
        parent=game.get("cloneof") or "",
        title=title,
        year=game.get("year") or "",
        genres=[genre] if genre else [],
        companies=[manufacturer] if manufacturer else [],
        franchises=[series] if series else [],
        player_modes=game.get("nplayers") or "",
        controls=game.get("input_controls") or "",
        screen_orientation=game.get("screen_orientation") or "",
        screen_resolution=game.get("screen_resolution") or "",
        emulation_status=game.get("status") or "",
        mame_version=game.get("emulator_name") or "",
        languages=_split_list(game.get("languages") or ""),
        history=history,
        history_copyright_short=copyright_short,
        history_copyright_long=game.get("history_copyright_long") or "",
        youtube_video_id=game.get("youtube_video_id") or "",
    )
    # A zero is ADB's "unknown" for these, not a real count or score.
    for key, value in (
        ("players", game.get("players")),
        ("buttons", game.get("input_buttons")),
        ("rating", game.get("rate")),
    ):
        if isinstance(value, int) and value > 0:
            metadata[key] = value  # type: ignore[literal-required]
    players = metadata.get("players")
    if players:
        metadata["player_count"] = f"1-{players}" if players > 1 else "1"
    # MAME marks an uncertain year with "?" digits, like "198?".
    release_date = parse_utc_timestamp(metadata.get("year"), ("%Y",))
    if release_date is not None:
        metadata["first_release_date"] = release_date

    flyer = game.get("url_image_flyer") or ""
    title_screen = game.get("url_image_title") or ""
    ingame = game.get("url_image_ingame") or ""
    screenshots = [url for url in (title_screen, ingame) if url]

    return ArcadeDBRom(
        arcadedb_id=game_name,
        name=game.get("short_title") or compute_file_name_no_tags(title) or game_name,
        summary=history_summary(history, copyright_short) if history else "",
        url_cover=flyer or title_screen or ingame,
        url_screenshots=screenshots,
        arcadedb_metadata=metadata,
    )


class ArcadeDBHandler(MetadataHandler):
    def __init__(self) -> None:
        self.service = ArcadeDBService()

    @classmethod
    def is_enabled(cls) -> bool:
        return ARCADEDB_API_ENABLED

    async def heartbeat(self) -> bool:
        async def probe() -> bool:
            game = await self.service.query_mame(ARCADEDB_HEARTBEAT_ROMSET)
            return bool(game and game.get("game_name") == ARCADEDB_HEARTBEAT_ROMSET)

        return await self._heartbeat("Arcade Database API", probe)

    async def _query(self, game_name: str) -> ArcadeDBGame | None:
        key = ARCADEDB_CACHE_KEY.format(game_name=game_name)
        cached = await async_cache.get(key)
        if cached is not None:
            try:
                stored = json.loads(cached)
            except ValueError:
                stored = None
            if isinstance(stored, dict):
                return cast(ArcadeDBGame, stored) if stored else None

        game = await self.service.query_mame(game_name)
        await async_cache.set(
            key, json.dumps(game) if game else _MISS, ex=ARCADEDB_CACHE_TTL_SECONDS
        )
        return game

    async def get_rom_by_id(self, arcadedb_id: str) -> ArcadeDBRom:
        """Look a romset up by its MAME short name."""
        if not self.is_enabled():
            return ArcadeDBRom(arcadedb_id=None)
        game_name = romset_name(str(arcadedb_id))
        if not game_name:
            return ArcadeDBRom(arcadedb_id=None)
        game = await self._query(game_name)
        if not game:
            log.debug("Arcade Database has no romset named %s", game_name)
            return ArcadeDBRom(arcadedb_id=None)
        return build_arcadedb_rom(game)

    async def get_rom(self, fs_name: str, platform_slug: str) -> ArcadeDBRom:
        """Look a file up by the romset its name stands for."""
        if not self.is_enabled() or platform_slug not in ARCADEDB_PLATFORMS:
            return ArcadeDBRom(arcadedb_id=None)
        game_name = romset_name(fs_name)
        if not game_name:
            return ArcadeDBRom(arcadedb_id=None)
        return await self.get_rom_by_id(game_name)
