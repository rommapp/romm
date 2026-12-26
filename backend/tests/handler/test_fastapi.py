import logging
import re
from contextlib import contextmanager
from typing import Any
from unittest.mock import ANY, AsyncMock, patch

import pytest
from fastapi import HTTPException, status
from tests.factories import make_platform, make_rom
from tests.handler.scan_stubs import add_n64_platform, add_rom

from adapters.services.screenscraper import ScreenScraperRateLimitError
from config.config_manager import Config, config_manager
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database import db_rom_handler
from handler.filesystem.roms_handler import FSRom
from handler.metadata import (
    meta_demozoo_handler,
    meta_hasheous_handler,
    meta_igdb_handler,
    meta_libretro_handler,
    meta_moby_handler,
    meta_playmatch_handler,
    meta_ra_handler,
    meta_sgdb_handler,
    meta_ss_handler,
)
from handler.metadata.demozoo_handler import DemozooRom
from handler.metadata.hasheous_handler import HasheousMetadata, HasheousRom
from handler.metadata.igdb_handler import IGDBRom
from handler.metadata.libretro_handler import LibretroRom
from handler.metadata.ra_handler import RAGameRom
from handler.metadata.ss_handler import (
    ScreenScraperExhaustedError,
    SSRom,
    _scan_state,
    get_exhausted_rom_paths,
    get_rate_limited_rom_names,
    reset_rate_limited_roms,
)
from handler.scan.audience import ScanAudience
from handler.scan.sources import MetadataSource, ScanType
from handler.scan_handler import (
    build_hashless_fs_rom,
    download_rom_resources,
    scan_platform,
    scan_rom,
)
from handler.socket_handler import user_room
from logger.formatter import strip_ansi
from models.platform import Platform
from models.rom import Rom, RomFile, RomIdentity, SaveTargetLayout
from utils.context import initialize_context


@pytest.mark.vcr
async def test_scan_platform():
    with patch.object(
        meta_igdb_handler,
        "get_platform_discovery",
        new_callable=AsyncMock,
        return_value={"first_release_year": 1996},
    ):
        async with initialize_context():
            platform = await scan_platform("n64", ["n64"])

    assert type(platform) is Platform
    assert platform.fs_slug == "n64"
    assert platform.slug == "n64"
    assert platform.name == "Nintendo 64"
    assert platform.igdb_id == 4
    assert platform.first_release_year == 1996
    assert platform.hasheous_id == 64
    # Hasheous returns tgdb_id=None and Moby has no tgdb_id for n64, so
    # this value must come from the TGDB handler fallback.
    assert platform.tgdb_id == 3

    async with initialize_context():
        platform = await scan_platform("", [])

    assert platform.fs_slug == ""
    assert platform.slug == ""
    assert platform.name == ""
    assert platform.igdb_id is None
    assert platform.hasheous_id is None
    assert platform.tgdb_id is None


@pytest.mark.parametrize(
    ("slug", "fs_platforms", "expected_fs_slug"),
    [
        ("gbc", [], "gbc"),
        # A sibling folder holds other games, so it never takes the platform over.
        ("gbc", ["gbc2players"], "gbc"),
        ("lynx", ["atarilynx"], "atarilynx"),
    ],
)
async def test_scan_platform_keeps_missing_folder_unless_alias_exists(
    slug: str, fs_platforms: list[str], expected_fs_slug: str
):
    make_platform(slug)
    with patch.object(
        meta_igdb_handler,
        "get_platform_discovery",
        new_callable=AsyncMock,
        return_value={},
    ):
        async with initialize_context():
            platform = await scan_platform(slug, fs_platforms)

    assert platform.fs_slug == expected_fs_slug


async def test_scan_platform_warns_about_a_binding_to_an_unknown_name(caplog):
    config = Config(PLATFORMS_BINDING={"snes-test": "snse"}, PLATFORMS_VERSIONS={})
    with (
        patch.object(config_manager, "get_config", return_value=config),
        patch.object(
            meta_igdb_handler,
            "get_platform_discovery",
            new_callable=AsyncMock,
            return_value={},
        ),
        _capture_romm_logs(caplog),
    ):
        async with initialize_context():
            platform = await scan_platform("snes-test", ["snes-test"])

    assert platform.slug == "snse"
    assert "system.platforms.snes-test is snse" in strip_ansi(caplog.text)


@pytest.mark.vcr
async def test_scan_rom():
    platform = make_platform("n64", id=1, name="Nintendo 64", igdb_id=4, hasheous_id=64)

    rom = Rom(
        platform_id=platform.id,
        fs_name="Paper Mario (USA).z64",
        fs_name_no_tags="Paper Mario",
        fs_name_no_ext="Paper Mario",
        fs_extension="z64",
        fs_path="n64/Paper Mario (USA)",
        name="Paper Mario",
        igdb_id=3340,
        hasheous_id=4872,
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        rom = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom={
                "fs_name": "Paper Mario (USA).z64",
                "fs_path": "n64/Paper Mario (USA)",
                "flat": True,
                "files": [
                    RomFile(
                        rom=rom,
                        file_name="Paper Mario (USA).z64",
                        file_path="n64/Paper Mario (USA)",
                        file_size_bytes=23175094,
                        last_modified=1620000000,
                        crc_hash="d56d1c89",
                        md5_hash="7de64234ee20788b9d74d2fdb3462aed",
                        sha1_hash="77693a00418a9d8971b7a005f2001d997e359bff",
                    )
                ],
                "crc_hash": "d56d1c89",
                "md5_hash": "7de64234ee20788b9d74d2fdb3462aed",
                "sha1_hash": "77693a00418a9d8971b7a005f2001d997e359bff",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.HASHEOUS],
            newly_added=True,
        )

    assert type(rom) is Rom
    assert rom.fs_name == "Paper Mario (USA).z64"
    assert rom.fs_path == "n64/Paper Mario (USA)"
    # Disabled until we can fix the tests
    # assert rom.name == "Paper Mario"
    # assert rom.igdb_id == 3340
    # assert rom.hasheous_id == 4872
    # assert rom.fs_size_bytes == 23175094
    # assert rom.tags == []


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_complete_clears_unselected_metadata(
    mock_lookup, mock_get_igdb, mock_playmatch_enabled
):
    """COMPLETE rescan with newly_added=False must clear id and *_metadata
    fields for sources that are no longer in metadata_sources."""
    hasheous_result = HasheousRom(
        hasheous_id=999,
        igdb_id=None,
        tgdb_id=None,
        name="Mock Hasheous Game",
    )
    mock_lookup.return_value = (hasheous_result, True)
    mock_get_igdb.return_value = hasheous_result

    platform = make_platform(
        "n64", id=1, name="Nintendo 64", igdb_id=4, ra_id=2, hasheous_id=64
    )

    rom = make_rom(
        platform,
        "Paper Mario",
        fs_extension="z64",
        fs_name="Paper Mario (USA).z64",
        fs_path="n64/Paper Mario (USA)",
        igdb_id=3340,
        igdb_metadata={"summary": "stale IGDB metadata"},
        ra_id=1234,
        ra_metadata={"name": "stale RA metadata"},
        hasheous_id=4872,
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.COMPLETE,
            rom=rom,
            fs_rom={
                "fs_name": "Paper Mario (USA).z64",
                "fs_path": "n64/Paper Mario (USA)",
                "flat": True,
                "files": [],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.HASHEOUS],
            newly_added=False,
        )

    # IGDB and RA were unselected; their id and metadata must be cleared.
    assert result.igdb_id is None
    assert result.igdb_metadata == {}
    assert result.ra_id is None
    assert result.ra_metadata == {}
    # Hasheous is still selected and should remain populated.
    assert result.hasheous_id == 999


