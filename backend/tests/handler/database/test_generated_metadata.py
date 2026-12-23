"""End-to-end checks for the roms_metadata derivations.

roms_metadata is a view over STORED generated columns on ``roms`` (migration
0098). These tests write raw provider-metadata blobs and assert the values the
engine derives and exposes through ``Rom.metadatum``, covering the facet
columns, the rating average, the gamelist date wrapper, and the quoted-string
date that the old view silently truncated to ``0``.
"""

import pytest

from handler.database import db_rom_handler
from models.rom import Rom


def _reload(rom: Rom) -> Rom:
    reloaded = db_rom_handler.get_rom(rom.id)
    assert reloaded is not None
    return reloaded


class TestGeneratedMetadata:
    def test_igdb_derivations(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "igdb_metadata": {
                    "genres": ["Action", "RPG"],
                    "franchises": ["Zelda"],
                    "game_modes": ["Single player"],
                    "total_rating": "80",
                    "first_release_date": "1569369600",
                    "age_ratings": [{"rating": "E"}, {"rating": "T"}],
                    "player_count": "4",
                },
            },
        )

        meta = _reload(rom).metadatum
        assert meta.genres == ["Action", "RPG"]
        assert meta.franchises == ["Zelda"]
        assert meta.game_modes == ["Single player"]
        assert meta.age_ratings == ["E", "T"]
        assert meta.player_count == "4"
        assert meta.average_rating == 80.0
        # Quoted-string epoch seconds -> ms. The old view truncated this to 0.
        assert meta.first_release_date == 1569369600000

    def test_publishers_developers_derivation(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "ss_metadata": {
                    "companies": ["Atari", "Artech Studios"],
                    "publishers": ["Atari"],
                    "developers": ["Artech Studios"],
                },
            },
        )

        meta = _reload(rom).metadatum
        # Raw view order preserved here (the response schema sorts on serialize).
        assert meta.companies == ["Atari", "Artech Studios"]
        assert meta.publishers == ["Atari"]
        assert meta.developers == ["Artech Studios"]

    def test_publishers_developers_default_empty(self, rom: Rom):
        # companies present but no split fields -> new fields stay empty.
        db_rom_handler.update_rom(
            rom.id,
            {"ss_metadata": {"companies": ["Nintendo"]}},
        )

        meta = _reload(rom).metadatum
        assert meta.companies == ["Nintendo"]
        assert meta.publishers == []
        assert meta.developers == []

    def test_steam_derivations(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "steam_metadata": {
                    "genres": ["Action", "Indie"],
                    "companies": ["Team Cherry"],
                    "developers": ["Team Cherry"],
                    "publishers": ["Team Cherry"],
                    "game_modes": ["Single player"],
                    "total_rating": "87",
                    "first_release_date": 1487894400,
                },
            },
        )

        meta = _reload(rom).metadatum
        assert meta.genres == ["Action", "Indie"]
        assert meta.companies == ["Team Cherry"]
        assert meta.developers == ["Team Cherry"]
        assert meta.publishers == ["Team Cherry"]
        assert meta.game_modes == ["Single player"]
        assert meta.average_rating == 87.0
        # Steam stores epoch seconds; the column exposes milliseconds.
        assert meta.first_release_date == 1487894400000

    def test_steam_yields_to_every_other_provider(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "gamelist_metadata": {"genres": ["Platform"]},
                "igdb_metadata": {"total_rating": "80"},
                "steam_metadata": {"genres": ["Action"], "total_rating": "60"},
            },
        )

        meta = _reload(rom).metadatum
        assert meta.genres == ["Platform"]
        # Ratings are averaged rather than ranked, so Steam's still counts.
        assert meta.average_rating == 70.0

    def test_arcadedb_derivations(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "arcadedb_metadata": {
                    "genres": ["Fighter / Versus"],
                    "companies": ["Capcom"],
                    "franchises": ["Street Fighter"],
                    "player_count": "1-2",
                    "first_release_date": 694224000,
                },
            },
        )

        meta = _reload(rom).metadatum
        assert meta.genres == ["Fighter / Versus"]
        assert meta.companies == ["Capcom"]
        assert meta.franchises == ["Street Fighter"]
        assert meta.player_count == "1-2"
        assert meta.first_release_date == 694224000000

    def test_arcadedb_yields_to_every_other_provider(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "ss_metadata": {"player_count": "1-4"},
                "steam_metadata": {"genres": ["Action"]},
                "arcadedb_metadata": {
                    "genres": ["Fighter / Versus"],
                    "player_count": "1-2",
                },
            },
        )

        meta = _reload(rom).metadatum
        assert meta.genres == ["Action"]
        assert meta.player_count == "1-4"

    def test_ifdb_derivations(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "ifdb_metadata": {
                    "genres": ["Cave crawl"],
                    "companies": ["Marc Blank"],
                    "developers": ["Marc Blank"],
                    "franchises": ["Zork"],
                    "first_release_date": 315532800,
                    "average_rating": 3.83,
                },
            },
        )

        meta = _reload(rom).metadatum
        assert meta.genres == ["Cave crawl"]
        assert meta.companies == ["Marc Blank"]
        assert meta.developers == ["Marc Blank"]
        assert meta.franchises == ["Zork"]
        assert meta.first_release_date == 315532800000
        assert meta.average_rating == pytest.approx(76.6)

    def test_ifdb_yields_to_every_other_provider(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "moby_metadata": {"moby_score": "8.0"},
                "arcadedb_metadata": {"genres": ["Fighter / Versus"]},
                "ifdb_metadata": {"genres": ["Cave crawl"], "average_rating": 3},
            },
        )

        meta = _reload(rom).metadatum
        assert meta.genres == ["Fighter / Versus"]
        # Ratings are averaged rather than ranked, so IFDB's still counts.
        assert meta.average_rating == 70.0

    def test_rating_average_across_providers(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {
                "igdb_metadata": {"total_rating": "84"},
                "ss_metadata": {"ss_score": "8"},  # * 10 -> 80
            },
        )

        meta = _reload(rom).metadatum
        assert meta.average_rating == 82.0

    def test_precedence_falls_through_to_gamelist_date(self, rom: Rom):
        # No earlier provider supplies first_release_date, so the gamelist
        # branch (parsed through the immutable UTC wrapper) wins.
        db_rom_handler.update_rom(
            rom.id,
            {"gamelist_metadata": {"first_release_date": "20200101T000000"}},
        )

        meta = _reload(rom).metadatum
        assert meta.first_release_date == 1577836800000  # 2020-01-01T00:00:00Z

    def test_gamelist_leap_day_is_accepted(self, rom: Rom):
        db_rom_handler.update_rom(
            rom.id,
            {"gamelist_metadata": {"first_release_date": "20240229T000000"}},
        )

        meta = _reload(rom).metadatum
        assert meta.first_release_date == 1709164800000  # 2024-02-29T00:00:00Z

    @pytest.mark.parametrize(
        "release_date",
        [
            "00000000T000000",  # what ES/ES-DE/Skyscraper write for "unknown"
            "19700000T000000",
            "20201301T000000",
            "20200230T000000",
        ],
    )
    def test_calendar_invalid_gamelist_date_yields_null(
        self, rom: Rom, release_date: str
    ):
        # These pass the 8+6 digit regex but are not real dates. The write must
        # succeed rather than raise out of the generated-column expression.
        db_rom_handler.update_rom(
            rom.id,
            {"gamelist_metadata": {"first_release_date": release_date}},
        )

        meta = _reload(rom).metadatum
        assert meta.first_release_date is None

    def test_empty_metadata_yields_defaults(self, rom: Rom):
        meta = _reload(rom).metadatum
        assert meta.genres == []
        assert meta.franchises == []
        assert meta.age_ratings == []
        assert meta.player_count is None
        assert meta.first_release_date is None
        assert meta.average_rating is None

    @pytest.mark.parametrize(
        ("metadata", "expected"),
        [
            ({}, None),
            ({"steam_metadata": {"genres": ["RPG"]}}, None),
            ({"igdb_metadata": {"player_count": "1"}}, "1"),
            (
                {
                    "igdb_metadata": {"player_count": "1"},
                    "gamelist_metadata": {"player_count": "2-4"},
                },
                "2-4",
            ),
            (
                {
                    "ss_metadata": {"player_count": "2"},
                    "igdb_metadata": {"player_count": "4"},
                },
                "2",
            ),
            (
                {
                    "manual_metadata": {"player_count": ""},
                    "gamelist_metadata": {"player_count": None},
                },
                None,
            ),
            (
                {
                    "manual_metadata": {"player_count": ""},
                    "igdb_metadata": {"player_count": "1"},
                },
                "1",
            ),
        ],
    )
    def test_player_count_is_set_only_by_a_provider(
        self, rom: Rom, metadata: dict[str, dict[str, object]], expected: str | None
    ):
        if metadata:
            db_rom_handler.update_rom(rom.id, metadata)

        assert _reload(rom).metadatum.player_count == expected
