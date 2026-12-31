"""Ordering the gallery by a per-user `rom_user` field.

Sorting on one must keep every rom in the results and in the count, with the
unset keys last in both directions. Rating, difficulty and completion default
to 0 in an existing row, which renders as unset and sorts as unset.
"""

import re
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import inspect, select
from tests.factories import make_play_session, make_rom
from tests.sql_dialects import MARIADB_DIALECT, POSTGRESQL_DIALECT, compile_sql

from endpoints.responses.rom import RomUserSchema
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database import db_play_session_handler, db_rom_handler
from handler.database.base_handler import sync_session
from handler.database.roms.rom_filters import RomFilterParams
from models.platform import Platform
from models.rom import Rom, RomUser, RomUserStatus
from models.user import User


def _make_rom(
    platform: Platform,
    name: str,
    *,
    region: str | None = None,
    igdb_id: int | None = None,
) -> Rom:
    full_name = f"{name} ({region})" if region else name
    return make_rom(
        platform,
        name,
        fs_stem=full_name,
        fs_name_no_tags=name,
        igdb_id=igdb_id,
        regions=[region] if region else [],
    )


def _set_rom_user_fields(rom: Rom, user: User, fields: dict[str, object]) -> None:
    rom_user = db_rom_handler.add_rom_user(rom_id=rom.id, user_id=user.id)
    db_rom_handler.update_rom_user(rom_user.id, fields)


def _ordered_names(
    user: User, order_by: str, order_dir: str, *, attr: str = "name", **kwargs: Any
) -> list[str]:
    return [
        getattr(rom, attr)
        for rom in db_rom_handler.get_roms_scalar(
            order_by=order_by, order_dir=order_dir, user_id=user.id, **kwargs
        )
    ]


class TestRomUserSortQueryShape:
    def test_sort_keeps_the_outer_join(self):
        query, sort_key = db_rom_handler.get_roms_query(
            order_by="last_played", user_id=1
        )
        sql = str(query)

        assert "LEFT OUTER JOIN rom_user" in sql
        # The user restriction belongs in the join's ON clause; in the WHERE it
        # would turn the join into an inner one and drop untouched roms.
        assert "rom_user.user_id" not in str(query.whereclause or "")
        assert sort_key.column is RomUser.last_played

    # The dialect matrix for the shared NULL-placement block lives in
    # test_roms_metadata_sort.py; this pins the rom_user branch's shape.
    def test_zero_default_columns_fold_zero_into_the_null_bucket(self):
        query, sort_key = db_rom_handler.get_roms_query(order_by="rating", user_id=1)

        # NULLIF turns the 0 default into a NULL sort key, so a touched but
        # unset rom lands in the same trailing bucket as an untouched one.
        assert (
            "ORDER BY nullif(rom_user.rating, :nullif_1) IS NULL, "
            "nullif(rom_user.rating, :nullif_1) ASC"
        ) in compile_sql(query, MARIADB_DIALECT)
        assert sort_key.column is RomUser.rating

    @pytest.mark.parametrize(
        "order_by", ["metadatum", "rom_users", "rom", "user", "__table__"]
    )
    @pytest.mark.parametrize("user_id", [None, 1])
    def test_non_column_order_by_falls_back_to_the_name_sort(
        self, order_by: str, user_id: int | None
    ):
        # A relationship or dunder name is not a sortable column; it must
        # resolve to the name sort instead of raising while ordering builds.
        query, sort_key = db_rom_handler.get_roms_query(
            order_by=order_by, user_id=user_id
        )

        assert sort_key.column is Rom.name_sort_key
        assert "ORDER BY roms.name_sort_key ASC" in str(query)