@pytest.mark.parametrize(
    ("stored_title_id", "extracted_title_id"),
    [
        # A first extraction lands on a rom that has no identity yet.
        (None, "0100ABCD12340000"),
        # A hash-only or extraction-disabled rescan must not wipe what is there.
        ("0100ABCD12340000", None),
    ],
)
@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
async def test_scan_rom_folds_extracted_title_id_values(
    mock_playmatch_enabled,
    stored_title_id: str | None,
    extracted_title_id: str | None,
):
    platform = make_platform("switch", id=1, name="Nintendo Switch")

    rom = make_rom(
        platform,
        "Game",
        fs_extension="nsp",
        fs_path="switch/roms",
        fs_size_bytes=1024,
        tags=[],
        title_id=stored_title_id,
        save_target=stored_title_id,
        save_target_layout=(SaveTargetLayout.FOLDER_EXACT if stored_title_id else None),
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom={
                "fs_name": "Game.nsp",
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [
                    RomFile(
                        rom=rom,
                        file_name="Game.nsp",
                        file_path="switch/roms",
                        file_size_bytes=1024,
                        last_modified=1620000000,
                    )
                ],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
                "identity": RomIdentity(
                    title_id=extracted_title_id,
                    save_target=extracted_title_id,
                    save_target_layout=(
                        SaveTargetLayout.FOLDER_EXACT if extracted_title_id else None
                    ),
                ),
            },
            metadata_sources=[],
            newly_added=False,
        )

    assert result.title_id == "0100ABCD12340000"
    assert result.save_target == "0100ABCD12340000"
    assert result.save_target_layout == SaveTargetLayout.FOLDER_EXACT


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ra_handler, "get_rom_by_id", new_callable=AsyncMock)
@patch.object(meta_ra_handler, "get_rom", new_callable=AsyncMock)
async def test_scan_rom_unmatched_fetches_ra_when_id_set_but_no_metadata(
    mock_get_rom, mock_get_rom_by_id, mock_playmatch_enabled
):
    """UNMATCHED scan must fetch RA metadata when ra_id is set manually but
    ra_metadata is empty (the user manually set the ID)."""
    ra_result = RAGameRom(
        ra_id=2774,
        name="Jak and Daxter: The Precursor's Legacy",
        url_cover="https://media.retroachievements.org/Images/jpg",
    )
    mock_get_rom_by_id.return_value = ra_result
    mock_get_rom.return_value = RAGameRom(ra_id=None)

    platform = make_platform("ps2", id=1, name="PlayStation 2", igdb_id=8, ra_id=21)

    # ROM has ra_id set manually but no ra_metadata (never fetched before)
    rom = make_rom(
        platform,
        "Jak and Daxter",
        fs_extension="chd",
        fs_path="ps2",
        ra_id=2774,
        ra_metadata={},  # empty - never fetched
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.UNMATCHED,
            rom=rom,
            fs_rom={
                "fs_name": "Jak and Daxter.chd",
                "fs_path": "ps2",
                "flat": True,
                "files": [],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.RA],
            newly_added=False,
        )

    # ra_id was set manually - get_rom_by_id should be called, not get_rom
    mock_get_rom_by_id.assert_called_once()
    mock_get_rom.assert_not_called()
    assert result.ra_id == 2774


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ra_handler, "get_rom_by_id", new_callable=AsyncMock)
@patch.object(meta_ra_handler, "get_rom", new_callable=AsyncMock)
async def test_scan_rom_unmatched_skips_ra_when_id_and_metadata_exist(
    mock_get_rom, mock_get_rom_by_id, mock_playmatch_enabled
):
    """UNMATCHED scan must NOT re-fetch RA metadata when both ra_id and
    ra_metadata are already populated."""
    mock_get_rom_by_id.return_value = RAGameRom(ra_id=None)
    mock_get_rom.return_value = RAGameRom(ra_id=None)

    platform = make_platform("ps2", id=1, name="PlayStation 2", igdb_id=8, ra_id=21)

    # ROM has both ra_id and ra_metadata populated
    rom = make_rom(
        platform,
        "Jak and Daxter",
        fs_extension="chd",
        fs_path="ps2",
        ra_id=2774,
        ra_metadata={"achievements_count": 60},  # already populated
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.UNMATCHED,
            rom=rom,
            fs_rom={
                "fs_name": "Jak and Daxter.chd",
                "fs_path": "ps2",
                "flat": True,
                "files": [],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.RA],
            newly_added=False,
        )

    # Both ID and metadata exist - should not re-fetch
    mock_get_rom_by_id.assert_not_called()
    mock_get_rom.assert_not_called()
    # Existing ra_id should be preserved
    assert result.ra_id == 2774


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_unmatched_replaces_placeholder_name(
    mock_lookup, mock_get_igdb, mock_playmatch_enabled
):
    """UNMATCHED scan must replace the placeholder name (the raw filename set
    when the ROM is first created) with a freshly matched provider name,
    instead of keeping the filename (extension included) as the title."""
    hasheous_result = HasheousRom(
        hasheous_id=999,
        igdb_id=None,
        tgdb_id=None,
        name="Snow Bros.",
    )
    mock_lookup.return_value = (hasheous_result, True)
    mock_get_igdb.return_value = hasheous_result

    platform = make_platform("n64", id=1, name="Nintendo 64", igdb_id=4, hasheous_id=64)

    # Never-matched ROM: name defaults to the raw filename and no provider ids set.
    rom = make_rom(
        platform,
        "Snow Brothers (USA).zip",
        fs_stem="Snow Brothers (USA)",
        fs_name_no_tags="Snow Brothers",
        fs_path="n64/Snow Brothers (USA)",
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.UNMATCHED,
            rom=rom,
            fs_rom={
                "fs_name": "Snow Brothers (USA).zip",
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.HASHEOUS],
            newly_added=False,
        )

    assert result.hasheous_id == 999
    # The placeholder filename must be replaced by the provider name.
    assert result.name == "Snow Bros."


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_unmatched_preserves_custom_name(
    mock_lookup, mock_get_igdb, mock_playmatch_enabled
):
    """UNMATCHED scan must keep a user-set name (one that differs from the raw
    filename) rather than overwriting it with a provider name."""
    hasheous_result = HasheousRom(
        hasheous_id=999,
        igdb_id=None,
        tgdb_id=None,
        name="Snow Bros.",
    )
    mock_lookup.return_value = (hasheous_result, True)
    mock_get_igdb.return_value = hasheous_result

    platform = make_platform("n64", id=1, name="Nintendo 64", igdb_id=4, hasheous_id=64)

    # ROM with a custom name that differs from its filename.
    rom = make_rom(
        platform,
        "My Custom Title",
        fs_stem="Snow Brothers (USA)",
        fs_name_no_tags="Snow Brothers",
        fs_path="n64/Snow Brothers (USA)",
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.UNMATCHED,
            rom=rom,
            fs_rom={
                "fs_name": "Snow Brothers (USA).zip",
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.HASHEOUS],
            newly_added=False,
        )

    assert result.hasheous_id == 999
    # The custom name must be preserved.
    assert result.name == "My Custom Title"


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_unmatched_no_match_uses_parsed_name(
    mock_lookup, mock_get_igdb, mock_playmatch_enabled
):
    """UNMATCHED scan that still finds no provider match must heal a raw-filename
    placeholder into the parsed name (tags and extension stripped), so the title
    is clean and a follow-up search uses the parsed name."""
    no_match = HasheousRom(hasheous_id=None, igdb_id=None, tgdb_id=None)
    mock_lookup.return_value = (no_match, True)
    mock_get_igdb.return_value = no_match

    platform = make_platform("n64", id=1, name="Nintendo 64", igdb_id=4, hasheous_id=64)

    # Legacy ROM created before the fix: name holds the raw filename.
    rom = make_rom(
        platform,
        "Snow Brothers (USA).zip",
        fs_stem="Snow Brothers (USA)",
        fs_name_no_tags="Snow Brothers",
        fs_path="n64/Snow Brothers (USA)",
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.UNMATCHED,
            rom=rom,
            fs_rom={
                "fs_name": "Snow Brothers (USA).zip",
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.HASHEOUS],
            newly_added=False,
        )

    assert result.hasheous_id is None
    # The raw filename placeholder must be replaced by the parsed name.
    assert result.name == "Snow Brothers"


