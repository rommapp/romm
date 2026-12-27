"""Finding the known ROMs a quick scan can skip, because their files didn't change."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from itertools import batched
from typing import Final

from handler.database import db_rom_handler
from handler.filesystem import fs_rom_handler
from handler.filesystem.roms_handler import FileReadRules, FSRom, fs_rom_full_path
from models.rom import QuickScanFile

# File rows held at once. A ROM with more files than this is refreshed instead.
MAX_FILES: Final = 5000
# How many ROMs are checked between two reads of the stop flag.
GROUP_ROMS: Final = 20


async def find_unchanged_roms(
    platform_id: int,
    fs_roms: Sequence[FSRom],
    *,
    ignored_rom_ids: set[int],
    rules: FileReadRules,
    slots: asyncio.Semaphore,
    is_stopped: Callable[[], bool],
    on_found: Callable[[int], Awaitable[None]],
) -> set[str]:
    """Find the discovered ROMs that a refresh would leave as they are.

    Args:
        ignored_rom_ids: ROMs to leave out even when their files are unchanged.
        slots: Limits how many groups are read at once.
        on_found: Called with the number of ROMs found in each group.

    Returns:
        The full paths of the ROMs found.
    """
    listed = {fs_rom_full_path(fs_rom) for fs_rom in fs_roms}
    roms = {
        rom.id: rom
        for rom in db_rom_handler.get_quick_scan_roms(
            platform_id, {fs_rom["fs_name"] for fs_rom in fs_roms}
        )
        if rom.full_path in listed and rom.id not in ignored_rom_ids
    }
    validate_path = fs_rom_handler.cached_path_validator()
    unchanged: set[str] = set()

    def check(group: Sequence[tuple[int, list[QuickScanFile]]]) -> list[str]:
        return [
            roms[rom_id].full_path
            for rom_id, files in group
            if fs_rom_handler.is_unchanged(roms[rom_id], files, rules, validate_path)
        ]

    async def check_in_slot(group: Sequence[tuple[int, list[QuickScanFile]]]) -> None:
        async with slots:
            if is_stopped():
                return
            found = await asyncio.to_thread(check, group)
            if found:
                unchanged.update(found)
                await on_found(len(found))

    unread = list(roms)
    while unread:
        files_by_rom, unread = db_rom_handler.get_quick_scan_files(
            unread, max_files=MAX_FILES
        )
        await asyncio.gather(
            *(
                check_in_slot(group)
                for group in batched(files_by_rom.items(), GROUP_ROMS, strict=False)
            )
        )
    return unchanged
