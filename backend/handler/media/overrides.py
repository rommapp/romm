"""Artwork a user supplies for a rom through the platform's ES-DE media folders.

A file at ``<platform>/<media folder>/<rom name>.<ext>`` overrides every
provider's art of its type. It gets there by upload or by hand, and a scan
records what each folder holds for each rom.
"""

import filecmp
import os
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final

from config.config_manager import PLATFORM_MEDIA_DIRS, MetadataMediaType
from handler.database import db_rom_media_override_handler
from handler.filesystem import (
    fs_platform_handler,
    fs_resource_handler,
    fs_rom_handler,
)
from logger.formatter import highlight as hl
from logger.logger import log
from models.platform import Platform
from models.rom import Rom, RomMediaOverride, RomMediaType
from utils.filesystem import join_rel_path, rel_platform_folder
from utils.media_types import (
    SCREENSHOT_UPLOAD_EXTENSIONS,
    esde_media_rank,
    is_allowed_image_file,
    is_allowed_video_file,
)

OVERRIDE_DIRS: Final[dict[RomMediaType, str]] = {
    media_type: PLATFORM_MEDIA_DIRS[media_type.value] for media_type in RomMediaType
}

# A scraped copy lands in the gamelist provider's metadata too, so only the
# other providers' files mark a folder file as a copy RomM already holds.
_COPY_SOURCE_COLUMNS: Final = (
    "ss_metadata",
    "launchbox_metadata",
    "gog_metadata",
)

_UPLOAD_CHUNK_SIZE: Final = 1024 * 1024


class InvalidMediaFileException(Exception):
    """An upload whose extension its media type doesn't take."""


def accepts_file(media_type: RomMediaType, file_name: str) -> bool:
    """Whether a folder file can supply `media_type`."""
    if media_type == RomMediaType.VIDEO:
        return is_allowed_video_file(file_name)
    return is_allowed_image_file(file_name)


def accepts_upload(media_type: RomMediaType, file_name: str) -> bool:
    """Whether an upload can supply `media_type`; images keep to what every browser renders."""
    if media_type == RomMediaType.VIDEO:
        return is_allowed_video_file(file_name)
    return os.path.splitext(file_name)[1].lower() in SCREENSHOT_UPLOAD_EXTENSIONS


def media_folder(platform: Platform, rom_fs_path: str, media_type: RomMediaType) -> str:
    """The folder, relative to the library, holding a rom's `media_type` file.

    A rom nested below its platform folder has its media nested the same way,
    as the gamelist and Pegasus exports place it.
    """
    platform_dir = fs_platform_handler.get_platform_fs_structure(platform.fs_slug)
    return join_rel_path(
        platform_dir,
        OVERRIDE_DIRS[media_type],
        rel_platform_folder(rom_fs_path, platform_dir),
    )


def _media_names(fs_name: str, fs_name_no_ext: str) -> tuple[str, ...]:
    # ES-DE names a folder rom's media after the whole name, a file's after its stem.
    return tuple(dict.fromkeys((fs_name, fs_name_no_ext)))


class FolderIndex:
    """Each media folder's files by stem, read once per folder and best format first."""

    def __init__(self) -> None:
        self._folders: dict[str, dict[str, list[str]]] = {}

    def files(self, folder: str, stem: str) -> list[str]:
        if folder not in self._folders:
            self._folders[folder] = self._read(folder)
        return self._folders[folder].get(stem, [])

    @staticmethod
    def _read(folder: str) -> dict[str, list[str]]:
        try:
            with os.scandir(fs_rom_handler.validate_path(folder)) as entries:
                names = sorted(
                    (entry.name for entry in entries if entry.is_file()),
                    key=esde_media_rank,
                )
        except (OSError, ValueError):
            return {}
        stems: dict[str, list[str]] = {}
        for name in names:
            stems.setdefault(os.path.splitext(name)[0], []).append(name)
        return stems


@dataclass(frozen=True)
class FolderFile:
    path: str
    size_bytes: int
    last_modified: float


def find_folder_file(
    index: FolderIndex,
    platform: Platform,
    media_type: RomMediaType,
    *,
    fs_path: str,
    fs_name: str,
    fs_name_no_ext: str,
) -> FolderFile | None:
    """The file a rom's media folder holds for `media_type`, if any."""
    folder = media_folder(platform, fs_path, media_type)
    for name in _media_names(fs_name, fs_name_no_ext):
        for file_name in index.files(folder, name):
            if not accepts_file(media_type, file_name):
                continue
            path = f"{folder}/{file_name}"
            try:
                st = fs_rom_handler.validate_path(path).stat()
            except (OSError, ValueError):
                continue
            return FolderFile(path, st.st_size, st.st_mtime)
    return None


def _held_files(rom: Rom) -> list[Path]:
    """The cover and provider art RomM stores for a rom, as absolute paths."""
    paths: list[str] = [rom.path_cover_l] if rom.path_cover_l else []
    for column in _COPY_SOURCE_COLUMNS:
        paths += [
            media.path
            for media in fs_resource_handler.recorded_media(
                getattr(rom, column) or {}, MetadataMediaType
            )
        ]
    held: list[Path] = []
    for path in dict.fromkeys(paths):
        try:
            held.append(fs_resource_handler.validate_path(path))
        except ValueError:
            continue
    return held