def _scraped_cover_rom(platform: Platform, **overrides) -> Rom:
    attrs: dict[str, Any] = {
        "fs_path": "snes",
        "tags": [],
        "ss_id": 321,
        "url_cover": "https://www.screenscraper.fr/media?media=box-2D&id=old",
        "path_cover_s": "roms/1/1/cover/small.png",
        "path_cover_l": "roms/1/1/cover/big.png",
    }
    return make_rom(
        platform, "Game", fs_stem="game", fs_extension="sfc", **(attrs | overrides)
    )


NEW_COVER_URL = "https://www.screenscraper.fr/media?media=box-2D&id=new"


def _ss_returns_new_cover(mock_ss_get_by_id: AsyncMock) -> None:
    mock_ss_get_by_id.return_value = SSRom(
        ss_id=321, name="Game", url_cover=NEW_COVER_URL
    )


async def _update_scan(platform: Platform, rom: Rom) -> Rom:
    async with initialize_context():
        return await scan_rom(
            platform=platform,
            scan_type=ScanType.UPDATE,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("game.sfc"),
            metadata_sources=[MetadataSource.SS],
            newly_added=False,
        )


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_update_scan_replaces_scraped_cover_url(
    mock_ss_get_by_id, mock_playmatch_enabled
):
    """A cover that carries a source url came from a provider, so an UPDATE scan
    hands the freshly resolved url downstream. Pinning it to the stored value is
    what kept a changed source priority from ever reaching the download step."""
    _ss_returns_new_cover(mock_ss_get_by_id)

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(platform)

    result = await _update_scan(platform, rom)

    assert result.url_cover == NEW_COVER_URL


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_update_scan_keeps_uploaded_cover(
    mock_ss_get_by_id, mock_playmatch_enabled
):
    """Uploading artwork locks the cover, so the provider url must not be adopted
    over it."""
    _ss_returns_new_cover(mock_ss_get_by_id)

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(platform, url_cover="", locked_fields=["url_cover"])

    result = await _update_scan(platform, rom)

    assert result.url_cover == ""
    assert result.locked_fields == ["url_cover"]


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_update_scan_keeps_locked_cover_with_no_stored_path(
    mock_ss_get_by_id, mock_playmatch_enabled
):
    """The lock has to outlive path_cover_s. That column tracks the filesystem and
    a scan clears it whenever the file is unreadable, so inferring the lock from it
    meant one scan against unavailable storage handed the cover to the provider."""
    _ss_returns_new_cover(mock_ss_get_by_id)

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(
        platform,
        url_cover="",
        path_cover_s="",
        path_cover_l="",
        locked_fields=["url_cover"],
    )

    result = await _update_scan(platform, rom)

    assert result.url_cover == ""


PROVIDER_ANSWER = SSRom(
    ss_id=321,
    name="Provider Name",
    summary="Provider summary",
    url_cover=NEW_COVER_URL,
    url_screenshots=["https://www.screenscraper.fr/ss?id=new"],
    url_manual="https://www.screenscraper.fr/manual?id=new",
)
OWN_VALUES: dict[str, Any] = {
    "name": "My Title",
    "summary": "My summary",
    "url_cover": "https://example.com/my-cover.png",
    "url_screenshots": ["https://example.com/my-shot.png"],
    "url_manual": "https://example.com/my-manual.pdf",
}


async def _rescan(platform: Platform, rom: Rom, scan_type: ScanType) -> Rom:
    async with initialize_context():
        return await scan_rom(
            platform=platform,
            scan_type=scan_type,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("game.sfc"),
            metadata_sources=[MetadataSource.SS],
            newly_added=False,
        )


@pytest.mark.parametrize("scan_type", [ScanType.UPDATE, ScanType.COMPLETE])
@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_rescan_keeps_every_locked_field(
    mock_ss_get_by_id, mock_ss_lookup, mock_playmatch_enabled, scan_type
):
    mock_ss_get_by_id.return_value = PROVIDER_ANSWER
    mock_ss_lookup.return_value = (PROVIDER_ANSWER, False)

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(platform, **OWN_VALUES, locked_fields=list(OWN_VALUES))

    result = await _rescan(platform, rom, scan_type)

    assert result.ss_id == 321
    for field, value in OWN_VALUES.items():
        assert getattr(result, field) == value, field
    assert result.locked_fields == list(OWN_VALUES)


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_complete_rescan_replaces_unlocked_fields(
    mock_ss_get_by_id, mock_ss_lookup, mock_playmatch_enabled
):
    mock_ss_get_by_id.return_value = PROVIDER_ANSWER
    mock_ss_lookup.return_value = (PROVIDER_ANSWER, False)

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(platform, **OWN_VALUES, locked_fields=["summary"])

    result = await _rescan(platform, rom, ScanType.COMPLETE)

    assert result.name == "Provider Name"
    assert result.summary == "My summary"
    assert result.url_cover == NEW_COVER_URL
    assert result.url_screenshots == PROVIDER_ANSWER["url_screenshots"]
    assert result.locked_fields == ["summary"]


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_complete_rescan_keeps_a_locked_names_custom_sort_key(
    mock_ss_get_by_id, mock_ss_lookup, mock_playmatch_enabled
):
    mock_ss_get_by_id.return_value = PROVIDER_ANSWER
    mock_ss_lookup.return_value = (PROVIDER_ANSWER, False)

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(
        platform,
        name="My Title",
        name_sort_key="title, my",
        name_sort_key_custom=True,
        locked_fields=["name"],
    )

    result = await _rescan(platform, rom, ScanType.COMPLETE)

    assert result.name == "My Title"
    assert result.name_sort_key == "title, my"
    assert result.name_sort_key_custom is True


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
async def test_complete_rescan_keeps_locks_on_an_unidentified_rom(
    mock_ss_lookup, mock_playmatch_enabled
):
    mock_ss_lookup.return_value = (SSRom(ss_id=None), False)

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(
        platform, ss_id=None, name="My Title", locked_fields=["name", "url_cover"]
    )

    result = await _rescan(platform, rom, ScanType.COMPLETE)

    assert result.name == "My Title"
    assert result.url_cover == rom.url_cover
    assert result.locked_fields == ["name", "url_cover"]


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_update_scan_replaces_screenshot_urls(
    mock_ss_get_by_id, mock_playmatch_enabled
):
    """Screenshots have no upload path, so a stored set is always provider-written
    and the fresh set wins."""
    mock_ss_get_by_id.return_value = SSRom(
        ss_id=321,
        name="Game",
        url_screenshots=["https://www.screenscraper.fr/ss?id=new"],
    )

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(
        platform,
        url_screenshots=["https://www.screenscraper.fr/ss?id=old"],
        path_screenshots=["roms/1/1/screenshots/0.png"],
    )

    result = await _update_scan(platform, rom)

    assert result.url_screenshots == ["https://www.screenscraper.fr/ss?id=new"]


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_update_scan_keeps_name_summary_and_manual(
    mock_ss_get_by_id, mock_playmatch_enabled
):
    """Text fields and manuals stay pinned. Neither can yet tell a hand-edited
    value from a provider-written one, so freeing the artwork urls must not free
    these too."""
    mock_ss_get_by_id.return_value = SSRom(
        ss_id=321,
        name="Provider Name",
        summary="Provider summary",
        url_manual="https://www.screenscraper.fr/manual?id=new",
    )

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(
        platform,
        name="My Title",
        summary="My summary",
        url_manual="https://www.screenscraper.fr/manual?id=old",
        path_manual="roms/1/1/manual/1.pdf",
    )

    result = await _update_scan(platform, rom)

    assert result.name == "My Title"
    assert result.summary == "My summary"
    assert result.url_manual == "https://www.screenscraper.fr/manual?id=old"


