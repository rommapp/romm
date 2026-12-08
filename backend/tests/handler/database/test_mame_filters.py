"""The arcade filters, read by the database off each set's `mame_metadata`."""

from typing import Any

from sqlalchemy import select
from tests.factories import make_rom

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_rom_handler
from handler.database.base_handler import sync_session
from models.platform import Platform
from models.rom import Rom, RomFacets

SF2CE: dict[str, Any] = {
    "set_type": "Clone",
    "parent": "sf2",
    "source": "capcom/cps1.cpp",
    "status": "Good",
    "mechanical": False,
    "orientation": "Horizontal",
    "display": "Raster",
    "controls": ["Joystick"],
    "player_count": "2",
}
CENTIPED: dict[str, Any] = {
    "set_type": "Parent",
    "parent": None,
    "source": "atari/centiped.cpp",
    "status": "Good",
    "mechanical": False,
    "orientation": "Vertical",
    "display": "Raster",
    "controls": ["Trackball"],
    "player_count": "2",
}
PINBALL: dict[str, Any] = {
    "set_type": "Parent",
    "parent": None,
    "source": "pinball/williams.cpp",
    "status": "Preliminary",
    "mechanical": True,
    "orientation": None,
    "display": None,
    "controls": [],
    "player_count": None,
}


def _ids(**filters: Any) -> set[int]:
    return {rom.id for rom in db_rom_handler.get_roms_scalar(**filters)}


def _arcade_roms(platform: Platform) -> tuple[Rom, Rom, Rom]:
    return (
        make_rom(platform, "sf2ce", mame_metadata=SF2CE),
        make_rom(platform, "centiped", mame_metadata=CENTIPED),
        make_rom(platform, "taf_l7", mame_metadata=PINBALL),
    )


class TestMameFacets:
    def test_the_mirror_holds_the_arcade_values(self, platform: Platform):
        sf2ce, _, _ = _arcade_roms(platform)

        with sync_session.begin() as session:
            facets = session.scalar(
                select(RomFacets).where(RomFacets.rom_id == sf2ce.id)
            )
        assert facets is not None
        assert facets.mame_set_type == "Clone"
        assert facets.mame_source == "capcom/cps1.cpp"
        assert facets.mame_status == "Good"
        assert facets.mame_orientation == "Horizontal"
        assert facets.mame_display == "Raster"
        assert facets.mame_controls == ["Joystick"]

    def test_a_rom_without_a_record_has_no_arcade_values(self, rom: Rom):
        with sync_session.begin() as session:
            facets = session.scalar(select(RomFacets).where(RomFacets.rom_id == rom.id))
        assert facets is not None
        assert facets.mame_set_type is None
        assert facets.mame_controls == []

    def test_filter_values_list_each_arcade_value(self, platform: Platform):
        _arcade_roms(platform)

        filters = db_rom_handler.get_rom_filters(UNRESTRICTED)
        assert filters["mame_set_types"] == ["Clone", "Parent"]
        assert filters["mame_sources"] == [
            "atari/centiped.cpp",
            "capcom/cps1.cpp",
            "pinball/williams.cpp",
        ]
        assert filters["mame_statuses"] == ["Good", "Preliminary"]
        assert filters["mame_orientations"] == ["Horizontal", "Vertical"]
        assert filters["mame_displays"] == ["Raster"]
        assert filters["mame_controls"] == ["Joystick", "Trackball"]


class TestMameFilters:
    def test_set_type(self, platform: Platform):
        sf2ce, centiped, pinball = _arcade_roms(platform)

        assert _ids(mame_set_types=["Clone"]) == {sf2ce.id}
        assert _ids(mame_set_types=["Clone"], mame_set_types_logic="none") == {
            centiped.id,
            pinball.id,
        }

    def test_source_driver(self, platform: Platform):
        _, centiped, _ = _arcade_roms(platform)

        assert _ids(mame_sources=["atari/centiped.cpp"]) == {centiped.id}

    def test_status_and_orientation_combine(self, platform: Platform):
        sf2ce, centiped, _ = _arcade_roms(platform)

        assert _ids(mame_statuses=["Good"]) == {sf2ce.id, centiped.id}
        assert _ids(mame_statuses=["Good"], mame_orientations=["Vertical"]) == {
            centiped.id
        }

    def test_controls(self, platform: Platform):
        sf2ce, centiped, _ = _arcade_roms(platform)

        assert _ids(mame_controls=["Trackball"]) == {centiped.id}
        assert _ids(mame_controls=["Joystick", "Trackball"]) == {
            sf2ce.id,
            centiped.id,
        }
        assert (
            _ids(mame_controls=["Joystick", "Trackball"], mame_controls_logic="all")
            == set()
        )

    def test_mechanical(self, platform: Platform, rom: Rom):
        sf2ce, centiped, pinball = _arcade_roms(platform)

        assert _ids(mame_mechanical=True) == {pinball.id}
        # A rom MAME has no record of matches neither answer.
        assert _ids(mame_mechanical=False) == {sf2ce.id, centiped.id}

    def test_player_count_reads_mame_last(self, platform: Platform):
        sf2ce, _, _ = _arcade_roms(platform)
        assert sf2ce.id in _ids(player_counts=["2"])

        db_rom_handler.update_rom(sf2ce.id, {"igdb_metadata": {"player_count": "4"}})

        assert sf2ce.id in _ids(player_counts=["4"])
        assert sf2ce.id not in _ids(player_counts=["2"])
