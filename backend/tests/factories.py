from datetime import datetime, timedelta, timezone
from typing import Any

from adapters.services.steam_types import SteamPlayerSummary
from handler.auth.base_handler import auth_handler
from handler.database import (
    db_client_token_handler,
    db_firmware_handler,
    db_platform_handler,
    db_play_session_handler,
    db_rom_handler,
    db_save_handler,
    db_screenshot_handler,
    db_state_handler,
    db_steam_library_handler,
    db_user_handler,
)
from handler.scan_handler import PHYSICAL_FS_SUBDIR
from handler.steam_library.library import STEAM_FS_SUBDIR
from models.assets import Save, Screenshot, State
from models.client_token import ClientToken
from models.firmware import Firmware
from models.platform import Platform
from models.play_session import PlaySession
from models.rom import Rom, RomFile
from models.steam_library import SteamLibraryEntry
from models.user import User
from utils.psn import PKG_CONTENT_ID_OFFSET, PKG_MAGIC

STEAM_ID = "76561197960287930"


def make_platform(slug: str, /, **overrides: Any) -> Platform:
    """Persist a platform whose folder and display name derive from `slug`."""
    fields: dict[str, Any] = {
        "slug": slug,
        "fs_slug": slug,
        "name": slug.replace("-", " ").title(),
    }
    return db_platform_handler.add_platform(Platform(**(fields | overrides)))


def make_rom(
    platform: Platform,
    name: str,
    /,
    *,
    fs_stem: str | None = None,
    fs_extension: str = "zip",
    **overrides: Any,
) -> Rom:
    """Persist a ROM whose slug and filename fields derive from `name`.

    Args:
        fs_stem: The filename without its extension, defaulting to `name`.
        fs_extension: The file extension, or empty for a folder ROM.
    """
    stem = name if fs_stem is None else fs_stem
    fields: dict[str, Any] = {
        "platform_id": platform.id,
        "name": name,
        "slug": name.lower().replace(" ", "-"),
        "fs_name": f"{stem}.{fs_extension}" if fs_extension else stem,
        "fs_name_no_tags": stem,
        "fs_name_no_ext": stem,
        "fs_extension": fs_extension,
        "fs_path": f"{platform.slug}/roms",
    }
    return db_rom_handler.add_rom(Rom(**(fields | overrides)))


def make_rom_file(rom: Rom, file_name: str, /, **overrides: Any) -> RomFile:
    """Persist a file of `rom` inside its folder, which makes it a folder rom."""
    fields: dict[str, Any] = {
        "rom_id": rom.id,
        "file_name": file_name,
        "file_path": f"{rom.fs_path}/{rom.fs_name}",
    }
    return db_rom_handler.add_rom_file(RomFile(**(fields | overrides)))


def make_physical_rom(
    platform: Platform, user: User, name: str = "Hades", **overrides: Any
) -> Rom:
    """Persist a physical game named `name` and give `user` its per-rom data row."""
    rom = make_rom(
        platform,
        name,
        fs_extension="",
        fs_path=f"{platform.slug}/roms/{PHYSICAL_FS_SUBDIR}",
        fs_size_bytes=0,
        is_physical=True,
        **overrides,
    )
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=user.id)
    return rom


def make_metadata_only_rom(
    platform: Platform, user: User, app_id: int = 1145360, name: str = "Hades"
) -> Rom:
    """Persist a Steam game a library import added, and give `user` its per-rom data row."""
    rom = make_rom(
        platform,
        name,
        fs_stem=f"{name} (steam-{app_id})",
        fs_extension="",
        fs_path=f"{platform.slug}/roms/{STEAM_FS_SUBDIR}",
        fs_size_bytes=0,
        steam_id=app_id,
        is_metadata_only=True,
    )
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=user.id)
    return rom


def make_pkg_header(content_id: str, /, *, magic: bytes = PKG_MAGIC) -> bytes:
    """Return the header of a PlayStation package that carries `content_id`."""
    header = bytearray(0xC0)
    header[: len(magic)] = magic
    raw = content_id.encode()
    header[PKG_CONTENT_ID_OFFSET : PKG_CONTENT_ID_OFFSET + len(raw)] = raw
    return bytes(header)


def make_esrb_rated_rom(platform: Platform, name: str, esrb: str, /) -> Rom:
    """Persist a ROM whose only age rating is IGDB's ESRB `esrb`."""
    return make_rom(
        platform,
        name,
        igdb_metadata={
            "age_ratings": [
                {"category": "ESRB", "rating": esrb, "rating_cover_url": ""}
            ]
        },
    )


