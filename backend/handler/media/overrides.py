"""Artwork from files in a platform's ES-DE media folders, shown for a rom ahead of every provider's."""

import filecmp
import math
import os
import posixpath
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, Final

from config.config_manager import (
    MEDIA_FOLDER_TYPES,
    PLATFORM_MEDIA_DIRS,
    MetadataMediaType,
)
from handler.database import db_rom_handler, db_rom_media_override_handler
from handler.filesystem import (
    fs_platform_handler,
    fs_resource_handler,
    fs_rom_handler,
)
from logger.formatter import highlight as hl
from logger.logger import log
from models.platform import Platform
from models.rom import Rom, RomMediaOverride, media_overrides_from
from utils.filesystem import join_rel_path, rel_platform_folder
from utils.media_types import (
    esde_media_rank,
    is_allowed_image_file,
    is_allowed_screenshot_upload,
    is_allowed_video_file,
)

# A scraped copy lands in the gamelist provider's metadata too, so only the
# other providers' files mark a folder file as a copy RomM already holds.
_COPY_SOURCE_COLUMNS: Final = (
    "ss_metadata",
    "launchbox_metadata",
    "gog_metadata",
)

_UPLOAD_CHUNK_SIZE: Final = 1024 * 1024

# MySQL's JSON columns can return a float a fraction of a microsecond off.
_MTIME_TOLERANCE_SECONDS: Final = 1e-6


class InvalidMediaFileException(Exception):
    """Raised when an upload's extension doesn't suit its media type."""


def accepts_file(media_type: MetadataMediaType, file_name: str) -> bool:
    """Whether a folder file can supply `media_type`."""
    if media_type == MetadataMediaType.VIDEO:
        return is_allowed_video_file(file_name)
    return is_allowed_image_file(file_name)


def accepts_upload(media_type: MetadataMediaType, file_name: str) -> bool:
    """Whether an upload can supply `media_type`; images are limited to formats every browser renders."""
    if media_type == MetadataMediaType.VIDEO:
        return is_allowed_video_file(file_name)
    return is_allowed_screenshot_upload(file_name)


def media_folder(
    platform: Platform, rom_fs_path: str, media_type: MetadataMediaType
) -> str:
    """The folder, relative to the library, holding a rom's `media_type` file, nested like the rom below its platform folder."""
    return _media_folder(
        fs_platform_handler.get_platform_fs_structure(platform.fs_slug),
        rom_fs_path,
        media_type,
    )


def _media_folder(
    platform_dir: str, rom_fs_path: str, media_type: MetadataMediaType
) -> str:
    return join_rel_path(
        platform_dir,
        PLATFORM_MEDIA_DIRS[media_type.value],
        rel_platform_folder(rom_fs_path, platform_dir),
    )


def media_stem(fs_name: str, fs_name_no_ext: str, multi_file: bool) -> str:
    """The name a rom's media files carry before their extension."""
    # ES-DE uses a folder's whole name (`Game v1.1`, not `Game v1`) and a file's stem.
    return fs_name if multi_file else fs_name_no_ext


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
    platform_dir: str,
    media_type: MetadataMediaType,
    *,
    fs_path: str,
    stem: str,
) -> FolderFile | None:
    """The file a rom's media folder holds for `media_type`, if any."""
    folder = _media_folder(platform_dir, fs_path, media_type)
    for file_name in index.files(folder, stem):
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
        rom_ids: Only these roms, or all of the platform's roms when None.

    Returns:
        The ids of the roms whose overrides changed.
    """
    platform_dir = fs_platform_handler.get_platform_fs_structure(platform.fs_slug)
    index = FolderIndex()
    existing: dict[tuple[int, MetadataMediaType], RomMediaOverride] = {}
    found: dict[tuple[int, MetadataMediaType], FolderFile] = {}
    for (
        rom_id,
        fs_path,
        fs_name,
        fs_name_no_ext,
        multi_file,
        manual_metadata,
    ) in db_rom_media_override_handler.get_rom_names(platform.id, rom_ids):
        for media_type, override in media_overrides_from(
            rom_id, manual_metadata
        ).items():
            existing[(rom_id, media_type)] = override
        stem = media_stem(fs_name, fs_name_no_ext, multi_file)
        for media_type in MEDIA_FOLDER_TYPES:
            folder_file = find_folder_file(
                index, platform_dir, media_type, fs_path=fs_path, stem=stem
            )
            if folder_file is not None:
                found[(rom_id, media_type)] = folder_file

    def unchanged(key: tuple[int, MetadataMediaType], folder_file: FolderFile) -> bool:
        override = existing.get(key)
        return (
            override is not None
            and override.file_path == folder_file.path
            and override.file_size_bytes == folder_file.size_bytes
            and math.isclose(
                override.last_modified,
                folder_file.last_modified,
                rel_tol=0,
                abs_tol=_MTIME_TOLERANCE_SECONDS,
            )
        )

    changed = {key: f for key, f in found.items() if not unchanged(key, f)}
    roms = {
        rom.id: rom
        for rom in db_rom_handler.get_roms_by_ids(
            list({rom_id for rom_id, _ in changed})
        )
    }

    changes: dict[int, dict[MetadataMediaType, RomMediaOverride | None]] = {}
    for (rom_id, media_type), folder_file in changed.items():
        rom = roms.get(rom_id)
        if rom is None or is_copy_of_held_art(rom, folder_file):
            found.pop((rom_id, media_type))
            continue
        recorded = existing.get((rom_id, media_type))
        changes.setdefault(rom_id, {})[media_type] = RomMediaOverride(
            rom_id=rom_id,
            media_type=media_type,
            file_path=folder_file.path,
            file_size_bytes=folder_file.size_bytes,
            last_modified=folder_file.last_modified,
            # Moving a library can change every mtime, which doesn't make an
            # upload a file the user dropped in.
            uploaded=(
                recorded is not None
                and recorded.uploaded
                and recorded.file_path == folder_file.path
                and recorded.file_size_bytes == folder_file.size_bytes
            ),
        )
    for rom_id, media_type in existing.keys() - found.keys():
        changes.setdefault(rom_id, {})[media_type] = None

    db_rom_media_override_handler.set_overrides(changes)
    if changes:
        log.info(
            f"Media folder overrides changed for {len(changes)} rom(s) on {hl(platform.name)}"
        )
    return set(changes)


def _matching_files(
    platform: Platform, rom: Rom, media_type: MetadataMediaType
) -> Iterable[str]:
    """Every file in the rom's media folder that could supply `media_type`."""
    index = FolderIndex()
    folder = media_folder(platform, rom.fs_path, media_type)
    for file_name in index.files(folder, _rom_stem(rom)):
        if accepts_file(media_type, file_name):
            yield f"{folder}/{file_name}"