@pytest.mark.parametrize(
    "overrides",
    [
        {"path_manual": "roms/1/1/manual/1.pdf", "locked_fields": ["url_manual"]},
        {"path_manual": "roms/1/1/manual/1.pdf"},
        {"path_manual": "", "locked_fields": ["url_manual"]},
    ],
    ids=["locked", "upload-predating-lock", "locked-file-unreadable"],
)
@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_update_scan_keeps_uploaded_manual_with_no_source_url(
    mock_ss_get_by_id, mock_playmatch_enabled, overrides
):
    """A manual uploaded to a rom with no scraped one has no url to pin, so the
    provider's url would otherwise win and its download overwrite the upload."""
    mock_ss_get_by_id.return_value = SSRom(
        ss_id=321, name="Game", url_manual="https://www.screenscraper.fr/manual?id=1"
    )

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(platform, url_manual="", **overrides)

    result = await _update_scan(platform, rom)

    assert not result.url_manual

    store_manual = AsyncMock()
    with (
        patch("handler.scan_handler.db_rom_handler.update_rom"),
        patch.multiple(
            "handler.scan_handler.fs_resource_handler",
            get_cover=AsyncMock(return_value=(None, None)),
            get_rom_screenshots=AsyncMock(return_value=[]),
            store_metadata_media=AsyncMock(return_value=False),
            _store_manual=store_manual,
        ),
    ):
        await download_rom_resources(
            added_rom=result,
            previous_url_cover=rom.url_cover,
            previous_url_manual=rom.url_manual,
            previous_url_screenshots=rom.url_screenshots,
            metadata_sources=[MetadataSource.SS],
        )

    store_manual.assert_not_awaited()
    assert result.path_manual == (rom.path_manual or None)


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom_by_id", new_callable=AsyncMock)
async def test_update_scan_adopts_manual_url_when_rom_has_no_manual(
    mock_ss_get_by_id, mock_playmatch_enabled
):
    mock_ss_get_by_id.return_value = SSRom(
        ss_id=321, name="Game", url_manual="https://www.screenscraper.fr/manual?id=1"
    )

    platform = _ss_quota_platform()
    rom = _scraped_cover_rom(platform, url_manual="", path_manual="")

    result = await _update_scan(platform, rom)

    assert result.url_manual == "https://www.screenscraper.fr/manual?id=1"


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_hashes_rematches_hasheous(
    mock_lookup, mock_get_igdb, mock_playmatch_enabled
):
    """A HASHES rescan must re-run the Hasheous hash lookup, so a ROM whose
    hashes were wrong picks up its signature matches (the verified flags)
    without needing a complete rescan."""
    hasheous_result = HasheousRom(
        hasheous_id=999,
        igdb_id=None,
        tgdb_id=None,
        name="Snow Bros.",
        hasheous_metadata=HasheousMetadata(
            tosec_match=False,
            mame_arcade_match=False,
            mame_mess_match=False,
            nointro_match=True,
            redump_match=False,
            mame_redump_match=False,
            whdload_match=False,
            ra_match=True,
            fbneo_match=False,
            puredos_match=False,
        ),
    )
    mock_lookup.return_value = (hasheous_result, True)
    mock_get_igdb.return_value = hasheous_result

    platform = make_platform("n64", id=1, name="Nintendo 64", igdb_id=4, hasheous_id=64)

    # ROM that never matched Hasheous because its hashes were wrong.
    rom = make_rom(
        platform,
        "My Custom Title",
        fs_stem="Snow Brothers (USA)",
        fs_extension="7z",
        fs_name_no_tags="Snow Brothers",
        fs_path="n64/Snow Brothers (USA)",
        hasheous_id=None,
        hasheous_metadata={},
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.HASHES,
            rom=rom,
            fs_rom={
                "fs_name": "Snow Brothers (USA).7z",
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [],
                "crc_hash": "newcrc",
                "md5_hash": "newmd5",
                "sha1_hash": "newsha1",
                "ra_hash": "newrahash",
            },
            metadata_sources=[MetadataSource.HASHEOUS],
            newly_added=False,
        )

    mock_lookup.assert_called_once()
    assert result.hasheous_id == 999
    assert result.hasheous_metadata is not None
    assert result.hasheous_metadata["nointro_match"] is True
    assert result.hasheous_metadata["ra_match"] is True
    # A rehash must not rewrite user-visible fields.
    assert result.name == "My Custom Title"


def _stale_hasheous_rom(platform: Platform) -> Rom:
    """A ROM carrying a Hasheous match (and its verification flags) earned by
    hashes it is about to lose."""
    return make_rom(
        platform,
        "Snow Bros.",
        fs_stem="Snow Brothers (USA)",
        fs_extension="7z",
        fs_name_no_tags="Snow Brothers",
        fs_path="n64/Snow Brothers (USA)",
        hasheous_id=999,
        hasheous_metadata={"nointro_match": True, "ra_match": True},
        fs_size_bytes=1024,
        tags=[],
    )


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_hashes_clears_stale_hasheous_match(
    mock_lookup, mock_get_igdb, mock_playmatch_enabled
):
    """A HASHES rescan whose new hashes no longer match must drop the previous
    Hasheous match, so the ROM stops reporting verification flags it earned with
    hashes it no longer has."""
    no_match = HasheousRom(hasheous_id=None, igdb_id=None, tgdb_id=None)
    # Hasheous answered and knows nothing about the new hashes.
    mock_lookup.return_value = (no_match, True)
    mock_get_igdb.return_value = no_match

    platform = make_platform("n64", id=1, name="Nintendo 64", igdb_id=4, hasheous_id=64)
    rom = _stale_hasheous_rom(platform)

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.HASHES,
            rom=rom,
            fs_rom={
                "fs_name": "Snow Brothers (USA).7z",
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [],
                "crc_hash": "changedcrc",
                "md5_hash": "changedmd5",
                "sha1_hash": "changedsha1",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.HASHEOUS],
            newly_added=False,
        )

    assert result.hasheous_id is None
    assert result.hasheous_metadata == {}


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_hashes_keeps_match_when_hasheous_unreachable(
    mock_lookup, mock_get_igdb, mock_playmatch_enabled
):
    """An inconclusive lookup (Hasheous down, no hashes to send) must leave the
    existing match alone, so an outage can't silently de-verify a library."""
    no_match = HasheousRom(hasheous_id=None, igdb_id=None, tgdb_id=None)
    # Same empty match, but we never got an answer.
    mock_lookup.return_value = (no_match, False)
    mock_get_igdb.return_value = no_match

    platform = make_platform("n64", id=1, name="Nintendo 64", igdb_id=4, hasheous_id=64)
    rom = _stale_hasheous_rom(platform)

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.HASHES,
            rom=rom,
            fs_rom={
                "fs_name": "Snow Brothers (USA).7z",
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [],
                "crc_hash": "changedcrc",
                "md5_hash": "changedmd5",
                "sha1_hash": "changedsha1",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.HASHEOUS],
            newly_added=False,
        )

    assert result.hasheous_id == 999
    assert result.hasheous_metadata == {"nointro_match": True, "ra_match": True}


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ra_handler, "_search_rom", new_callable=AsyncMock)
@patch.object(
    meta_ra_handler.ra_service, "get_game_extended_details", new_callable=AsyncMock
)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_marks_an_ra_hash_match_hasheous_cannot_see(
    mock_lookup,
    mock_get_igdb,
    mock_ra_details,
    mock_ra_search,
    mock_playmatch_enabled,
):
    """RA hashes only part of an NDS ROM, so Hasheous never flags `ra_match` for
    its file hashes; the scan-time RA hash lookup has to count instead."""
    hasheous_match = HasheousRom(
        hasheous_id=123,
        igdb_id=None,
        tgdb_id=None,
        hasheous_metadata=HasheousMetadata(nointro_match=True, ra_match=False),  # type: ignore[typeddict-item]
    )
    mock_lookup.return_value = (hasheous_match, True)
    mock_get_igdb.return_value = hasheous_match
    mock_ra_details.return_value = {"ID": 17353, "Title": "Game", "Achievements": {}}
    mock_ra_search.return_value = 17353

    platform = make_platform("nds", id=1, name="Nintendo DS", ra_id=18, hasheous_id=20)
    rom = make_rom(
        platform,
        "Game",
        fs_stem="Game (USA)",
        fs_extension="7z",
        fs_name_no_tags="Game",
        fs_path="nds",
        ra_hash="fedcba9876543210fedcba9876543210",
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.HASHES,
            rom=rom,
            fs_rom={
                "fs_name": rom.fs_name,
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.HASHEOUS, MetadataSource.RA],
            newly_added=False,
        )

    mock_ra_search.assert_awaited_once_with(ANY, "fedcba9876543210fedcba9876543210")
    assert result.ra_id == 17353
    assert (result.hasheous_metadata or {}).get("ra_match") is False
    assert (result.ra_metadata or {}).get("hash_match") is True


