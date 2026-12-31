import pytest
from tests.factories import make_rom

from handler.metadata.sgdb_handler import SGDBMetadata, SGDBRom
from handler.scan.merge import apply_sgdb_match, keep_base_fields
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
