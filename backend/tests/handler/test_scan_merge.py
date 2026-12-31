import pytest
from tests.factories import make_rom

from handler.metadata.sgdb_handler import SGDBMetadata, SGDBRom
from handler.scan.merge import (
    apply_metadata_priority,
    apply_sgdb_match,
    build_metadata_handlers,
    keep_base_fields,
    reset_rematched_sources,
    settle_claims,
)
from handler.scan.sources import MetadataSource
from models.platform import Platform
from models.rom import Rom


def test_the_stored_placeholder_name_is_replaced(platform: Platform):
    # The stored placeholder differs from the title derived from the filename.
    rom = make_rom(
        platform,
        "celeste.p8",
        fs_stem="celeste.p8",
        fs_extension="png",
    )
    rom_attrs = {"fs_name": rom.fs_name, "name": "Celeste"}

    keep_base_fields(rom_attrs, rom)

    assert rom_attrs["name"] == "Celeste"


def test_a_name_the_user_set_is_kept(platform: Platform):
    rom = make_rom(platform, "My Celeste", fs_stem="celeste.p8", fs_extension="png")
    rom_attrs = {"fs_name": rom.fs_name, "name": "Celeste"}

    keep_base_fields(rom_attrs, rom)

    assert rom_attrs["name"] == "My Celeste"


@pytest.mark.parametrize(
    ("sgdb_rom", "expected"),
    [
        (
            SGDBRom(sgdb_id=7, sgdb_metadata=SGDBMetadata(hero_url="new")),
            {"hero_url": "new"},
        ),
        (SGDBRom(sgdb_id=7, sgdb_metadata=SGDBMetadata()), {}),
        (SGDBRom(sgdb_id=7), {"hero_url": "old"}),
        (SGDBRom(sgdb_id=8), {}),
    ],
    ids=["new_hero", "no_hero", "request_failed", "request_failed_for_a_new_game"],
)
def test_only_a_failed_hero_request_keeps_the_same_games_metadata(
    sgdb_rom: SGDBRom, expected: dict[str, str]
):
    rom = Rom(locked_fields=[], sgdb_id=7, sgdb_metadata={"hero_url": "old"})
    rom_attrs: dict[str, object] = {}

    apply_sgdb_match(rom_attrs, rom, sgdb_rom, {})

    assert rom_attrs["sgdb_metadata"] == expected


def test_a_stored_steamgriddb_match_never_claims_the_name():
    rom = Rom(name="Old name", sgdb_id=7, sgdb_metadata={"hero_url": "old"})
    rom_attrs = {"name": "New name", "sgdb_id": 7, "sgdb_metadata": rom.sgdb_metadata}
    handlers = build_metadata_handlers(
        {MetadataSource.IGDB: {"igdb_id": 1, "name": "New name"}}
    )
    order = [MetadataSource.SGDB, MetadataSource.IGDB]

    settle_claims(
        rom_attrs,
        rom,
        handlers,
        {"metadata": order, "url_cover": order, "url_screenshots": order},
        scene_locked=False,
    )

    assert rom_attrs["name"] == "New name"


def test_a_complete_rescan_clears_attempted_and_deselected_sources():
    stored = {
        "igdb_id": 1,
        "igdb_metadata": {"total_rating": "9"},
        "moby_id": 2,
        "moby_metadata": {"moby_score": "8"},
        "sgdb_id": 7,
        "sgdb_metadata": {"hero_url": "old"},
        "tgdb_id": 3,
    }
    rom_attrs: dict[str, object] = dict(stored)

    # MobyGames is selected but wasn't asked, so its match stays.
    reset_rematched_sources(
        rom_attrs,
        {MetadataSource.IGDB},
        [MetadataSource.IGDB, MetadataSource.MOBY],
    )

    assert {key: rom_attrs[key] for key in stored} == {
        "igdb_id": None,
        "igdb_metadata": {},
        "moby_id": 2,
        "moby_metadata": {"moby_score": "8"},
        "sgdb_id": None,
        "sgdb_metadata": {},
        "tgdb_id": None,
    }


HERO = {"hero_url": "https://h/igdb.png", "hero_path": "roms/1/1/hero/hero.png"}


@pytest.mark.parametrize(
    ("stored_id", "igdb_answer", "expected"),
    [
        (1, {}, {"total_rating": "9", **HERO}),
        (2, {}, {"total_rating": "9"}),
        (2, {"igdb_id": 1, "igdb_metadata": HERO}, {"total_rating": "9", **HERO}),
    ],
    ids=["stored_hero", "stored_hero_of_another_game", "outranked_igdb_answer"],
)
def test_hasheous_igdb_metadata_keeps_the_hero_of_the_same_game(
    stored_id: int, igdb_answer: dict[str, object], expected: dict[str, str]
):
    rom_attrs: dict[str, object] = {"igdb_id": stored_id, "igdb_metadata": HERO}
    hasheous_answer = {"igdb_id": 1, "igdb_metadata": {"total_rating": "9"}}

    apply_metadata_priority(
        rom_attrs,
        {
            MetadataSource.IGDB: {"handler": igdb_answer},
            MetadataSource.HASHEOUS: {"handler": hasheous_answer},
        },
        [MetadataSource.HASHEOUS, MetadataSource.IGDB],
    )

    assert rom_attrs["igdb_metadata"] == expected