# Trimmed from Hasheous' answer for "Banjo-Kazooie (USA) (Rev 1).z64", a dump RA
# does not list as compatible with the game Hasheous maps it to.
BANJO_REV1_MATCH = {
    "id": 119,
    "name": "Banjo-Kazooie",
    "metadata": [{"source": "RetroAchievements", "immutableId": "10210"}],
    "signatures": {"NoIntros": [{"rom": {"country": {"US": "United States"}}}]},
}


@pytest.mark.parametrize(
    ("metadata_sources", "ra_searched"),
    [
        ([MetadataSource.HASHEOUS, MetadataSource.RA], True),
        ([MetadataSource.HASHEOUS], False),
    ],
)
@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ra_handler, "_search_rom", new_callable=AsyncMock)
@patch.object(
    meta_ra_handler.ra_service, "get_game_extended_details", new_callable=AsyncMock
)
@patch.object(meta_hasheous_handler, "_request", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=True)
async def test_scan_rom_ignores_the_ra_id_hasheous_maps_the_game_to(
    mock_hasheous_enabled,
    mock_hasheous_request,
    mock_ra_details,
    mock_ra_search,
    mock_playmatch_enabled,
    metadata_sources,
    ra_searched,
):
    """Hasheous maps an RA game to every dump of a title, so a dump whose hash RA
    doesn't list must lose the RA match Hasheous names, RA selected or not."""
    mock_hasheous_request.return_value = BANJO_REV1_MATCH
    mock_ra_search.return_value = None
    ra_hash = "b11f476d4bc8e039355241e871dc08cf"

    platform = add_n64_platform(ra_id=2, hasheous_id=64)
    rom = add_rom(
        platform,
        "Banjo-Kazooie (USA) (Rev 1).z64",
        "Banjo-Kazooie",
        ra_hash=ra_hash,
        # The match an earlier scan took from Hasheous.
        ra_id=10210,
        ra_metadata={"achievements": [], "hash_match": False},
    )
    rom_file = _top_level_rom_file(
        file_name=rom.fs_name, file_size_bytes=1024, md5_hash=ra_hash
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.COMPLETE,
            rom=rom,
            fs_rom={
                "fs_name": rom.fs_name,
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [rom_file],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": ra_hash,
            },
            metadata_sources=metadata_sources,
            newly_added=False,
        )

    assert mock_ra_search.await_count == int(ra_searched)
    mock_ra_details.assert_not_awaited()
    assert result.hasheous_id == 119
    assert result.ra_id is None
    assert not result.ra_metadata


@pytest.mark.parametrize(
    ("ra_result", "expected"),
    [(RAGameRom(ra_id=None), False), (RuntimeError("RA down"), True)],
)
@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ra_handler, "get_rom", new_callable=AsyncMock)
async def test_scan_rom_hashes_drops_an_ra_hash_match_the_new_hash_lost(
    mock_get_rom, mock_playmatch_enabled, ra_result, expected
):
    """Only an RA lookup that answered clears the flag; a failed one keeps it."""
    mock_get_rom.side_effect = [ra_result]

    platform = make_platform("nds", id=1, name="Nintendo DS", ra_id=18)
    rom = make_rom(
        platform,
        "Game",
        fs_stem="Game (USA)",
        fs_extension="nds",
        fs_name_no_tags="Game",
        fs_path="nds",
        ra_id=17353,
        ra_hash="fedcba9876543210fedcba9876543210",
        ra_metadata={"achievements": [], "hash_match": True},
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.HASHES,
            rom=rom,
            fs_rom={
                "fs_name": rom.fs_name,
                "fs_path": rom.fs_path,
                "flat": True,
                "files": [],
                "crc_hash": "",
                "md5_hash": "",
                "sha1_hash": "",
                "ra_hash": "",
            },
            metadata_sources=[MetadataSource.RA],
            newly_added=False,
        )

    assert result.ra_id == 17353
    assert (result.ra_metadata or {}).get("hash_match") is expected


@contextmanager
def _capture_romm_logs(caplog):
    """The "romm" logger has propagate=False, so caplog's handler has to be
    attached to it directly rather than to the root."""
    romm_logger = logging.getLogger("romm")
    romm_logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING, logger="romm"):
            yield
    finally:
        romm_logger.removeHandler(caplog.handler)


def _silent_sources(log_text: str) -> list[str]:
    """The sources the miss outcome named as unanswered, stripped of color codes."""
    match = re.search(r"not identified, but (.+?) gave no answer", strip_ansi(log_text))
    return match.group(1).split(", ") if match else []