class TestRomUserSortResults:
    @pytest.fixture
    def library(self, admin_user: User, platform: Platform) -> None:
        _set_rom_user_fields(
            _make_rom(platform, "barely_touched"),
            admin_user,
            {
                "rating": 2,
                "last_played": datetime(2020, 1, 1, tzinfo=timezone.utc),
                "status": RomUserStatus.INCOMPLETE,
            },
        )
        _set_rom_user_fields(
            _make_rom(platform, "well_loved"),
            admin_user,
            {
                "rating": 9,
                "last_played": datetime(2024, 6, 1, tzinfo=timezone.utc),
                "status": RomUserStatus.FINISHED,
            },
        )
        _make_rom(platform, "untouched")
        # Touched (the rom_user row exists) but explicitly unrated: the 0 must
        # sort with the untouched bucket, not before the real ratings.
        _set_rom_user_fields(
            _make_rom(platform, "played_unrated"),
            admin_user,
            {
                "rating": 0,
                "last_played": datetime(2022, 1, 1, tzinfo=timezone.utc),
            },
        )

    # Ties inside the unset bucket follow the rom id in the sort direction.
    @pytest.mark.parametrize(
        ("order_by", "order_dir", "expected"),
        [
            (
                "last_played",
                "asc",
                ["barely_touched", "played_unrated", "well_loved", "untouched"],
            ),
            (
                "last_played",
                "desc",
                ["well_loved", "played_unrated", "barely_touched", "untouched"],
            ),
            (
                "rating",
                "asc",
                ["barely_touched", "well_loved", "untouched", "played_unrated"],
            ),
            (
                "rating",
                "desc",
                ["well_loved", "barely_touched", "played_unrated", "untouched"],
            ),
        ],
    )
    def test_unset_user_fields_sort_last(
        self,
        admin_user: User,
        library: None,
        order_by: str,
        order_dir: str,
        expected: list[str],
    ):
        assert _ordered_names(admin_user, order_by, order_dir) == expected

    def test_count_includes_roms_without_a_rom_user_row(
        self, admin_user: User, library: None
    ):
        query, _ = db_rom_handler.get_roms_query(
            order_by="rating", user_id=admin_user.id
        )

        assert db_rom_handler.get_rom_count(query=query) == 4

    @pytest.mark.parametrize("order_by", ["last_played", "status"])
    def test_char_index_skips_non_lexical_sorts(self, admin_user: User, order_by: str):
        query, sort_key = db_rom_handler.get_roms_query(
            order_by=order_by, user_id=admin_user.id
        )

        # Offsets into a non-lexical order (a date, or an enum the database
        # orders by declaration) would hand the alpha strip wrong targets.
        _, letters = db_rom_handler.get_gallery_index(
            query,
            query,
            RomFilterParams(),
            sort_key=sort_key,
            order_by=order_by,
            order_dir="asc",
            user_id=admin_user.id,
            visibility=UNRESTRICTED,
        )
        assert letters == []


def _grouped_names(
    user: User, platform: Platform, order_dir: str, order_by: str = "last_played"
) -> list[str]:
    return _ordered_names(
        user,
        order_by,
        order_dir,
        attr="fs_name_no_ext",
        platform_ids=[platform.id],
        group_by_meta_id=True,
    )