def _rom_stem(rom: Rom) -> str:
    return media_stem(rom.fs_name, rom.fs_name_no_ext, rom.multi_file)


async def store_override(
    platform: Platform,
    rom: Rom,
    media_type: MetadataMediaType,
    upload: BinaryIO,
    file_name: str,
) -> RomMediaOverride:
    """Write an upload into the rom's media folder, remove the other files that could supply its type, and record it as the override.

    Raises:
        InvalidMediaFileException: The extension doesn't suit `media_type`.
    """
    if not accepts_upload(media_type, file_name):
        raise InvalidMediaFileException(
            f"A {media_type.value} can't be a {os.path.splitext(file_name)[1] or 'file without an extension'}"
        )

    folder = media_folder(platform, rom.fs_path, media_type)
    target_name = f"{_rom_stem(rom)}{os.path.splitext(file_name)[1].lower()}"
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
    override = RomMediaOverride(
        rom_id=rom.id,
        media_type=media_type,
        file_path=target,
        file_size_bytes=st.st_size,
        last_modified=st.st_mtime,
        uploaded=True,
    )
    db_rom_media_override_handler.set_overrides({rom.id: {media_type: override}})
    log.info(
        f"Stored the {media_type.value} override for {hl(rom.fs_name)} at {target}"
    )
    return override


async def remove_override(
    platform: Platform, rom: Rom, media_type: MetadataMediaType
) -> None:
    """Delete every folder file that could supply the rom's `media_type` override, and its record."""
    override = db_rom_media_override_handler.get_override(rom.id, media_type)
    if override is None:
        return
    for path in dict.fromkeys(
        [override.file_path, *_matching_files(platform, rom, media_type)]
    ):
        await _remove_quietly(path)
    db_rom_media_override_handler.set_overrides({rom.id: {media_type: None}})
    log.info(f"Removed the {media_type.value} override for {hl(rom.fs_name)}")


async def rename_overrides(rom: Rom) -> None:
    """Give the rom's media folder files its current name, so a renamed rom keeps them."""
    stem = _rom_stem(rom)
    changes: dict[MetadataMediaType, RomMediaOverride | None] = {}
    for override in rom.media_overrides:
        folder, old_name = posixpath.split(override.file_path)
        new_name = f"{stem}{os.path.splitext(old_name)[1]}"
        if new_name == old_name:
            continue
        try:
            await fs_rom_handler.rename_file(override.file_path, new_name)
        except FileNotFoundError:
            changes[override.media_type] = None
            continue
        except (OSError, ValueError) as exc:
            log.warning(
                f"Couldn't rename the {override.media_type.value} of {hl(rom.fs_name)}: {exc}"
            )
            continue
        new_path = f"{folder}/{new_name}"
        st = fs_rom_handler.validate_path(new_path).stat()
        changes[override.media_type] = replace(
            override,
            file_path=new_path,
            file_size_bytes=st.st_size,
            last_modified=st.st_mtime,
        )
    if changes:
        db_rom_media_override_handler.set_overrides({rom.id: changes})


async def _remove_quietly(path: str) -> None:
    try:
        await fs_rom_handler.remove_file(path)
    except FileNotFoundError:
        pass
