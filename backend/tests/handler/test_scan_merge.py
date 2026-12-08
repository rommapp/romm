from tests.factories import make_rom

from handler.scan.merge import keep_base_fields
from models.platform import Platform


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


SF2CEJC_TITLE = "Street Fighter II': Champion Edition (Japan 920513)"


def test_an_unmatched_arcade_set_takes_the_mame_title(platform: Platform):
    rom = make_rom(platform, "sf2cejc")
    rom_attrs = {
        "fs_name": rom.fs_name,
        "name": None,
        "mame_metadata": {"description": SF2CEJC_TITLE},
    }

    keep_base_fields(rom_attrs, rom)

    assert rom_attrs["name"] == SF2CEJC_TITLE


def test_a_match_replaces_the_mame_title_from_an_earlier_scan(platform: Platform):
    mame_metadata = {"description": SF2CEJC_TITLE}
    rom = make_rom(
        platform, SF2CEJC_TITLE, fs_stem="sf2cejc", mame_metadata=mame_metadata
    )
    rom_attrs = {
        "fs_name": rom.fs_name,
        "name": "Street Fighter II: Champion Edition",
        "mame_metadata": mame_metadata,
    }

    keep_base_fields(rom_attrs, rom)

    assert rom_attrs["name"] == "Street Fighter II: Champion Edition"