class TestGroupedRomUserSortResults:
    """Grouped galleries sort each group by its best sibling's key (#4447)."""

    @pytest.fixture
    def grouped_library(self, admin_user: User, platform: Platform) -> None:
        # Sonic: the USA rom is the representative (region rank), but only the
        # Japan sibling was played, most recently of all.
        _make_rom(platform, "Sonic", region="USA", igdb_id=100)
        _set_rom_user_fields(
            _make_rom(platform, "Sonic", region="Japan", igdb_id=100),
            admin_user,
            {"last_played": datetime(2025, 6, 1, tzinfo=timezone.utc)},
        )
        # Tails: a played group of one.
        _set_rom_user_fields(
            _make_rom(platform, "Tails", region="USA", igdb_id=200),
            admin_user,
            {"last_played": datetime(2024, 1, 1, tzinfo=timezone.utc)},
        )
        # Knuckles: every sibling untouched.
        _make_rom(platform, "Knuckles", region="USA", igdb_id=300)
        _make_rom(platform, "Knuckles", region="Japan", igdb_id=300)

    @pytest.mark.parametrize(
        ("order_dir", "expected"),
        [
            # The Japan sibling's play surfaces Sonic first, while the USA rom
            # stays the displayed representative.
            ("desc", ["Sonic (USA)", "Tails (USA)", "Knuckles (USA)"]),
            # Ascending takes each group's earliest non-NULL key; the fully
            # unplayed group stays in the NULL tail in both directions.
            ("asc", ["Tails (USA)", "Sonic (USA)", "Knuckles (USA)"]),
        ],
    )
    def test_group_sorts_by_its_best_sibling(
        self,
        admin_user: User,
        platform: Platform,
        grouped_library: None,
        order_dir: str,
        expected: list[str],
    ):
        assert _grouped_names(admin_user, platform, order_dir) == expected

    def test_hidden_sibling_does_not_drive_the_group(
        self, admin_user: User, platform: Platform, grouped_library: None
    ):
        # The newest play in the library belongs to a hidden Knuckles sibling,
        # so its group must stay in the NULL tail.
        _set_rom_user_fields(
            _make_rom(platform, "Knuckles", region="Europe", igdb_id=300),
            admin_user,
            {"last_played": datetime(2026, 1, 1, tzinfo=timezone.utc), "hidden": True},
        )

        assert _grouped_names(admin_user, platform, "desc") == [
            "Sonic (USA)",
            "Tails (USA)",
            "Knuckles (USA)",
        ]

    def test_permission_hidden_sibling_does_not_drive_the_group(
        self, admin_user: User, platform: Platform, grouped_library: None
    ):
        # The newest play belongs to a sibling an admin hid from this user, so
        # it can neither represent its group nor drive the group's key.
        admin_hidden = _make_rom(platform, "Knuckles", region="Europe", igdb_id=300)
        _set_rom_user_fields(
            admin_hidden,
            admin_user,
            {"last_played": datetime(2026, 1, 1, tzinfo=timezone.utc)},
        )

        query, _ = db_rom_handler.get_roms_query(
            order_by="last_played", order_dir="desc", user_id=admin_user.id
        )
        grouped = db_rom_handler.filter_roms(
            filters=RomFilterParams(platform_ids=[platform.id], group_by_meta_id=True),
            query=query,
            order_by="last_played",
            order_dir="desc",
            user_id=admin_user.id,
            visibility=RomVisibilityFilter(hidden_rom_ids=frozenset({admin_hidden.id})),
        )
        by_id = {
            rom.id: rom.fs_name_no_ext
            for rom in db_rom_handler.get_roms_scalar(user_id=admin_user.id)
        }

        assert [
            by_id[rom_id] for rom_id in db_rom_handler.get_rom_id_index(query=grouped)
        ] == [
            "Sonic (USA)",
            "Tails (USA)",
            "Knuckles (USA)",
        ]

    def test_grouped_id_index_follows_the_group_order(
        self, admin_user: User, platform: Platform, grouped_library: None
    ):
        query, _ = db_rom_handler.get_roms_query(
            order_by="last_played", order_dir="desc", user_id=admin_user.id
        )
        grouped = db_rom_handler.filter_roms(
            filters=RomFilterParams(platform_ids=[platform.id], group_by_meta_id=True),
            query=query,
            order_by="last_played",
            order_dir="desc",
            user_id=admin_user.id,
        )

        ids = db_rom_handler.get_rom_id_index(query=grouped)
        by_id = {
            rom.id: rom.fs_name_no_ext
            for rom in db_rom_handler.get_roms_scalar(user_id=admin_user.id)
        }

        assert [by_id[rom_id] for rom_id in ids] == [
            "Sonic (USA)",
            "Tails (USA)",
            "Knuckles (USA)",
        ]

    def test_ungrouped_sort_still_ranks_each_rom_by_its_own_key(
        self, admin_user: User, platform: Platform, grouped_library: None
    ):
        names = _ordered_names(
            admin_user,
            "last_played",
            "desc",
            attr="fs_name_no_ext",
            platform_ids=[platform.id],
        )

        assert names == [
            "Sonic (Japan)",
            "Tails (USA)",
            "Knuckles (Japan)",
            "Knuckles (USA)",
            "Sonic (USA)",
        ]

    def test_grouped_count_spans_all_groups(
        self, admin_user: User, platform: Platform, grouped_library: None
    ):
        query, _ = db_rom_handler.get_roms_query(
            order_by="last_played", order_dir="desc", user_id=admin_user.id
        )
        grouped = db_rom_handler.filter_roms(
            filters=RomFilterParams(platform_ids=[platform.id], group_by_meta_id=True),
            query=query,
            order_by="last_played",
            order_dir="desc",
            user_id=admin_user.id,
        )

        assert db_rom_handler.get_rom_count(query=grouped) == 3


