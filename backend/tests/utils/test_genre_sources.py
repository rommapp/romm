from typing import Any

import pytest
from tests.factories import make_rom
from tests.handler.scan_stubs import add_n64_platform, add_rom, run_scan

from config.config_manager import config_manager as cm
from handler.database import db_rom_handler
from handler.database.base_handler import sync_session
from handler.scan.sources import MetadataSource, ScanType
from models.platform import Platform
from models.rom import Rom, RomFacets
from utils.genre_sources import GENRE_SOURCE_COLUMNS, compute_genre_source
from utils.roms_columns import GENRES_COLUMN, generated_columns

IGDB: dict[str, Any] = {"genres": ["Shooter", "Arcade"]}
SS: dict[str, Any] = {"genres": ["Shoot'em Up"]}


@pytest.fixture
def prioritize(monkeypatch: pytest.MonkeyPatch):
    """Set `scan.priority.metadata` for the rest of the test."""

    def _prioritize(*sources: str) -> None:
        config = cm.get_config()
        config.SCAN_METADATA_PRIORITY = list(sources)
        monkeypatch.setattr(cm, "get_config", lambda: config)

    return _prioritize


def _shown_genres(rom_id: int) -> list[str] | None:
    """The ROM's genres, after checking that the filter mirror agrees."""
    rom = db_rom_handler.get_rom(rom_id)
    assert rom is not None
    with sync_session.begin() as session:
        facets = session.get_one(RomFacets, rom_id)
        assert facets.genres == rom.metadatum.genres
    return rom.metadatum.genres


@pytest.mark.parametrize(
    "priority, metadata, expected",
    [
        (["ss", "igdb"], {"igdb_metadata": IGDB, "ss_metadata": SS}, "ss_metadata"),
        (["igdb", "ss"], {"igdb_metadata": IGDB, "ss_metadata": SS}, "igdb_metadata"),
        # The top provider has no genres for this game.
        (
            ["moby", "ss", "igdb"],
            {"moby_metadata": {"genres": []}, "igdb_metadata": IGDB, "ss_metadata": SS},
            "ss_metadata",
        ),
        # Unlisted providers rank last, in the column's own order.
        (["hltb"], {"ss_metadata": SS, "igdb_metadata": IGDB}, "igdb_metadata"),
        (["igdb"], {"ss_metadata": SS, "igdb_metadata": None}, "ss_metadata"),
        (["igdb"], {}, None),
        # Hasheous fills IGDB's column, so its rank counts once it matched.
        (
            ["hasheous", "ss", "igdb"],
            {
                "hasheous_metadata": {"nointro_match": True},
                "igdb_metadata": IGDB,
                "ss_metadata": SS,
            },
            "igdb_metadata",
        ),
        (
            ["hasheous", "ss", "igdb"],
            {"hasheous_metadata": {}, "igdb_metadata": IGDB, "ss_metadata": SS},
            "ss_metadata",
        ),
    ],
)
def test_the_best_ranked_provider_with_genres_wins(
    prioritize, priority: list[str], metadata: dict[str, Any], expected: str | None
):
    prioritize(*priority)
    assert compute_genre_source(metadata) == expected


@pytest.mark.parametrize("pg", [True, False])
def test_the_ranked_columns_are_the_ones_the_genre_column_reads(pg: bool):
    [genres] = [c for c in generated_columns(pg) if c.name == GENRES_COLUMN]
    positions = [genres.expression.rindex(c) for c in GENRE_SOURCE_COLUMNS]

    assert positions == sorted(positions)
    assert genres.expression.count("genre_source = ") == len(GENRE_SOURCE_COLUMNS)


def test_writes_follow_the_metadata_priority(prioritize, platform: Platform):
    prioritize("ss", "igdb")
    rom = make_rom(platform, "1943", igdb_metadata=IGDB, ss_metadata=SS)
    assert _shown_genres(rom.id) == ["Shoot'em Up"]

    # Unmatching the preferred provider falls through to the next.
    db_rom_handler.update_rom(rom.id, {"ss_metadata": {}})
    assert _shown_genres(rom.id) == IGDB["genres"]

    with sync_session.begin() as session:
        session.get_one(Rom, rom.id).ss_metadata = SS
    assert _shown_genres(rom.id) == ["Shoot'em Up"]

    db_rom_handler.update_rom(rom.id, {"manual_metadata": {"genres": ["Mine"]}})
    assert _shown_genres(rom.id) == ["Mine"]


async def test_a_scan_applies_a_new_priority_to_unchanged_metadata(prioritize):
    prioritize("igdb", "ss")
    platform = add_n64_platform()
    rom = add_rom(
        platform,
        "1943.z64",
        "1943",
        igdb_id=1,
        igdb_metadata=IGDB,
        ss_id=2,
        ss_metadata=SS,
    )
    assert _shown_genres(rom.id) == IGDB["genres"]

    prioritize("ss", "igdb")
    scanned = await run_scan(
        platform,
        rom,
        scan_type=ScanType.UPDATE,
        metadata_sources=[MetadataSource.LIBRETRO],
    )
    db_rom_handler.add_rom(scanned)  # noqa: TID251

    assert _shown_genres(rom.id) == ["Shoot'em Up"]


async def test_a_complete_rescan_ranks_the_metadata_of_a_source_it_could_not_ask(
    prioritize,
):
    prioritize("ss", "igdb")
    # The platform has no provider ids, so both selected sources keep their match.
    platform = add_n64_platform()
    rom = add_rom(
        platform,
        "1943.z64",
        "1943",
        igdb_id=1,
        igdb_metadata=IGDB,
        ss_id=2,
        ss_metadata=SS,
    )

    scanned = await run_scan(
        platform,
        rom,
        scan_type=ScanType.COMPLETE,
        metadata_sources=[MetadataSource.IGDB, MetadataSource.SS],
    )
    db_rom_handler.add_rom(scanned)  # noqa: TID251

    assert _shown_genres(rom.id) == SS["genres"]
