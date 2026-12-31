from unittest.mock import AsyncMock, patch

import pytest
from tests.handler.scan_stubs import add_n64_platform, add_rom, run_scan

from config.config_manager import MetadataMediaType
from handler.metadata.hasheous_handler import HasheousRom
from handler.metadata.igdb_handler import IGDBMetadata
from handler.scan.sources import MetadataSource, ScanType


async def test_hasheous_igdb_metadata_brings_its_own_hero(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "handler.metadata.media.get_preferred_media_types",
        lambda: [MetadataMediaType.HERO],
    )
    platform = add_n64_platform(hasheous_id=4)
    rom = add_rom(platform, "Mario Kart 64.z64", "Mario Kart 64")
    match = HasheousRom(
        hasheous_id=1,
        igdb_id=2,
        tgdb_id=None,
        igdb_metadata=IGDBMetadata(hero_url="https://h/art.jpg"),  # type: ignore[typeddict-item]
    )

    with (
        patch(
            "handler.scan.lookups.meta_hasheous_handler.lookup_rom",
            new=AsyncMock(return_value=(match, True)),
        ),
        patch(
            "handler.scan.lookups.meta_hasheous_handler.get_igdb_game",
            new=AsyncMock(return_value=match),
        ),
    ):
        scanned = await run_scan(
            platform,
            rom,
            scan_type=ScanType.COMPLETE,
            metadata_sources=[MetadataSource.HASHEOUS],
        )

    assert scanned.igdb_metadata is not None
    assert scanned.igdb_metadata["hero_url"] == "https://h/art.jpg"
    assert scanned.igdb_metadata["hero_path"] == (
        f"roms/{platform.id}/{rom.id}/hero/hero.png"
    )