class TestGroupedRomUserSortQueryShape:
    def _grouped_query(self, order_by: str, order_dir: str = "desc"):
        query, _ = db_rom_handler.get_roms_query(
            order_by=order_by, order_dir=order_dir, user_id=1
        )
        return db_rom_handler.filter_roms(
            filters=RomFilterParams(group_by_meta_id=True),
            query=query,
            order_by=order_by,
            order_dir=order_dir,
            user_id=1,
        )

    def _grouped_sql(self, order_by: str, order_dir: str = "desc") -> str:
        return compile_sql(self._grouped_query(order_by, order_dir), MARIADB_DIALECT)

    @pytest.mark.parametrize(
        ("order_dir", "aggregate"), [("desc", "max"), ("asc", "min")]
    )
    def test_group_key_aggregates_with_the_sort_direction(
        self, order_dir: str, aggregate: str
    ):
        sql = self._grouped_sql("last_played", order_dir)
        direction = order_dir.upper()

        # Hidden siblings are masked to NULL so they cannot drive the group.
        assert (
            f"{aggregate}(CASE WHEN (rom_user.hidden IS false OR "
            "rom_user.hidden IS NULL) THEN rom_user.last_played END) OVER"
        ) in sql
        # The aggregate reuses row_number's window spec (one sort pass), with a
        # whole-partition frame so it still covers every sibling.
        assert "ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING" in sql
        # A ROM outside every group sorts by its own key.
        assert "IS NULL) THEN rom_user.last_played ELSE" in sql
        # NULLs-last carries over from the ungrouped sort: ascending needs the
        # leading IS NULL term, DESC already places NULLs last on MariaDB.
        assert ("group_sort_value END IS NULL" in sql) == (order_dir == "asc")
        assert f"group_sort_value END {direction}, roms.id {direction}" in sql

    def test_group_key_join_stays_outer(self):
        sql = self._grouped_sql("last_played")

        assert "LEFT OUTER JOIN (SELECT" in sql
        # The IS NULL arm keeps the ROMs without a group.
        assert re.search(r"\.id IS NULL OR \w+\.row_num = :row_num_\d+", sql)

    @pytest.mark.parametrize("order_by", ["name", "last_played"])
    def test_window_numbers_only_grouped_roms(self, order_by: str):
        sql = self._grouped_sql(order_by)

        assert "JOIN rom_sibling_groups ON" in sql
        assert "LEFT OUTER JOIN rom_sibling_groups" not in sql

    @pytest.mark.parametrize("order_by", ["name", "last_played"])
    def test_mariadb_window_drives_from_the_covering_index(self, order_by: str):
        sql = self._grouped_sql(order_by)

        # roms leads the window's FROM, so it is read first, off the index.
        assert "SELECT STRAIGHT_JOIN" in sql
        assert (
            "FROM roms FORCE INDEX (idx_roms_sibling_cover)"
            " LEFT OUTER JOIN rom_user" in " ".join(sql.split())
        )

    @pytest.mark.parametrize("order_by", ["name", "last_played"])
    def test_postgresql_window_has_no_mysql_hints(self, order_by: str):
        sql = compile_sql(self._grouped_query(order_by), POSTGRESQL_DIALECT)

        assert "STRAIGHT_JOIN" not in sql
        assert "FORCE INDEX" not in sql

    @pytest.mark.parametrize(
        ("order_by", "order_clause"),
        [
            ("name", "ORDER BY roms.name_sort_key DESC, roms.id DESC"),
            ("status", "ORDER BY rom_user.status DESC, roms.id DESC"),
        ],
    )
    def test_lexical_and_enum_sorts_keep_the_representative_key(
        self, order_by: str, order_clause: str
    ):
        sql = self._grouped_sql(order_by)

        # MIN/MAX diverge from ORDER BY semantics for enums, and a lexical
        # group key would disagree with the representative's displayed label.
        assert "group_sort_value" not in sql
        # Outranked versions are excluded, so a ROM without a group passes.
        assert "NOT IN" not in sql
        assert re.search(
            r"\) AS (\w+) ON roms\.id = \1\.id AND \1\.row_num > :row_num_\d+"
            r"\s+WHERE \1\.id IS NULL",
            sql,
        )
        assert order_clause in sql


