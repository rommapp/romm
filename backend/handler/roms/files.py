from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import inspect as sa_inspect

from adapters.services.sigil import SIGIL_FILE_COLUMNS
from config.config_manager import Config
from config.config_manager import config_manager as cm
from exceptions.fs_exceptions import RomAlreadyExistsException
from handler.database import db_rom_handler
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.filesystem.roms_handler import RomFileKey, rom_file_key
from handler.redis_handler import redis_lock
from handler.scan_handler import persist_soundtrack_cover
from logger.formatter import highlight as hl
from logger.logger import log
from models.rom import Rom, RomFile, RomFileCategory, RomIdentity
from utils.rom_file_categories import effective_category

ROM_LEVEL_HASH_COLUMNS = ("crc_hash", "md5_hash", "sha1_hash", "ra_hash")

# A refresh lists the folder and then deletes every row the listing missed, so
# two of them running for the same rom (parallel uploads into one folder) would
# let the slower listing drop what the faster one just registered. The lock
# lives in Redis because the uploads may land on different gunicorn workers.
REFRESH_LOCK_TIMEOUT_SECONDS = 600


def select_files(
    files: Iterable[RomFile],
    *,
    ids: Collection[int] | None = None,
    include: Collection[RomFileCategory] | None = None,
    exclude: Collection[RomFileCategory] | None = None,
) -> list[RomFile]:
    """The files that match every filter given, sorted by file name.

    Args:
        files: The rom's files.
        ids: The file ids to keep, or None for any.
        include: The categories to keep, or None for any.
        exclude: The categories to leave out, even if they are also in `include`.
    """

    def matches(file: RomFile) -> bool:
        category = effective_category(file.file_name, file.category)
        return (
            (ids is None or file.id in ids)
            and (include is None or category in include)
            and (exclude is None or category not in exclude)
        )

    return sorted(filter(matches, files), key=lambda f: f.file_name)


@dataclass(frozen=True)
class RomFilesRefresh:
    new_files: int
    updated_files: int
    removed_files: int
    identity_changed: bool = False

    @property
    def changed(self) -> bool:
        return bool(
            self.new_files
            or self.updated_files
            or self.removed_files
            or self.identity_changed
        )


def _extracted_state(rom_file: RomFile) -> tuple[Any, ...]:
    """The columns title id extraction and rom-converto write onto a reused row."""
    return (
        rom_file.category,
        rom_file.title_id,
        rom_file.title_version,
        rom_file.converto_read_at,
        *(getattr(rom_file, column) for column in SIGIL_FILE_COLUMNS),
    )


def assert_name_free(rom: Rom, new_name: str) -> None:
    """Refuse a rename to a name another rom, file or folder has.

    Raises:
        RomAlreadyExistsException: The new name is taken, in the database or on disk.
    """
    # Another rom can have this name in the database while its file is missing
    # from disk.
    same_name_roms = db_rom_handler.get_roms_by_fs_name(rom.platform_id, [new_name])
    if f"{rom.fs_path}/{new_name}" in same_name_roms or fs_rom_handler.is_name_taken(
        rom.fs_name, new_name, rom.fs_path
    ):
        raise RomAlreadyExistsException(new_name)


def loaded_rom_files(rom: Rom) -> list[RomFile]:
    """The ROM's file rows, fetched on demand when the relationship is unloaded."""
    if "files" not in sa_inspect(rom).unloaded:
        return list(rom.files)
    return db_rom_handler.rom_files_for_rom_id(rom.id)


async def refresh_rom_files(
    rom: Rom, cnfg: Config | None = None, *, rom_hashes: bool = True
) -> RomFilesRefresh:
    """Reconcile a ROM's file rows with what is on disk, keeping the stored
    hashes of files whose size and mtime are unchanged.

    Args:
        rom: A persisted ROM whose folder or file exists on disk.
        cnfg: The config to read, so a scan can load it once.
        rom_hashes: False keeps a folder ROM's stored ROM-level hashes, for a
            caller that refreshes again once the files settle.
    Returns:
        What changed, so callers can report it.
    """
    async with redis_lock(
        f"rom_files_refresh:{rom.id}", timeout_seconds=REFRESH_LOCK_TIMEOUT_SECONDS
    ):
        return await _refresh(rom, cnfg or cm.get_config(), rom_hashes)


async def _refresh(rom: Rom, cnfg: Config, rom_hashes: bool) -> RomFilesRefresh:
    existing = loaded_rom_files(rom)
    # Extraction can settle a reused row's category, title id and read time in
    # place, so that row is compared against the values it was loaded with.
    reused_state = {id(f): _extracted_state(f) for f in existing}
    calculate_hashes = not cnfg.SKIP_HASH_CALCULATION
    parsed = await fs_rom_handler.get_rom_files(
        rom,
        calculate_hashes=calculate_hashes,
        extract_title_ids=not cnfg.SKIP_TITLE_ID_EXTRACTION,
        existing_files=existing,
        reuse_title_ids=True,
        rom_hashes=rom_hashes,
        cnfg=cnfg,
    )
    if existing and not parsed.rom_files:
        # A mount that dropped out would otherwise read as every file deleted.
        log.warning(
            f"{hl(rom.fs_name)} lists no files on disk, keeping its "
            f"{len(existing)} recorded files"
        )
        return RomFilesRefresh(0, 0, 0)

    existing_keys = {rom_file_key(f) for f in existing}
    new_keys: set[RomFileKey] = set()
    updated_keys: set[RomFileKey] = set()
    for scanned in parsed.rom_files:
        if reused_state.get(id(scanned)) == _extracted_state(scanned):
            continue
        key = rom_file_key(scanned)
        (updated_keys if key in existing_keys else new_keys).add(key)
    removed_keys = existing_keys - {rom_file_key(f) for f in parsed.rom_files}

    if new_keys or updated_keys or removed_keys:
        synced = db_rom_handler.sync_rom_files(rom.id, parsed.rom_files)
        for cover_path in synced.orphaned_cover_paths:
            await fs_resource_handler.remove_soundtrack_cover(cover_path)
        for saved in synced.files:
            if rom_file_key(saved) in new_keys or rom_file_key(saved) in updated_keys:
                await persist_soundtrack_cover(saved, rom)

    rom_updates: dict[str, Any] = {}
    fs_size_bytes = sum(f.file_size_bytes for f in parsed.rom_files)
    if fs_size_bytes != rom.fs_size_bytes:
        rom_updates["fs_size_bytes"] = fs_size_bytes
    # With hashing disabled the listing carries no digests, so the stored
    # hashes outlive it rather than being blanked.
    if parsed.top_level_changed and calculate_hashes:
        for column in ROM_LEVEL_HASH_COLUMNS:
            value = getattr(parsed, column)
            if value != (getattr(rom, column) or ""):
                rom_updates[column] = value
    # Only written when the parse actually read an id, so a refresh that read
    # none (extraction disabled, or no readable file) leaves the stored triple
    # alone rather than blanking it.
    identity_changed = bool(
        parsed.identity.title_id and parsed.identity != RomIdentity.from_rom(rom)
    )
    if identity_changed:
        rom_updates.update(parsed.identity.as_rom_attrs())
    if rom.missing_from_fs:
        rom_updates["missing_from_fs"] = False
    if rom_updates:
        db_rom_handler.update_rom(rom.id, rom_updates)

    return RomFilesRefresh(
        new_files=len(new_keys),
        updated_files=len(updated_keys),
        removed_files=len(removed_keys),
        identity_changed=identity_changed,
    )
