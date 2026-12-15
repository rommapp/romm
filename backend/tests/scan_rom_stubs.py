"""A `scan_rom` stand-in for the tests that add a physical game."""

from typing import Any

from handler.filesystem.roms_handler import FSRom
from models.platform import Platform
from models.rom import Rom

MOCK_IGDB_ID = 424242


async def fake_scan_rom(
    *, rom: Rom, platform: Platform, fs_rom: FSRom, **kwargs: Any
) -> Rom:
    """A fresh Rom carrying the columns the real scan_rom forwards, plus a match."""
    return Rom(
        id=rom.id,
        platform_id=platform.id,
        fs_name=fs_rom["fs_name"],
        fs_path=rom.fs_path,
        fs_size_bytes=0,
        name=rom.name,
        is_physical=rom.is_physical,
        upc=rom.upc,
        igdb_id=MOCK_IGDB_ID,
        url_cover="",
        url_manual="",
        url_screenshots=[],
    )