class TestGroupedRepresentativeVisibility:
    """A group's representative is picked among the siblings the user sees."""

    def _names(self, user: User, platform: Platform, **kwargs: Any) -> list[str]:
        return _ordered_names(
            user,
            "name",
            "asc",
            attr="fs_name_no_ext",
            platform_ids=[platform.id],
            group_by_meta_id=True,
            **kwargs,
        )

    def test_hidden_representative_promotes_a_visible_sibling(
        self, admin_user: User, platform: Platform
    ):
        _set_rom_user_fields(
            _make_rom(platform, "Sonic", region="USA", igdb_id=100),
            admin_user,
            {"hidden": True},
        )
        _make_rom(platform, "Sonic", region="Japan", igdb_id=100)

        assert self._names(admin_user, platform) == ["Sonic (Japan)"]

    def test_fully_hidden_group_stays_out(self, admin_user: User, platform: Platform):
        for region in ("USA", "Japan"):
            _set_rom_user_fields(
                _make_rom(platform, "Sonic", region=region, igdb_id=100),
                admin_user,
                {"hidden": True},
            )

        assert self._names(admin_user, platform) == []

    def test_hidden_status_view_shows_the_hidden_sibling(
        self, admin_user: User, platform: Platform
    ):
        _make_rom(platform, "Sonic", region="USA", igdb_id=100)
        _set_rom_user_fields(
            _make_rom(platform, "Sonic", region="Japan", igdb_id=100),
            admin_user,
            {"hidden": True},
        )

        assert self._names(admin_user, platform, statuses=["hidden"]) == [
            "Sonic (Japan)"
        ]

    def test_status_match_on_a_non_primary_sibling_keeps_the_group(
        self, admin_user: User, platform: Platform
    ):
        _make_rom(platform, "Sonic", region="USA", igdb_id=100)
        _set_rom_user_fields(
            _make_rom(platform, "Sonic", region="Japan", igdb_id=100),
            admin_user,
            {"now_playing": True},
        )

        assert self._names(admin_user, platform, statuses=["now_playing"]) == [
            "Sonic (Japan)"
        ]

    def test_non_matching_sibling_does_not_drive_the_group_sort(
        self, admin_user: User, platform: Platform
    ):
        # Sonic's newest play belongs to the Japan sibling, which the status
        # filter drops, so its group sorts by the matching USA play.
        _set_rom_user_fields(
            _make_rom(platform, "Sonic", region="USA", igdb_id=100),
            admin_user,
            {
                "now_playing": True,
                "last_played": datetime(2020, 1, 1, tzinfo=timezone.utc),
            },
        )
        _set_rom_user_fields(
            _make_rom(platform, "Sonic", region="Japan", igdb_id=100),
            admin_user,
            {"last_played": datetime(2026, 1, 1, tzinfo=timezone.utc)},
        )
        _set_rom_user_fields(
            _make_rom(platform, "Tails", region="USA", igdb_id=200),
            admin_user,
            {
                "now_playing": True,
                "last_played": datetime(2024, 1, 1, tzinfo=timezone.utc),
            },
        )

        assert _ordered_names(
            admin_user,
            "last_played",
            "desc",
            attr="fs_name_no_ext",
            platform_ids=[platform.id],
            group_by_meta_id=True,
            statuses=["now_playing"],
        ) == ["Tails (USA)", "Sonic (USA)"]