def make_steam_library_entry(
    user: User, rom: Rom, /, **overrides: Any
) -> SteamLibraryEntry:
    """Link `user` to `STEAM_ID` and make `rom`'s Steam app their whole library."""
    assert rom.steam_id is not None
    db_user_handler.update_user(user.id, {"steam_id": STEAM_ID})
    entry = SteamLibraryEntry(rom_id=rom.id, steam_app_id=rom.steam_id, **overrides)
    db_steam_library_handler.replace_entries(user.id, STEAM_ID, [entry])
    return entry


def _asset_fields(rom: Rom, user: User, file_name: str, folder: str) -> dict[str, Any]:
    return {
        "rom_id": rom.id,
        "user_id": user.id,
        "file_name": file_name,
        "file_path": f"{rom.platform_slug}/{folder}",
    }


def make_play_session(
    rom: Rom | None, user: User, duration_ms: int, /, **overrides: Any
) -> PlaySession:
    """Persist a play session that ended just now, unless `start_time` says otherwise."""
    start_time = overrides.pop(
        "start_time", datetime.now(timezone.utc) - timedelta(milliseconds=duration_ms)
    )
    (play_session,) = db_play_session_handler.add_sessions(
        [
            PlaySession(
                rom_id=rom.id if rom else None,
                user_id=user.id,
                start_time=start_time,
                end_time=start_time + timedelta(milliseconds=duration_ms),
                duration_ms=duration_ms,
                **overrides,
            )
        ]
    )
    return play_session


def make_save(rom: Rom, user: User, file_name: str, /, **overrides: Any) -> Save:
    """Persist a save; the model derives the filename parts from `file_name`."""
    fields = _asset_fields(rom, user, file_name, "saves")
    return db_save_handler.add_save(Save(**(fields | overrides)))


def make_state(rom: Rom, user: User, file_name: str, /, **overrides: Any) -> State:
    """Persist a state; the model derives the filename parts from `file_name`."""
    fields = _asset_fields(rom, user, file_name, "states")
    return db_state_handler.add_state(State(**(fields | overrides)))


def make_screenshot(
    rom: Rom, user: User, file_name: str, /, **overrides: Any
) -> Screenshot:
    """Persist a screenshot; the model derives the filename parts from `file_name`."""
    fields = _asset_fields(rom, user, file_name, "screenshots")
    return db_screenshot_handler.add_screenshot(Screenshot(**(fields | overrides)))


def make_firmware(
    platform: Platform, file_name: str, /, *, missing: bool = False, **overrides: Any
) -> Firmware:
    """Persist a BIOS file row, present on disk unless `missing`."""
    fields: dict[str, Any] = {
        "platform_id": platform.id,
        "file_name": file_name,
        "file_path": f"{platform.fs_slug}/bios",
        "file_size_bytes": 1024,
        "crc_hash": "crc",
        "md5_hash": "md5",
        "sha1_hash": "sha1",
        "missing_from_fs": missing,
    }
    return db_firmware_handler.add_firmware(Firmware(**(fields | overrides)))


def make_device_token(
    user: User,
    device_id: str | None,
    /,
    *,
    scopes: str = "devices.read devices.write roms.read",
    expires_at: datetime | None = None,
    **overrides: Any,
) -> tuple[ClientToken, str]:
    """Persist a client token bound to `device_id`, or unbound when it is None.

    Returns:
        The stored token and the raw `rmm_` credential a client sends.
    """
    raw_token = auth_handler.generate_client_token()
    fields: dict[str, Any] = {
        "user_id": user.id,
        "name": "Handheld",
        "hashed_token": auth_handler.hash_client_token(raw_token),
        "scopes": scopes,
        "expires_at": expires_at,
        "device_id": device_id,
    }
    token = db_client_token_handler.add_token(ClientToken(**(fields | overrides)))
    return token, raw_token


def steam_player_summary(
    steam_id: str = STEAM_ID, name: str = "Gabe"
) -> SteamPlayerSummary:
    """A public GetPlayerSummaries entry, as Steam returns it."""
    return {
        "steamid": steam_id,
        "personaname": name,
        "profileurl": f"https://steamcommunity.com/profiles/{steam_id}/",
        "communityvisibilitystate": 3,
    }
