"""Importing the games a linked Steam account owns into the library."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Final

from adapters.services.steam import SteamWebAPIError
from adapters.services.steam_types import SteamOwnedGame
from exceptions.fs_exceptions import PlatformAlreadyExistsException
from handler.database import db_platform_handler, db_steam_library_handler
from handler.filesystem import fs_platform_handler, fs_resource_handler
from handler.metadata import meta_steam_handler
from handler.metadata.steam_handler import STEAM_PLATFORMS
from handler.redis_handler import redis_lock
from handler.scan_handler import build_physical_fs_path, scan_platform
from logger.logger import log
from models.platform import Platform
from models.rom import Rom
from models.steam_library import SteamLibraryEntry
from models.user import User
from utils.filesystem import sanitize_filename
from utils.platform_slugs import UniversalPlatformSlug as UPS

from .achievements import queue_steam_achievements_sync
from .client import SteamLibraryError, steam_web_api
from .smart_collections import (
    refresh_library_collections,
    refresh_ownership_collections,
)

# Metadata-only games sit in a folder no scan lists, like physical games do.
STEAM_FS_SUBDIR: Final = ".steam"
STEAM_LIBRARY_PLATFORM: Final = UPS.WIN
# Long enough for another sync to finish creating the platform, metadata lookup included.
STEAM_LIBRARY_PLATFORM_LOCK_TIMEOUT_SECONDS: Final = 300


@dataclass
class SteamSyncResult:
    owned: int = 0
    linked: int = 0
    created: int = 0
    removed: int = 0
    # Metadata-only copies deleted because a game someone added stands in for them.
    duplicates_removed: int = 0
    # Metadata-only roms no metadata source matched yet, new ones included.
    unmatched_rom_ids: list[int] = field(default_factory=list)
    # Games without a file that another source matched but Steam never did.
    missing_steam_rom_ids: list[int] = field(default_factory=list)


async def _remove_superseded_metadata_only_roms(rom_ids: dict[int, int]) -> int:
    """Delete metadata-only copies of games someone has since added by hand."""
    deleted = db_steam_library_handler.delete_superseded_metadata_only_roms(rom_ids)
    for rom in deleted:
        try:
            await fs_resource_handler.remove_directory(rom.fs_resources_path)
        except FileNotFoundError:
            pass
    if deleted:
        log.info(
            f"Removed {len(deleted)} Steam metadata-only duplicates of added games"
        )
    refresh_library_collections([rom.id for rom in deleted])
    return len(deleted)


async def steam_library_platform() -> Platform:
    """The platform metadata-only Steam games go on, creating its folder if needed."""
    platform = db_platform_handler.get_platform_by_slug(STEAM_LIBRARY_PLATFORM)
    if platform is not None:
        return platform

    fs_slug = STEAM_LIBRARY_PLATFORM.value
    # Platform slugs aren't unique, so two first syncs would each add one.
    try:
        async with redis_lock(
            f"steam_library_platform:{fs_slug}",
            timeout_seconds=STEAM_LIBRARY_PLATFORM_LOCK_TIMEOUT_SECONDS,
        ):
            platform = db_platform_handler.get_platform_by_slug(STEAM_LIBRARY_PLATFORM)
            if platform is not None:
                return platform

            try:
                await fs_platform_handler.add_platform(fs_slug=fs_slug)
            except PlatformAlreadyExistsException:
                pass
            except OSError as exc:
                raise SteamLibraryError(
                    f"Could not create the {fs_slug!r} platform folder for Steam games"
                ) from exc

            return db_platform_handler.add_platform(
                await scan_platform(fs_slug, [fs_slug])
            )
    except TimeoutError as exc:
        raise SteamLibraryError(
            f"Timed out creating the {fs_slug!r} platform for Steam games"
        ) from exc


def _metadata_only_rom(platform: Platform, game: SteamOwnedGame) -> Rom:
    app_id = game["appid"]
    name = game.get("name") or f"Steam app {app_id}"
    return Rom(
        platform_id=platform.id,
        # The tag lets the Steam provider match by id, as it does for files.
        fs_name=sanitize_filename(f"{name} (steam-{app_id})"),
        fs_path=build_physical_fs_path(platform, subdir=STEAM_FS_SUBDIR),
        fs_size_bytes=0,
        name=name,
        steam_id=app_id,
        is_metadata_only=True,
        url_cover="",
        url_manual="",
        url_screenshots=[],
    )


def _last_played(game: SteamOwnedGame) -> datetime | None:
    # Steam sends 0 for a game never played.
    timestamp = game.get("rtime_last_played")
    return datetime.fromtimestamp(timestamp, timezone.utc) if timestamp else None


async def sync_steam_library(user: User) -> SteamSyncResult:
    """Make the user's Steam library entries match what their account owns.

    Raises:
        SteamLibraryError: The account isn't linked, Steam can't list its games,
            or the account changed during the sync.
    """
    steam_id = user.steam_id
    if not steam_id:
        raise SteamLibraryError(f"{user.username} has no linked Steam account")

    try:
        games = await steam_web_api().get_owned_games(steam_id)
    except SteamWebAPIError as exc:
        raise SteamLibraryError(str(exc)) from exc
    if games is None:
        raise SteamLibraryError(
            "Steam keeps this account's games private. Set the profile's "
            "Game details to Public in Steam's privacy settings"
        )

    platform = await steam_library_platform()
    rom_ids = db_steam_library_handler.get_rom_ids_by_steam_app_id(
        [slug.value for slug in STEAM_PLATFORMS],
        [game["appid"] for game in games],
    )
    result = SteamSyncResult(owned=len(games), linked=len(rom_ids))

    metadata_only = db_steam_library_handler.add_metadata_only_roms(
        [
            _metadata_only_rom(platform, game)
            for game in games
            if game["appid"] not in rom_ids
        ]
    )
    rom_ids.update(metadata_only.rom_ids)
    result.created = len(metadata_only.created_ids)

    entries = [
        SteamLibraryEntry(
            rom_id=rom_ids[game["appid"]],
            steam_app_id=game["appid"],
            playtime_minutes=game.get("playtime_forever", 0),
            last_played_at=_last_played(game),
        )
        for game in games
        if game["appid"] in rom_ids
    ]

    changes = db_steam_library_handler.replace_entries(user.id, steam_id, entries)
    if changes is None:
        raise SteamLibraryError(
            f"{user.username}'s Steam account changed during the sync"
        )
    result.removed = len(changes.removed)
    refresh_ownership_collections(user.id, [*changes.added, *changes.removed])
    refresh_library_collections(metadata_only.created_ids)
    result.duplicates_removed = await _remove_superseded_metadata_only_roms(rom_ids)
    owned_rom_ids = [entry.rom_id for entry in entries]
    result.unmatched_rom_ids = (
        db_steam_library_handler.get_unmatched_metadata_only_rom_ids(owned_rom_ids)
    )
    if meta_steam_handler.is_enabled():
        unmatched = set(result.unmatched_rom_ids)
        result.missing_steam_rom_ids = [
            rom_id
            for rom_id in db_steam_library_handler.get_file_less_rom_ids_without_steam_data(
                owned_rom_ids
            )
            if rom_id not in unmatched
        ]
    queue_steam_achievements_sync(user.id)
    return result
