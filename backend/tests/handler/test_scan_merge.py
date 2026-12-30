from types import SimpleNamespace
from unittest.mock import patch

import pytest
from tests.factories import make_rom

from handler.metadata.sgdb_handler import SGDBRom
from handler.scan.merge import apply_sgdb_match, keep_base_fields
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
    ("stored", "expected"),
    [("https://sgdb/hero.png", "https://sgdb/hero.png"), (None, "https://igdb/a.jpg")],
)
def test_a_refresh_keeps_a_stored_hero_and_fills_a_missing_one(
    platform: Platform, stored: str | None, expected: str
):
    rom = make_rom(platform, "Celeste", url_hero=stored)
    rom_attrs = {"fs_name": rom.fs_name, "url_hero": "https://igdb/a.jpg"}

    keep_base_fields(rom_attrs, rom)

    assert rom_attrs["url_hero"] == expected


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({}, {"url_cover": "sgdb-cover", "url_hero": "sgdb-hero"}),
        (
            {"url_hero": ["igdb", "sgdb"]},
            {"url_cover": "sgdb-cover", "url_hero": "igdb-hero"},
        ),
        (
            {"url_cover": ["igdb", "sgdb"]},
            {"url_cover": "igdb-cover", "url_hero": "sgdb-hero"},
        ),
    ],
    ids=["shared_priority", "hero_override", "cover_override"],
)
def test_steamgriddb_artwork_is_ranked_per_field(
    override: dict[str, list[str]], expected: dict[str, str]
):
    igdb = {"url_cover": "igdb-cover", "url_hero": "igdb-hero"}
    rom_attrs = dict(igdb)
    config = SimpleNamespace(
        SCAN_ARTWORK_PRIORITY=["sgdb", "igdb"], SCAN_ARTWORK_PRIORITY_OVERRIDES=override
    )

    with patch("handler.scan.sources.cm.get_config", return_value=config):
        apply_sgdb_match(
            rom_attrs,
            Rom(locked_fields=[]),
            SGDBRom(sgdb_id=7, url_cover="sgdb-cover", url_hero="sgdb-hero"),
            {MetadataSource.IGDB: {"handler": igdb}},
            keep_hero=True,
        )

    assert rom_attrs == {"sgdb_id": 7, **expected}


@pytest.mark.parametrize(
    ("keep_hero", "expected"), [(True, "igdb-hero"), (False, "sgdb-hero")]
)
def test_only_a_complete_rescan_lets_steamgriddb_replace_a_stored_hero(
    keep_hero: bool, expected: str
):
    rom_attrs = {"url_hero": "igdb-hero"}

    apply_sgdb_match(
        rom_attrs,
        Rom(locked_fields=[], url_hero="igdb-hero"),
        SGDBRom(sgdb_id=7, url_hero="sgdb-hero"),
        {},
        keep_hero=keep_hero,
    )

    assert rom_attrs["url_hero"] == expected