class TestPlayTimeSort:
    """`play_time_ms` on `rom_user` follows the user's play sessions."""

    @pytest.fixture
    def played(
        self, admin_user: User, viewer_user: User, platform: Platform
    ) -> dict[str, Rom]:
        roms = {
            name: _make_rom(platform, name)
            for name in ("short", "long", "never", "new")
        }
        for name in ("short", "long", "never"):
            db_rom_handler.add_rom_user(roms[name].id, admin_user.id)
        make_play_session(roms["short"], admin_user, 5_000)
        make_play_session(roms["long"], admin_user, 3_000)
        make_play_session(roms["long"], admin_user, 4_000)
        # Another user's sessions don't count toward the caller's total.
        db_rom_handler.add_rom_user(roms["never"].id, viewer_user.id)
        make_play_session(roms["never"], viewer_user, 60_000)
        return roms

    @pytest.mark.parametrize(
        ("order_dir", "expected"),
        [
            ("desc", ["long", "short", "new", "never"]),
            ("asc", ["short", "long", "never", "new"]),
        ],
    )
    def test_sorts_by_the_callers_summed_sessions(
        self,
        admin_user: User,
        played: dict[str, Rom],
        order_dir: str,
        expected: list[str],
    ):
        assert _ordered_names(admin_user, "play_time_ms", order_dir) == expected

    @pytest.mark.parametrize("grouped", [False, True])
    def test_unplayed_and_untracked_roms_tie_as_unset(
        self, admin_user: User, platform: Platform, grouped: bool
    ):
        # A zero total, and sessions without the caller's rom_user row, both read as 0.
        zero, untracked, played = (
            _make_rom(platform, name) for name in ("zero", "untracked", "played")
        )
        for rom, duration_ms in ((zero, 0), (untracked, 9_000), (played, 1_000)):
            if rom is not untracked:
                db_rom_handler.add_rom_user(rom.id, admin_user.id)
            make_play_session(rom, admin_user, duration_ms)

        for order_dir, expected in (
            ("asc", [played.id, zero.id, untracked.id]),
            ("desc", [played.id, untracked.id, zero.id]),
        ):
            # Without the resolved sort key, `filter_roms` joins the totals itself.
            query, sort_key = db_rom_handler.get_roms_query(
                order_by="play_time_ms", order_dir=order_dir, user_id=admin_user.id
            )
            for key in (sort_key, None):
                ids = db_rom_handler.filter_roms(
                    query=query,
                    filters=RomFilterParams(group_by_meta_id=grouped),
                    sort_key=key,
                    order_by="play_time_ms",
                    order_dir=order_dir,
                    user_id=admin_user.id,
                    include_related=False,
                    visibility=UNRESTRICTED,
                ).with_only_columns(Rom.id)
                with sync_session.begin() as session:
                    assert list(session.scalars(ids)) == expected

    def test_the_stored_total_follows_added_and_deleted_sessions(
        self, admin_user: User, played: dict[str, Rom]
    ):
        rom_id = played["long"].id

        def stored_total() -> int | None:
            with sync_session.begin() as session:
                return session.scalar(
                    select(RomUser.play_time_ms).filter_by(
                        rom_id=rom_id, user_id=admin_user.id
                    )
                )

        assert stored_total() == 7_000
        first = db_play_session_handler.get_sessions(admin_user.id, rom_id=rom_id)[0]
        assert db_play_session_handler.delete_session(
            first.id, admin_user.id, UNRESTRICTED
        )
        assert stored_total() == 7_000 - first.duration_ms

    def test_each_user_reads_their_own_total(
        self, admin_user: User, viewer_user: User, played: dict[str, Rom]
    ):
        rom = db_rom_handler.get_rom(played["never"].id)
        assert rom is not None
        # Only the caller's total is read, never another user's.
        assert all("play_time_ms" in inspect(row).unloaded for row in rom.rom_users)

        for user, total in ((admin_user, 0), (viewer_user, 60_000)):
            assert RomUserSchema.for_user(user.id, rom).play_time_ms == total

    def test_totals_are_batched_for_one_user(
        self, admin_user: User, played: dict[str, Rom]
    ):
        ids = [rom.id for rom in played.values()]

        assert db_play_session_handler.get_total_play_times(admin_user.id, ids) == {
            played["short"].id: 5_000,
            played["long"].id: 7_000,
        }
        assert db_play_session_handler.get_total_play_times(admin_user.id, []) == {}

    @pytest.mark.parametrize(
        ("order_dir", "expected"),
        [
            ("desc", ["Sonic (USA)", "Tails (USA)", "Knuckles (USA)"]),
            ("asc", ["Tails (USA)", "Sonic (USA)", "Knuckles (USA)"]),
        ],
    )
    def test_group_sorts_by_the_total_of_its_versions(
        self,
        admin_user: User,
        platform: Platform,
        order_dir: str,
        expected: list[str],
    ):
        # Neither Sonic was played as long as Tails, but together they were.
        sonic_us = _make_rom(platform, "Sonic", region="USA", igdb_id=100)
        sonic_jp = _make_rom(platform, "Sonic", region="Japan", igdb_id=100)
        tails = _make_rom(platform, "Tails", region="USA", igdb_id=200)
        _make_rom(platform, "Knuckles", region="USA", igdb_id=300)
        _make_rom(platform, "Knuckles", region="Japan", igdb_id=300)
        for rom, duration_ms in ((sonic_us, 3_000), (sonic_jp, 4_000), (tails, 5_000)):
            db_rom_handler.add_rom_user(rom.id, admin_user.id)
            make_play_session(rom, admin_user, duration_ms)

        assert (
            _grouped_names(admin_user, platform, order_dir, "play_time_ms") == expected
        )

    def test_a_filtered_out_version_still_counts_toward_the_group(
        self, admin_user: User, viewer_user: User, platform: Platform
    ):
        sonic_us = _make_rom(platform, "Sonic", region="USA", igdb_id=100)
        sonic_jp = _make_rom(platform, "Sonic", region="Japan", igdb_id=100)
        tails = _make_rom(platform, "Tails", region="USA", igdb_id=200)
        for rom, now_playing, duration_ms in (
            (sonic_us, True, 1_000),
            (sonic_jp, False, 9_000),
            (tails, True, 5_000),
        ):
            _set_rom_user_fields(rom, admin_user, {"now_playing": now_playing})
            make_play_session(rom, admin_user, duration_ms)
        # Another user's sessions don't count toward the caller's total.
        db_rom_handler.add_rom_user(tails.id, viewer_user.id)
        make_play_session(tails, viewer_user, 60_000)

        assert _ordered_names(
            admin_user,
            "play_time_ms",
            "desc",
            attr="fs_name_no_ext",
            platform_ids=[platform.id],
            group_by_meta_id=True,
            statuses=["now_playing"],
        ) == ["Sonic (USA)", "Tails (USA)"]

    def test_siblings_carry_the_callers_playtime(
        self, admin_user: User, viewer_user: User, platform: Platform
    ):
        sonic_us = _make_rom(platform, "Sonic", region="USA", igdb_id=100)
        sonic_jp = _make_rom(platform, "Sonic", region="Japan", igdb_id=100)
        db_rom_handler.add_rom_user(sonic_jp.id, admin_user.id)
        make_play_session(sonic_jp, admin_user, 4_000)

        for user, expected in ((admin_user, 4_000), (viewer_user, 0)):
            with sync_session.begin() as session:
                buckets = db_rom_handler.get_siblings_for_roms(
                    [sonic_us.id], user_id=user.id, session=session
                )
                assert [play_time for *_, play_time in buckets[sonic_us.id]] == [
                    expected
                ]

    def test_a_version_the_caller_may_not_see_is_never_counted(
        self, admin_user: User, platform: Platform
    ):
        sonic = _make_rom(platform, "Sonic", region="USA", igdb_id=100)
        blocked = _make_rom(platform, "Sonic", region="Japan", igdb_id=100)
        tails = _make_rom(platform, "Tails", region="USA", igdb_id=200)
        for rom, duration_ms in ((sonic, 1_000), (blocked, 9_000), (tails, 5_000)):
            db_rom_handler.add_rom_user(rom.id, admin_user.id)
            make_play_session(rom, admin_user, duration_ms)
        visibility = RomVisibilityFilter(hidden_rom_ids=frozenset({blocked.id}))

        assert _ordered_names(
            admin_user,
            "play_time_ms",
            "desc",
            attr="fs_name_no_ext",
            platform_ids=[platform.id],
            group_by_meta_id=True,
            visibility=visibility,
        ) == ["Tails (USA)", "Sonic (USA)"]
        assert db_rom_handler.get_group_play_times(
            [sonic.id], admin_user.id, visibility=visibility
        ) == {sonic.id: 1_000}

    def test_a_version_the_caller_hid_still_counts(
        self, admin_user: User, platform: Platform
    ):
        sonic = _make_rom(platform, "Sonic", region="USA", igdb_id=100)
        hidden = _make_rom(platform, "Sonic", region="Japan", igdb_id=100)
        for rom, duration_ms in ((sonic, 1_000), (hidden, 9_000)):
            db_rom_handler.add_rom_user(rom.id, admin_user.id)
            make_play_session(rom, admin_user, duration_ms)
        rom_user = db_rom_handler.get_rom_user(rom_id=hidden.id, user_id=admin_user.id)
        assert rom_user is not None
        db_rom_handler.update_rom_user(rom_user.id, {"hidden": True})

        assert db_rom_handler.get_group_play_times(
            [sonic.id], admin_user.id, visibility=UNRESTRICTED
        ) == {sonic.id: 10_000}
