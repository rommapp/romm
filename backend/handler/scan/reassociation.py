"""Matching a discovered file to the missing entry it was moved or renamed from."""

from collections import Counter
from collections.abc import Iterable

from handler.database import db_rom_handler
from handler.filesystem import fs_rom_handler
from handler.filesystem.roms_handler import (
    FSRom,
    ParsedRomFiles,
    fs_rom_full_path,
)
from logger.logger import log
from models.rom import Rom


async def list_new_folder_files(
    platform_id: int, fs_roms: Iterable[FSRom], missing_roms: Iterable[Rom]
) -> list[str]:
    """Name every file directly inside a folder without an entry that shares its name with a missing ROM."""
    missing_names = {rom.fs_name for rom in missing_roms}
    if not missing_names:
        return []

    known_paths = db_rom_handler.get_full_paths(platform_id)
    names: list[str] = []
    for fs_rom in fs_roms:
        path = fs_rom_full_path(fs_rom)
        if fs_rom["flat"] or path in known_paths:
            continue
        try:
            files = await fs_rom_handler.list_files(path)
        except OSError as exc:
            log.warning(f"Skipping unreadable folder {path}: {exc}")
            continue
        names.extend(name for name in files if name in missing_names)
    return names


class MissingRoms:
    """Rules out, without a query, the files no missing entry on a platform can match."""

    def __init__(self, platform_id: int, *, any_missing: bool) -> None:
        self._identities = (
            db_rom_handler.get_missing_rom_identities(platform_id)
            if any_missing
            else None
        )
        if self._identities:
            # A database may compare ids and names ignoring case and trailing spaces.
            self._title_ids = set(map(_loose, self._identities.title_ids))
            self._fs_names = set(map(_loose, self._identities.fs_names))
            self._folder_files = set(map(_loose, self._identities.folder_file_names))

    def may_hold(self, parsed: ParsedRomFiles, fs_name: str) -> bool:
        """Whether `find_missing_rom` could find an entry for these files."""
        if self._identities is None:
            return False
        title_id = parsed.identity.title_id
        name = _loose(fs_name)
        return (
            (parsed.crc_hash, parsed.md5_hash, parsed.sha1_hash)
            in self._identities.hashes
            or bool(title_id and _loose(title_id) in self._title_ids)
            or name in self._fs_names
            or name in self._folder_files
            or any(_loose(f.file_name) in self._fs_names for f in parsed.rom_files)
        )


def _loose(value: str) -> str:
    return value.casefold().rstrip()


def find_shared_fs_names(
    fs_roms: Iterable[FSRom], folder_files: Iterable[str] = ()
) -> frozenset[str]:
    """Return the filenames that more than one discovered file uses.

    Args:
        folder_files: Names of files inside discovered folders, one per file.
    """
    counts = Counter(fs_rom["fs_name"] for fs_rom in fs_roms)
    counts.update(folder_files)
    return frozenset(name for name, count in counts.items() if count > 1)


def find_missing_rom(
    platform_id: int,
    parsed: ParsedRomFiles,
    fs_name: str,
    fs_path: str,
    shared_fs_names: frozenset[str],
) -> Rom | None:
    """Find the missing entry that a discovered file was moved or renamed from.

    Args:
        shared_fs_names: Filenames that several discovered files on the platform use.

    Returns:
        The single matching entry, or None when there is no unambiguous one.
    """
    # A filename that several discovered files use identifies none of them.
    is_shared = fs_name in shared_fs_names
    folder_path = f"{fs_path}/{fs_name}"
    return db_rom_handler.get_matching_missing_rom(
        platform_id=platform_id,
        crc_hash=parsed.crc_hash,
        md5_hash=parsed.md5_hash,
        sha1_hash=parsed.sha1_hash,
        title_id=parsed.identity.title_id,
        fs_name=None if is_shared else fs_name,
        folder_files=[
            f
            for f in parsed.rom_files
            if f.file_path == folder_path and f.file_name not in shared_fs_names
        ],
        flat_file=next(
            (
                f
                for f in parsed.rom_files
                if not is_shared and (f.file_path, f.file_name) == (fs_path, fs_name)
            ),
            None,
        ),
    )


def matched_identity(match: Rom, parsed: ParsedRomFiles) -> str:
    """Name the identity `get_matching_missing_rom` matched, checked in its order."""
    hashes = (parsed.crc_hash, parsed.md5_hash, parsed.sha1_hash)
    if all(hashes) and (match.crc_hash, match.md5_hash, match.sha1_hash) == hashes:
        return "file hash"
    title_id = parsed.identity.title_id
    if title_id and match.title_id == title_id:
        return "title id"
    return "filename"