async def _scan_unmatched_rom(platform: Platform, metadata_sources: list[str]) -> Rom:
    """Scan a rom nothing identifies, so the outcome is the miss branch."""
    rom = make_rom(
        platform,
        "Nothing Knows This",
        fs_stem="Nothing Knows This (USA)",
        fs_extension="7z",
        fs_name_no_tags="Nothing Knows This",
        fs_path="n64/Nothing Knows This (USA)",
        fs_size_bytes=1024,
        tags=[],
    )
    return await scan_rom(
        platform=platform,
        scan_type=ScanType.UNMATCHED,
        rom=rom,
        fs_rom={
            "fs_name": rom.fs_name,
            "fs_path": rom.fs_path,
            "flat": True,
            "files": [],
            "crc_hash": "crc",
            "md5_hash": "md5",
            "sha1_hash": "sha1",
            "ra_hash": "",
        },
        metadata_sources=metadata_sources,
        newly_added=False,
    )


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=True)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_says_an_unanswered_miss_is_not_confirmed(
    mock_lookup,
    mock_get_igdb,
    mock_hasheous_enabled,
    mock_playmatch_enabled,
    caplog,
):
    """A provider that never answered has ruled nothing out, so the outcome
    must not read as a coverage gap the provider confirmed."""
    no_match = HasheousRom(hasheous_id=None, igdb_id=None, tgdb_id=None)
    mock_lookup.return_value = (no_match, False)
    mock_get_igdb.return_value = no_match

    platform = make_platform("n64", id=1, name="Nintendo 64", hasheous_id=64)

    async with initialize_context():
        with _capture_romm_logs(caplog):
            result = await _scan_unmatched_rom(platform, [MetadataSource.HASHEOUS])

    assert result.hasheous_id is None
    assert "not a confirmed miss" in caplog.text
    assert "hasheous" in _silent_sources(caplog.text)


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_still_reports_a_confirmed_miss_plainly(
    mock_lookup, mock_get_igdb, mock_playmatch_enabled, caplog
):
    """Hasheous answering "I don't know these hashes" is a real coverage gap."""
    no_match = HasheousRom(hasheous_id=None, igdb_id=None, tgdb_id=None)
    mock_lookup.return_value = (no_match, True)
    mock_get_igdb.return_value = no_match

    platform = make_platform("n64", id=1, name="Nintendo 64", hasheous_id=64)

    async with initialize_context():
        with _capture_romm_logs(caplog):
            await _scan_unmatched_rom(platform, [MetadataSource.HASHEOUS])

    assert "not identified" in caplog.text
    assert "gave no answer" not in caplog.text


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "get_igdb_game", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_does_not_blame_a_disabled_hasheous(
    mock_lookup,
    mock_get_igdb,
    mock_hasheous_enabled,
    mock_playmatch_enabled,
    caplog,
):
    """A disabled Hasheous reports the same flag as an outage, but it was never
    consulted, so the miss is not waiting on it."""
    no_match = HasheousRom(hasheous_id=None, igdb_id=None, tgdb_id=None)
    mock_lookup.return_value = (no_match, False)
    mock_get_igdb.return_value = no_match

    platform = make_platform("n64", id=1, name="Nintendo 64", hasheous_id=64)

    async with initialize_context():
        with _capture_romm_logs(caplog):
            await _scan_unmatched_rom(platform, [MetadataSource.HASHEOUS])

    assert "not a confirmed miss" not in caplog.text
    assert "not identified" in caplog.text


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_says_a_screenscraper_outage_is_not_confirmed(
    mock_ss_lookup, mock_ss_get_rom, mock_playmatch_enabled, caplog
):
    """ScreenScraper catches its own rate limit and breaker, so the outcome sees
    an empty match rather than the exception the generic path reports."""
    reset_rate_limited_roms()
    mock_ss_lookup.side_effect = ScreenScraperRateLimitError()

    platform = make_platform("n64", id=1, name="Nintendo 64", ss_id=4)

    async with initialize_context():
        with _capture_romm_logs(caplog):
            await _scan_unmatched_rom(platform, [MetadataSource.SS])

    mock_ss_get_rom.assert_not_awaited()
    assert "not a confirmed miss" in caplog.text
    assert "ss" in _silent_sources(caplog.text)

    reset_rate_limited_roms()


def _top_level_rom_file(**kwargs) -> RomFile:
    """Build a RomFile whose `is_top_level` cached_property is pre-seeded to
    True, so it passes lookup_rom's filtering without a persisted rom."""
    file = RomFile(file_path="n64/Game", **kwargs)
    file.__dict__["is_top_level"] = True
    return file


@patch.object(meta_hasheous_handler, "_request", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=True)
async def test_lookup_rom_sends_all_top_level_file_hashes(
    mock_is_enabled, mock_request
):
    """lookup_rom must send the hashes of every top-level file as a list,
    using chd_sha1_hash (and only it) for files that have one, and skipping
    files with no hashes or zero size."""
    mock_request.return_value = {}

    files = [
        _top_level_rom_file(
            file_name="disc1.bin",
            file_size_bytes=100,
            md5_hash="md5one",
            sha1_hash="sha1one",
            crc_hash="crcone",
        ),
        # CHD file: only chd_sha1_hash should be sent, raw md5/crc ignored.
        _top_level_rom_file(
            file_name="disc2.chd",
            file_size_bytes=200,
            md5_hash="ignoredmd5",
            crc_hash="ignoredcrc",
            chd_sha1_hash="chdsha1",
        ),
        # Zero-size file: must be filtered out entirely.
        _top_level_rom_file(
            file_name="empty.bin",
            file_size_bytes=0,
            md5_hash="zeromd5",
        ),
        # No hashes at all: must be skipped.
        _top_level_rom_file(file_name="nohash.bin", file_size_bytes=50),
    ]

    result, conclusive = await meta_hasheous_handler.lookup_rom("n64", files)

    assert result["hasheous_id"] is None
    # Hasheous answered, it just knows nothing about these hashes.
    assert conclusive is True
    disc1 = {"mD5": "md5one", "shA1": "sha1one", "crc": "crcone"}
    disc2 = {"shA1": "chdsha1"}
    # The missed batch is retried one file at a time.
    assert [call.kwargs["data"] for call in mock_request.call_args_list] == [
        [disc1, disc2],
        [disc1],
        [disc2],
    ]


@patch.object(meta_hasheous_handler, "_request", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=True)
async def test_lookup_rom_sends_the_largest_archive_member_hashes(
    mock_is_enabled, mock_request
):
    """Hasheous indexes a multi-file archive by the ROM inside it, so the
    archive's composite hash must not be what we ask about."""
    mock_request.return_value = {}

    files = [
        _top_level_rom_file(
            file_name="set.zip",
            file_size_bytes=300,
            crc_hash="compositecrc",
            md5_hash="compositemd5",
            sha1_hash="compositesha1",
            archive_members=[
                {
                    "name": "readme.txt",
                    "size": 10,
                    "crc_hash": "readmecrc",
                    "md5_hash": "readmemd5",
                    "sha1_hash": "readmesha1",
                },
                {
                    "name": "game.n64",
                    "size": 2048,
                    "crc_hash": "gamecrc",
                    "md5_hash": "gamemd5",
                    "sha1_hash": "gamesha1",
                },
            ],
        ),
    ]

    await meta_hasheous_handler.lookup_rom("n64", files)

    sent_data = mock_request.call_args.kwargs["data"]
    assert sent_data == [{"mD5": "gamemd5", "shA1": "gamesha1", "crc": "gamecrc"}]


@patch.object(meta_hasheous_handler, "_request", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=True)
async def test_lookup_rom_maps_every_hasheous_signature_source(
    mock_is_enabled, mock_request
):
    """Each match flag reads a Hasheous SignatureSourceType name verbatim, so a
    typo silently pins that flag to False."""
    mock_request.return_value = {
        "id": 1,
        "signatures": {
            "TOSEC": {},
            "MAMEArcade": {},
            "MAMEMess": {},
            "NoIntros": {},
            "Redump": {},
            "MAMERedump": {},
            "WHDLoad": {},
            "RetroAchievements": {},
            "FBNeo": {},
            "PureDOSDAT": {},
        },
    }

    files = [
        _top_level_rom_file(file_name="game.n64", file_size_bytes=100, md5_hash="md5")
    ]

    result, _ = await meta_hasheous_handler.lookup_rom("n64", files)

    assert all(result["hasheous_metadata"].values())


