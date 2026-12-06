"""How a scan picks a ROM's GOG match."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from handler.metadata.gog_handler import GogRom
from handler.scan.lookups import resolve_gog_rom
from handler.scan.sources import ScanType
from models.rom import RomFile

MATCH = GogRom(gog_id=1207658934, name="Dungeon Keeper 2")
NO_MATCH = GogRom(gog_id=None)
FILES = [
    RomFile(
        file_name="setup_dungeon_keeper_2_1.7_(77775).exe",
        file_path="roms/win/Dungeon Keeper 2 (1999)",
    )
]


def _rom(gog_id: int | None = None, gog_metadata: dict[str, Any] | None = None):
    return SimpleNamespace(gog_id=gog_id, gog_metadata=gog_metadata or {})


@pytest.fixture
def lookups():
    """Patch both GOG lookups, defaulting each to a miss."""
    with (
        patch(
            "handler.scan.lookups.meta_gog_handler.get_rom_by_id",
            new=AsyncMock(return_value=NO_MATCH),
        ) as by_id,
        patch(
            "handler.scan.lookups.meta_gog_handler.get_rom",
            new=AsyncMock(return_value=NO_MATCH),
        ) as by_files,
    ):
        yield SimpleNamespace(by_id=by_id, by_files=by_files)


async def test_rom_with_no_id_is_matched_from_its_files(lookups):
    lookups.by_files.return_value = MATCH
    rom = _rom()

    result = await resolve_gog_rom(
        rom=rom,
        fs_name="Dungeon Keeper 2 (1999)",
        files=FILES,
        scan_type=ScanType.COMPLETE,
    )

    lookups.by_id.assert_not_awaited()
    lookups.by_files.assert_awaited_once_with(rom, "Dungeon Keeper 2 (1999)", FILES)
    assert result["gog_id"] == 1207658934


async def test_update_scan_refetches_the_stored_id(lookups):
    lookups.by_id.return_value = MATCH
    rom = _rom(gog_id=1207658934, gog_metadata={"genres": ["Strategy"]})

    result = await resolve_gog_rom(
        rom=rom,
        fs_name="Dungeon Keeper 2 (1999)",
        files=FILES,
        scan_type=ScanType.UPDATE,
    )

    lookups.by_id.assert_awaited_once_with(rom, 1207658934)
    lookups.by_files.assert_not_awaited()
    assert result["gog_id"] == 1207658934


async def test_stored_id_is_not_replaced_by_an_installer_guess(lookups):
    """A product ID GOG can't resolve stays put rather than being re-guessed."""
    result = await resolve_gog_rom(
        rom=_rom(gog_id=999),
        fs_name="Dungeon Keeper 2 (1999)",
        files=FILES,
        scan_type=ScanType.UPDATE,
    )

    lookups.by_files.assert_not_awaited()
    assert result["gog_id"] is None