def is_copy_of_held_art(rom: Rom, folder_file: FolderFile) -> bool:
    """Whether a folder file is byte for byte art RomM already stores for the rom,
    as a gamelist or Pegasus export leaves behind."""
    try:
        source = fs_rom_handler.validate_path(folder_file.path)
    except ValueError:
        return False
    for held in _held_files(rom):
        try:
            if held.stat().st_size == folder_file.size_bytes and filecmp.cmp(
                source, held, shallow=False
            ):
                return True
        except OSError:
            continue
    return False


def sync_platform_overrides(
    platform: Platform, rom_ids: Collection[int] | None = None
) -> set[int]:
    """Record what the platform's media folders hold for its roms.

    Args:
        platform: The platform whose folders are read.
        rom_ids: Only these roms; all of the platform's when None.

    Returns:
        The ids of the roms whose overrides changed.
    """
    index = FolderIndex()
    existing: dict[tuple[int, RomMediaType], RomMediaOverride] = {
        (o.rom_id, o.media_type): o
        for o in db_rom_media_override_handler.get_overrides_for_platform(
            platform.id, rom_ids
        )
    }

    found: dict[tuple[int, RomMediaType], FolderFile] = {}
    for (
        rom_id,
        fs_path,
        fs_name,
        fs_name_no_ext,
    ) in db_rom_media_override_handler.get_rom_names(platform.id, rom_ids):
        for media_type in RomMediaType:
            folder_file = find_folder_file(
                index,
                platform,
                media_type,
                fs_path=fs_path,
                fs_name=fs_name,
                fs_name_no_ext=fs_name_no_ext,
            )
            if folder_file is not None:
                found[(rom_id, media_type)] = folder_file

    def unchanged(key: tuple[int, RomMediaType], folder_file: FolderFile) -> bool:
        override = existing.get(key)
        return (
            override is not None
            and override.file_path == folder_file.path
            and override.file_size_bytes == folder_file.size_bytes
            and override.last_modified == folder_file.last_modified
        )

    changed = {key: f for key, f in found.items() if not unchanged(key, f)}
    roms = {
        rom.id: rom
        for rom in db_rom_media_override_handler.get_roms(
            {rom_id for rom_id, _ in changed}
        )
    }

    touched: set[int] = set()
    for (rom_id, media_type), folder_file in changed.items():
        rom = roms.get(rom_id)
        if rom is None or is_copy_of_held_art(rom, folder_file):
            found.pop((rom_id, media_type))
            continue
        db_rom_media_override_handler.set_override(
            rom_id,
            media_type,
            file_path=folder_file.path,
            file_size_bytes=folder_file.size_bytes,
            last_modified=folder_file.last_modified,
        )
        touched.add(rom_id)

    gone = [o for key, o in existing.items() if key not in found]
    db_rom_media_override_handler.delete_overrides([o.id for o in gone])
    touched.update(o.rom_id for o in gone)

    if touched:
        log.info(
            f"Media folder overrides changed for {len(touched)} rom(s) on {hl(platform.name)}"
        )
    return touched


def _matching_files(
    platform: Platform, rom: Rom, media_type: RomMediaType
) -> Iterable[str]:
    """Every file in the rom's media folder that could supply `media_type`."""
    index = FolderIndex()
    folder = media_folder(platform, rom.fs_path, media_type)
    for name in _media_names(rom.fs_name, rom.fs_name_no_ext):
        for file_name in index.files(folder, name):
            if accepts_file(media_type, file_name):
                yield f"{folder}/{file_name}"


async def store_override(
    platform: Platform,
    rom: Rom,
    media_type: RomMediaType,
    upload: BinaryIO,
    file_name: str,
) -> RomMediaOverride:
    """Write an upload into the rom's media folder and record it as the override.

    Other files that could supply the type for the rom are removed, so the
    upload is what a later scan finds.

    Raises:
        InvalidMediaFileException: The extension doesn't suit `media_type`.
    """
    if not accepts_upload(media_type, file_name):
        raise InvalidMediaFileException(
            f"A {media_type.value} can't be a {os.path.splitext(file_name)[1] or 'file without an extension'}"
        )

    folder = media_folder(platform, rom.fs_path, media_type)
    target_name = f"{rom.fs_name_no_ext}{os.path.splitext(file_name)[1].lower()}"
    target = f"{folder}/{target_name}"
    stale = [
        path for path in _matching_files(platform, rom, media_type) if path != target
    ]

    async with fs_rom_handler.write_file_streamed(folder, target_name) as f:
        while chunk := upload.read(_UPLOAD_CHUNK_SIZE):
            await f.write(chunk)

    for path in stale:
        await _remove_quietly(path)

    st = fs_rom_handler.validate_path(target).stat()
    log.info(
        f"Stored the {media_type.value} override for {hl(rom.fs_name)} at {target}"
    )
    return db_rom_media_override_handler.set_override(
        rom.id,
        media_type,
        file_path=target,
        file_size_bytes=st.st_size,
        last_modified=st.st_mtime,
    )


async def remove_override(
    platform: Platform, rom: Rom, override: RomMediaOverride | None
) -> None:
    """Delete every folder file that could supply the override's type, and its record."""
    if override is None:
        return
    paths: Sequence[str] = list(
        dict.fromkeys(
            [override.file_path, *_matching_files(platform, rom, override.media_type)]
        )
    )
    for path in paths:
        await _remove_quietly(path)
    db_rom_media_override_handler.delete_overrides([override.id])
    log.info(f"Removed the {override.media_type.value} override for {hl(rom.fs_name)}")


async def _remove_quietly(path: str) -> None:
    try:
        await fs_rom_handler.remove_file(path)
    except FileNotFoundError:
        pass
