"""Checks for the Server Stats per-platform breakdowns.

Both breakdowns aggregate from the narrow `roms_facets` mirror (migration 0100,
extended with the provider match ids) rather than scanning the multi-gigabyte
`roms` table. The mirror is trigger-maintained, so these tests write ROMs
through the normal handler and assert the breakdowns read the mirrored values.
"""

from tests.factories import make_platform, make_play_session, make_rom

from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database import db_stats_handler
from models.user import User


class TestRegionBreakdown:
    def test_counts_regions_per_platform(self):
        platform_a = make_platform("platform_a")
        platform_b = make_platform("platform_b")
        make_rom(platform_a, "a1", regions=["USA", "Japan"])
        make_rom(platform_a, "a2", regions=["USA"])
        make_rom(platform_b, "b1", regions=["Europe"])

        breakdown = db_stats_handler.get_region_breakdown_by_platform(UNRESTRICTED)

        assert breakdown[platform_a.id] == [
            {"region": "USA", "count": 2},
            {"region": "Japan", "count": 1},
        ]
        assert breakdown[platform_b.id] == [{"region": "Europe", "count": 1}]

    def test_empty_regions_are_omitted(self):
        platform = make_platform("platform_empty")
        make_rom(platform, "no_region", regions=[])

        breakdown = db_stats_handler.get_region_breakdown_by_platform(UNRESTRICTED)

        assert platform.id not in breakdown

    def test_hidden_platforms_are_excluded(self):
        platform_a = make_platform("platform_a")
        platform_b = make_platform("platform_b")
        make_rom(platform_a, "a1", regions=["USA"])
        make_rom(platform_b, "b1", regions=["Europe"])

        breakdown = db_stats_handler.get_region_breakdown_by_platform(
            RomVisibilityFilter(hidden_platform_ids=frozenset({platform_b.id}))
        )

        assert platform_a.id in breakdown
        assert platform_b.id not in breakdown

    def test_hidden_roms_are_excluded(self):
        platform = make_platform("platform_a")
        make_rom(platform, "a1", regions=["USA"])
        hidden = make_rom(platform, "a2", regions=["USA"])

        breakdown = db_stats_handler.get_region_breakdown_by_platform(
            RomVisibilityFilter(hidden_rom_ids=frozenset({hidden.id}))
        )

        assert breakdown[platform.id] == [{"region": "USA", "count": 1}]

    def test_roms_above_the_age_limit_are_excluded(self):
        platform = make_platform("platform_a")
        make_rom(platform, "a1", regions=["USA"])
        make_rom(
            platform,
            "a2",
            regions=["USA"],
            igdb_metadata={"age_ratings": [{"category": "PEGI", "rating": "18"}]},
        )

        breakdown = db_stats_handler.get_region_breakdown_by_platform(
            RomVisibilityFilter(age_limit=16)
        )
        assert breakdown[platform.id] == [{"region": "USA", "count": 1}]
        assert db_stats_handler.get_roms_count(RomVisibilityFilter(age_limit=16)) == 1


class TestMetadataCoverage:
    def test_counts_matched_sources_per_platform(self):
        platform_a = make_platform("platform_a")
        platform_b = make_platform("platform_b")
        make_rom(platform_a, "a1", igdb_id=1, ss_id=2)
        make_rom(platform_a, "a2", igdb_id=3)
        make_rom(platform_b, "b1", moby_id=5)

        coverage = db_stats_handler.get_metadata_coverage_by_platform(UNRESTRICTED)

        assert {"source": "igdb", "matched": 2} in coverage[platform_a.id]
        assert {"source": "ss", "matched": 1} in coverage[platform_a.id]
        assert coverage[platform_b.id] == [{"source": "moby", "matched": 1}]

    def test_string_id_sources_are_counted(self):
        """flashpoint/gamelist/libretro ids are strings, not integers."""
        platform = make_platform("platform_a")
        make_rom(platform, "a1", flashpoint_id="abc", libretro_id="snes")

        coverage = db_stats_handler.get_metadata_coverage_by_platform(UNRESTRICTED)

        assert {"source": "flashpoint", "matched": 1} in coverage[platform.id]
        assert {"source": "libretro", "matched": 1} in coverage[platform.id]

    def test_blank_ids_are_not_counted(self):
        """0 and "" read as no match, as they do for `Rom.is_identified`."""
        platform = make_platform("platform_a")
        make_rom(platform, "a1", igdb_id=0, libretro_id="")
        make_rom(platform, "a2", ss_id=4)

        coverage = db_stats_handler.get_metadata_coverage_by_platform(UNRESTRICTED)

        assert coverage[platform.id] == [{"source": "ss", "matched": 1}]

    def test_unmatched_sources_are_omitted(self):
        platform = make_platform("platform_a")
        make_rom(platform, "a1", igdb_id=1)

        coverage = db_stats_handler.get_metadata_coverage_by_platform(UNRESTRICTED)

        sources = {item["source"] for item in coverage[platform.id]}
        assert sources == {"igdb"}

    def test_hidden_platforms_are_excluded(self):
        platform_a = make_platform("platform_a")
        platform_b = make_platform("platform_b")
        make_rom(platform_a, "a1", igdb_id=1)
        make_rom(platform_b, "b1", igdb_id=2)

        coverage = db_stats_handler.get_metadata_coverage_by_platform(
            RomVisibilityFilter(hidden_platform_ids=frozenset({platform_b.id}))
        )

        assert platform_a.id in coverage
        assert platform_b.id not in coverage

    def test_hidden_roms_are_excluded(self):
        platform = make_platform("platform_a")
        make_rom(platform, "a1", igdb_id=1)
        hidden = make_rom(platform, "a2", igdb_id=2)

        coverage = db_stats_handler.get_metadata_coverage_by_platform(
            RomVisibilityFilter(hidden_rom_ids=frozenset({hidden.id}))
        )

        assert coverage[platform.id] == [{"source": "igdb", "matched": 1}]


class TestPlayTimeByPlatform:
    def test_sums_the_users_sessions_per_platform(
        self, admin_user: User, viewer_user: User
    ):
        platform_a = make_platform("platform_a")
        platform_b = make_platform("platform_b")
        rom_a1, rom_a2 = make_rom(platform_a, "a1"), make_rom(platform_a, "a2")
        rom_b = make_rom(platform_b, "b1")
        make_play_session(rom_a1, admin_user, 1_000)
        make_play_session(rom_a2, admin_user, 2_000)
        make_play_session(rom_b, viewer_user, 4_000)
        # A session whose ROM is gone belongs to no platform.
        make_play_session(None, admin_user, 8_000)

        assert db_stats_handler.get_play_time_by_platform(
            admin_user.id, UNRESTRICTED
        ) == {platform_a.id: 3_000}

    def test_hidden_roms_and_platforms_are_excluded(self, admin_user: User):
        platform_a = make_platform("platform_a")
        platform_b = make_platform("platform_b")
        hidden_rom = make_rom(platform_a, "a1")
        for rom in (hidden_rom, make_rom(platform_a, "a2"), make_rom(platform_b, "b1")):
            make_play_session(rom, admin_user, 1_000)

        assert db_stats_handler.get_play_time_by_platform(
            admin_user.id,
            RomVisibilityFilter(
                hidden_rom_ids=frozenset({hidden_rom.id}),
                hidden_platform_ids=frozenset({platform_b.id}),
            ),
        ) == {platform_a.id: 1_000}