@patch.object(meta_hasheous_handler, "_request", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=True)
async def test_lookup_rom_marks_a_chd_matched_by_mameredump_as_verified(
    mock_is_enabled, mock_request
):
    """Hasheous indexes CHD conversions under MAMERedump, not Redump, so a CHD
    match sets no other flag and the ROM would otherwise never read as
    verified."""
    mock_request.return_value = {"id": 1, "signatures": {"MAMERedump": {}}}

    files = [
        _top_level_rom_file(
            file_name="game.chd", file_size_bytes=100, chd_sha1_hash="discsha1"
        )
    ]

    result, _ = await meta_hasheous_handler.lookup_rom("dc", files)

    assert result["hasheous_metadata"]["mame_redump_match"] is True


@patch.object(meta_hasheous_handler, "_request", new_callable=AsyncMock)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=True)
async def test_lookup_rom_skips_request_when_no_hashes(mock_is_enabled, mock_request):
    """lookup_rom must not hit the API when no file has any usable hash."""
    files = [_top_level_rom_file(file_name="nohash.bin", file_size_bytes=50)]

    result, conclusive = await meta_hasheous_handler.lookup_rom("n64", files)

    assert result["hasheous_id"] is None
    # Nothing was asked, so the empty match says nothing about the ROM.
    assert conclusive is False
    mock_request.assert_not_called()


def _ss_quota_platform() -> Platform:
    return make_platform("snes", id=1, name="Super Nintendo", ss_id=4, moby_id=15)


def _ss_quota_fs_rom(fs_name: str, fs_path: str = "n64/roms") -> FSRom:
    return {
        "fs_name": fs_name,
        "fs_path": fs_path,
        "flat": True,
        "files": [],
        "crc_hash": "",
        "md5_hash": "",
        "sha1_hash": "",
        "ra_hash": "",
    }


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_moby_handler, "get_rom", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_provider_error_does_not_discard_others(
    mock_ss_lookup, mock_moby_get_rom, mock_playmatch_enabled
):
    """An unexpected error from one provider must not wipe the others' results."""
    mock_moby_get_rom.side_effect = ValueError("boom")
    mock_ss_lookup.return_value = (SSRom(ss_id=321, name="Match"), False)

    platform = _ss_quota_platform()
    rom = make_rom(platform, "game", fs_extension="sfc", fs_path="snes", tags=[])

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("game.sfc"),
            metadata_sources=[MetadataSource.SS, MetadataSource.MOBY],
            newly_added=True,
        )

    # MobyGames blew up, but ScreenScraper's match survived.
    assert result.ss_id == 321
    assert result.moby_id is None


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_sgdb_handler, "is_enabled", return_value=True)
@patch.object(meta_sgdb_handler.sgdb_service, "search_games", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_sgdb_error_does_not_abort_scan(
    mock_ss_lookup, mock_sgdb_search, mock_sgdb_enabled, mock_playmatch_enabled
):
    """SteamGridDB runs after the other providers; a failure there (issue #2236)
    must resolve to an empty match in the handler instead of aborting the scan
    or discarding the metadata already gathered."""
    mock_ss_lookup.return_value = (SSRom(ss_id=321, name="Match"), False)
    mock_sgdb_search.side_effect = ValueError("boom")

    platform = _ss_quota_platform()
    rom = make_rom(platform, "game", fs_extension="sfc", fs_path="snes", tags=[])

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("game.sfc"),
            metadata_sources=[MetadataSource.SS, MetadataSource.SGDB],
            newly_added=True,
        )

    # SteamGridDB was attempted and blew up, but the ROM kept ScreenScraper's match.
    mock_sgdb_search.assert_awaited_once()
    assert type(result) is Rom
    assert result.ss_id == 321
    assert result.sgdb_id is None


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_hasheous_handler, "is_enabled", return_value=True)
@patch.object(meta_hasheous_handler, "_request", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_hash_match_error_does_not_abort_scan(
    mock_ss_lookup,
    mock_hasheous_request,
    mock_hasheous_enabled,
    mock_playmatch_enabled,
):
    """A failure in the concurrent hash-match step (e.g. Hasheous unreachable,
    issue #2236) must resolve to an empty match in the handler instead of
    aborting the scan for the ROM."""
    mock_hasheous_request.side_effect = HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Can't connect to Hasheous, check your internet connection",
    )
    mock_ss_lookup.return_value = (SSRom(ss_id=321, name="Match"), False)

    platform = make_platform(
        "snes", id=1, name="Super Nintendo", ss_id=4, hasheous_id=7
    )
    rom = make_rom(platform, "game", fs_extension="sfc", fs_path="snes", tags=[])
    fs_rom = _ss_quota_fs_rom("game.sfc")
    fs_rom["files"] = [
        _top_level_rom_file(
            file_name="game.sfc",
            file_size_bytes=1024,
            md5_hash="somemd5hash",
        )
    ]

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=fs_rom,
            metadata_sources=[MetadataSource.HASHEOUS, MetadataSource.SS],
            newly_added=True,
        )

    # The Hasheous hash lookup raised, but ScreenScraper still identified the ROM.
    mock_hasheous_request.assert_awaited_once()
    assert type(result) is Rom
    assert result.ss_id == 321
    assert result.hasheous_id is None


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_ss_rate_limit_skips_the_rom_without_further_lookups(
    mock_ss_lookup, mock_ss_get_rom, mock_playmatch_enabled
):
    """The per-minute budget is already spent, so the name-search fallback would
    only burn another retried request. Record the ROM and move on."""
    reset_rate_limited_roms()
    mock_ss_lookup.side_effect = ScreenScraperRateLimitError()

    platform = make_platform("snes", id=1, name="SNES", ss_id=4)
    rom = make_rom(platform, "game", fs_extension="sfc", fs_path="snes", tags=[])

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("game.sfc"),
            metadata_sources=[MetadataSource.SS],
            newly_added=True,
        )

    mock_ss_lookup.assert_awaited_once()
    mock_ss_get_rom.assert_not_awaited()
    assert result.ss_id is None
    assert get_rate_limited_rom_names() == ["game.sfc"]

    reset_rate_limited_roms()


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_records_a_rom_the_ss_breaker_answered_for(
    mock_ss_lookup, mock_ss_get_rom, mock_playmatch_enabled
):
    _scan_state.reset()
    mock_ss_lookup.side_effect = ScreenScraperExhaustedError(SSRom(ss_id=None))
    mock_ss_get_rom.side_effect = ScreenScraperExhaustedError(SSRom(ss_id=None))

    platform = make_platform("snes", id=1, name="SNES", ss_id=4)
    rom = make_rom(platform, "game", fs_extension="sfc", fs_path="snes", tags=[])

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("game.sfc"),
            metadata_sources=[MetadataSource.SS],
            newly_added=True,
        )

    assert result.ss_id is None
    assert get_exhausted_rom_paths() == ["snes/game.sfc"]

    _scan_state.reset()


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_ss_handler, "get_rom", new_callable=AsyncMock)
@patch.object(meta_ss_handler, "lookup_rom", new_callable=AsyncMock)
async def test_scan_rom_does_not_record_a_rom_ss_answered_by_name(
    mock_ss_lookup, mock_ss_get_rom, mock_playmatch_enabled
):
    """The breaker can clear between the hash and name lookups, and a ROM
    ScreenScraper did answer for must not be listed as skipped."""
    _scan_state.reset()
    mock_ss_lookup.side_effect = ScreenScraperExhaustedError(SSRom(ss_id=None))
    mock_ss_get_rom.return_value = SSRom(ss_id=321, name="Game")

    platform = make_platform("snes", id=1, name="SNES", ss_id=4)
    rom = make_rom(platform, "game", fs_extension="sfc", fs_path="snes", tags=[])

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("game.sfc"),
            metadata_sources=[MetadataSource.SS],
            newly_added=True,
        )

    assert result.ss_id == 321
    assert get_exhausted_rom_paths() == []

    _scan_state.reset()


def _amiga_platform() -> Platform:
    return make_platform("amiga", id=1, name="Commodore Amiga", igdb_id=16)


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_sgdb_handler, "get_details_by_names", new_callable=AsyncMock)
@patch.object(meta_igdb_handler, "get_rom", new_callable=AsyncMock)
@patch.object(meta_demozoo_handler, "get_rom", new_callable=AsyncMock)
async def test_scan_rom_scene_match_ignores_similar_game_cover(
    mock_demozoo_get_rom, mock_igdb_get_rom, mock_sgdb_names, mock_playmatch_enabled
):
    """A Demozoo hit must not pick up IGDB/SGDB art for a similarly named game."""
    mock_demozoo_get_rom.return_value = DemozooRom(
        demozoo_id=2,
        name="State of the Art",
        summary="Demo by Spaceballs (1992)",
        url_cover="https://demozoo.org/media/sota.png",
        url_screenshots=["https://demozoo.org/media/sota.png"],
    )
    mock_igdb_get_rom.return_value = IGDBRom(
        igdb_id=99901,
        name="State of the Art",
        summary="A skateboarding game",
        url_cover="https://images.igdb.com/skate.jpg",
    )
    mock_sgdb_names.return_value = {
        "sgdb_id": 42,
        "url_cover": "https://cdn.steamgriddb.com/skate.png",
    }

    platform = _amiga_platform()
    rom = make_rom(
        platform,
        "State of the Art",
        fs_stem="State of the Art (demozoo-2)",
        fs_extension="adf",
        fs_name_no_tags="State of the Art",
        fs_path="amiga",
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("State of the Art (demozoo-2).adf"),
            metadata_sources=[
                MetadataSource.DEMOZOO,
                MetadataSource.IGDB,
                MetadataSource.SGDB,
            ],
            newly_added=True,
        )

    assert result.demozoo_id == 2
    assert result.name == "State of the Art"
    assert result.summary == "Demo by Spaceballs (1992)"
    assert result.url_cover == "https://demozoo.org/media/sota.png"
    assert result.igdb_id is None
    assert result.sgdb_id is None
    mock_sgdb_names.assert_not_awaited()


@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_igdb_handler, "get_rom", new_callable=AsyncMock)
@patch.object(meta_demozoo_handler, "get_rom", new_callable=AsyncMock)
async def test_scan_rom_games_still_use_fuzzy_catalog_covers(
    mock_demozoo_get_rom, mock_igdb_get_rom, mock_playmatch_enabled
):
    """Retail games with no scene id keep IGDB-style similar-title covers."""
    mock_demozoo_get_rom.return_value = DemozooRom(demozoo_id=None)
    mock_igdb_get_rom.return_value = IGDBRom(
        igdb_id=3340,
        name="Paper Mario",
        url_cover="https://images.igdb.com/paper-mario.jpg",
    )

    platform = _amiga_platform()
    rom = make_rom(
        platform,
        "Paper Mario",
        fs_stem="Paper Mario (USA)",
        fs_extension="z64",
        fs_name_no_tags="Paper Mario",
        fs_path="amiga",
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=_ss_quota_fs_rom("Paper Mario (USA).z64"),
            metadata_sources=[MetadataSource.DEMOZOO, MetadataSource.IGDB],
            newly_added=True,
        )

    assert result.demozoo_id is None
    assert result.igdb_id == 3340
    assert result.name == "Paper Mario"
    assert result.url_cover == "https://images.igdb.com/paper-mario.jpg"


@pytest.mark.parametrize("newly_added", [True, False])
async def test_scan_rom_flags_new_roms_and_writes_existing_ones(
    newly_added: bool, mocker
):
    """Clients count a ROM off `is_new`, and only an existing one is written first."""
    platform = make_platform("n64", id=1, name="Nintendo 64")
    rom = make_rom(platform, "Game", fs_extension="z64", fs_path="n64", tags=[])
    socket_manager = AsyncMock()

    add_rom_spy = mocker.spy(db_rom_handler, "add_rom")
    async with initialize_context():
        await scan_rom(
            platform=platform,
            scan_type=ScanType.QUICK,
            rom=rom,
            fs_rom=build_hashless_fs_rom(rom.fs_name, rom.fs_path, flat=True),
            # Selected, but the platform has no IGDB id to look up.
            metadata_sources=[MetadataSource.IGDB],
            newly_added=newly_added,
            # User 2 has an age rule, so the unrated rom is held from them.
            audience=ScanAudience(
                socket_manager, {1: UNRESTRICTED, 2: RomVisibilityFilter(age_limit=13)}
            ),
        )

    assert add_rom_spy.call_count == (0 if newly_added else 1)
    emits = [
        (call.args[1], call.kwargs["to"])
        for call in socket_manager.emit.await_args_list
        if call.args[0] == "scan:scanning_rom"
    ]
    assert [(p["is_new"], p["is_identifying"], p["id"], to) for p, to in emits] == [
        (newly_added, True, rom.id, [user_room(1)])
    ]


@pytest.mark.parametrize(
    ("scan_type", "reported"), [(ScanType.QUICK, 0), (ScanType.HASHES, 1)]
)
async def test_a_new_rom_without_a_lookup_is_only_reported_once(
    scan_type: ScanType, reported: int
):
    """A hashes scan ends here, so its event can't come from the caller."""
    platform = make_platform("n64", id=1, name="Nintendo 64")
    rom = make_rom(platform, "Game", fs_extension="z64", fs_path="n64", tags=[])
    socket_manager = AsyncMock()

    async with initialize_context():
        await scan_rom(
            platform=platform,
            scan_type=scan_type,
            rom=rom,
            fs_rom=build_hashless_fs_rom(rom.fs_name, rom.fs_path, flat=True),
            metadata_sources=[],
            newly_added=True,
            audience=ScanAudience(socket_manager, {1: UNRESTRICTED}),
        )

    assert socket_manager.emit.await_count == reported


@pytest.mark.parametrize(
    ("scan_type", "newly_added", "expected_name"),
    [
        # A complete rescan derives the name from the tag-stripped filename.
        (ScanType.COMPLETE, False, "Mario Kart Wii"),
        # A new rom keeps the name its caller created it with.
        (ScanType.QUICK, True, "Mario Kart Wii (USA)"),
    ],
)
@patch.object(meta_playmatch_handler, "is_enabled", return_value=False)
@patch.object(meta_libretro_handler, "get_rom", new_callable=AsyncMock)
async def test_scan_rom_libretro_only_match_still_names_the_rom(
    mock_get_rom,
    mock_playmatch_enabled,
    scan_type: ScanType,
    newly_added: bool,
    expected_name: str,
):
    """Libretro matches by filename and supplies no name, so a ROM it alone
    identifies takes its name from the row or the filename."""
    mock_get_rom.return_value = LibretroRom(
        libretro_id="Mario Kart Wii (USA).wbfs",
        url_cover="https://thumbnails.libretro.com/mario-kart-wii.png",
    )

    platform = make_platform("wii", id=1, name="Wii")
    # The row's name keeps the tags, so it can't pass for the filename fallback.
    rom = make_rom(
        platform,
        "Mario Kart Wii (USA)",
        fs_extension="wbfs",
        fs_path="wii",
        fs_size_bytes=1024,
        tags=[],
    )

    async with initialize_context():
        result = await scan_rom(
            platform=platform,
            scan_type=scan_type,
            rom=rom,
            fs_rom=build_hashless_fs_rom(rom.fs_name, rom.fs_path, flat=True),
            metadata_sources=[MetadataSource.LIBRETRO],
            newly_added=newly_added,
        )

    mock_get_rom.assert_awaited_once()
    assert result.libretro_id == "Mario Kart Wii (USA).wbfs"
    assert result.name == expected_name
