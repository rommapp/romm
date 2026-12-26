"""`get_gallery_index` groups the sorts that have no first letter."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from tests.factories import make_platform, make_play_session, make_rom

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_rom_handler
from handler.database.base_handler import sync_session
from handler.database.roms.rom_filters import RomFilterParams
from models.platform import Platform
from models.user import User


def _index(
    order_by: str,
    *,
    order_dir: str = "asc",
    grouped: bool = False,
    user_id: int | None = None,
    with_ids: bool = True,
    utc_offset_minutes: int = 0,
    cache_key: str | None = None,
    session: Session | None = None,
) -> tuple[list[int], list[tuple[str, int]]]:
    filters = RomFilterParams(group_by_meta_id=grouped)
    unfiltered, sort_key = db_rom_handler.get_roms_query(
        user_id=user_id, order_by=order_by, order_dir=order_dir
    )
    kwargs: dict[str, Any] = {
        "sort_key": sort_key,
        "order_by": order_by,
        "order_dir": order_dir,
        "user_id": user_id,
        "visibility": UNRESTRICTED,
    }
    query = db_rom_handler.filter_roms(
        query=unfiltered, filters=filters, include_related=False, **kwargs
    )
    if session is not None:
        kwargs["session"] = session
    return db_rom_handler.get_gallery_index(
        query,
        unfiltered,
        filters,
        with_ids=with_ids,
        utc_offset_minutes=utc_offset_minutes,
        cache_key=cache_key,
        **kwargs,
    )


def _ms(year: int) -> int:
    return int(datetime(year, 1, 1, tzinfo=UTC).timestamp() * 1000)


@pytest.fixture
def library(platform: Platform, admin_user: User) -> User:
    """Four games spread over sizes, years, ratings and lengths, one with none."""
    mb = 1024 * 1024
    games: tuple[tuple[str, int, int | None, int | None], ...] = (
        ("old", mb, 1975, 90),
        ("mid", 50 * mb, 1992, 61),
        ("big", 9000 * mb, 1992, 65),
        ("bare", 50 * mb, None, None),
    )
    for position, (name, size, year, rating) in enumerate(games):
        rom = make_rom(
            platform,
            name,
            igdb_id=position + 1,
            fs_size_bytes=size,
            manual_metadata={"first_release_date": _ms(year)} if year else {},
            igdb_metadata={"total_rating": rating} if rating else {},
        )
        if year:
            rom_user = db_rom_handler.add_rom_user(rom.id, admin_user.id)
            db_rom_handler.update_rom_user(
                rom_user.id,
                {
                    "rating": position * 2,
                    "last_played": datetime(2020 + position, 6, 1, tzinfo=UTC),
                },
            )
            # Half an hour, then 10 and 20 hours.
            make_play_session(rom, admin_user, (position * 20 or 1) * 1_800_000)
    return admin_user


SORTS = [
    "platform_id",
    "fs_size_bytes",
    "created_at",
    "updated_at",
    "first_release_date",
    "average_rating",
    "hltb_main_story",
    "last_played",
    "rating",
    "difficulty",
    "play_time_ms",
]


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize("order_dir", ["asc", "desc"])
@pytest.mark.parametrize("order_by", SORTS)
def test_counting_matches_reading_every_tile(
    library: User, order_by: str, order_dir: str, grouped: bool
) -> None:
    kwargs: dict[str, Any] = {
        "order_dir": order_dir,
        "grouped": grouped,
        "user_id": library.id,
    }

    ids, from_tiles = _index(order_by, **kwargs)
    _, from_counts = _index(order_by, with_ids=False, **kwargs)

    assert from_counts == from_tiles
    assert len(ids) == 4
    assert min(start for _, start in from_tiles) == 0


@pytest.mark.parametrize(
    ("order_by", "expected"),
    [
        ("fs_size_bytes", {"<10 MB": 0, "10–100 MB": 1, "4 GB+": 3}),
        ("first_release_date", {"1975": 0, "1992": 1, "Unknown": 3}),
        ("hltb_main_story", {"Unknown": 0}),
        ("last_played", {"2020": 0, "2021": 1, "2022": 2, "Unknown": 3}),
        # The first game's rating of 0 counts as unset.
        ("rating", {"2": 0, "4": 1, "Unknown": 2}),
        ("difficulty", {"Unknown": 0}),
        ("play_time_ms", {"<1 h": 0, "5–20 h": 1, "20–50 h": 2, "Unknown": 3}),
    ],
)
def test_each_sort_names_its_groups(
    library: User, order_by: str, expected: dict[str, int]
) -> None:
    _, groups = _index(order_by, user_id=library.id)

    assert dict(groups) == expected


@pytest.mark.parametrize("with_ids", [True, False])
def test_release_years_split_at_midnight_utc(
    platform: Platform, with_ids: bool
) -> None:
    for position, milliseconds in enumerate((_ms(1992) - 1000, _ms(1992))):
        make_rom(
            platform,
            f"game {position}",
            igdb_id=position + 1,
            manual_metadata={"first_release_date": milliseconds},
        )

    _, groups = _index("first_release_date", with_ids=with_ids)

    assert dict(groups) == {"1991": 0, "1992": 1}


@pytest.mark.parametrize("with_ids", [True, False])
@pytest.mark.parametrize("year", [1962, 1970])
def test_early_release_years_split_at_midnight_utc(
    platform: Platform, with_ids: bool, year: int
) -> None:
    # Only gamelist dates can fall before 1970.
    for position, date in enumerate((f"{year - 1}1231T235959", f"{year}0101T000000")):
        make_rom(
            platform,
            f"game {position}",
            igdb_id=position + 1,
            gamelist_metadata={"first_release_date": date},
        )

    _, groups = _index("first_release_date", with_ids=with_ids)

    assert dict(groups) == {str(year - 1): 0, str(year): 1}


def test_ratings_group_in_tens(library: User) -> None:
    _, groups = _index("average_rating", order_dir="desc")

    assert groups == [("90+", 0), ("60–70", 1), ("Unknown", 3)]


@pytest.mark.parametrize("with_ids", [True, False])
def test_groups_follow_a_descending_sort(library: User, with_ids: bool) -> None:
    _, groups = _index("first_release_date", order_dir="desc", with_ids=with_ids)

    assert groups == [("1992", 0), ("1975", 2), ("Unknown", 3)]


@pytest.mark.parametrize("with_ids", [True, False])
def test_timestamp_years_split_at_midnight_utc(
    platform: Platform, with_ids: bool
) -> None:
    for position, moment in enumerate(
        (datetime(2025, 12, 31, 23, tzinfo=UTC), datetime(2026, 1, 1, 3, tzinfo=UTC))
    ):
        make_rom(platform, f"game {position}", created_at=moment)

    with sync_session.begin() as session:
        # PostgreSQL reads a timestamptz in the session's zone, five hours behind
        # here. MariaDB returns the clock time RomM wrote, so its zone stays.
        postgresql = session.get_bind().dialect.name == "postgresql"
        if postgresql:
            session.execute(text("SET LOCAL TIME ZONE '-05:00'"))
        _, groups = _index("created_at", with_ids=with_ids, session=session)

    assert groups == [("2025", 0), ("2026", 1)]


def _new_year_eve_and_day(platform: Platform) -> None:
    for position, moment in enumerate(
        (datetime(2025, 12, 31, 23, tzinfo=UTC), datetime(2026, 1, 1, 3, tzinfo=UTC))
    ):
        make_rom(platform, f"game {position}", created_at=moment)


@pytest.mark.parametrize(
    ("utc_offset_minutes", "expected"),
    [(-300, [("2025", 0)]), (120, [("2026", 0)]), (0, [("2025", 0), ("2026", 1)])],
)
@pytest.mark.parametrize("with_ids", [True, False])
def test_timestamp_years_follow_the_callers_offset(
    platform: Platform,
    with_ids: bool,
    utc_offset_minutes: int,
    expected: list[tuple[str, int]],
) -> None:
    _new_year_eve_and_day(platform)

    with sync_session.begin() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SET LOCAL TIME ZONE '-05:00'"))
        _, groups = _index(
            "created_at",
            with_ids=with_ids,
            utc_offset_minutes=utc_offset_minutes,
            session=session,
        )

    assert groups == expected


def test_release_years_ignore_the_callers_offset(platform: Platform) -> None:
    make_rom(platform, "game", manual_metadata={"first_release_date": _ms(1992)})

    _, groups = _index("first_release_date", utc_offset_minutes=-300)

    assert groups == [("1992", 0)]


def test_cached_groups_are_kept_per_offset(platform: Platform) -> None:
    _new_year_eve_and_day(platform)
    cache_key = f"sort-buckets-{uuid4()}"

    new_york = _index("created_at", utc_offset_minutes=-300, cache_key=cache_key)
    paris = _index("created_at", utc_offset_minutes=120, cache_key=cache_key)
    new_york_again = _index("created_at", utc_offset_minutes=-300, cache_key=cache_key)

    # The second New York read comes from the cache, as JSON lists.
    assert dict(new_york[1]) == dict(new_york_again[1]) == {"2025": 0}
    assert dict(paris[1]) == {"2026": 0}


@pytest.mark.parametrize("order_dir", ["asc", "desc"])
@pytest.mark.parametrize("with_ids", [True, False])
def test_grouped_siblings_take_their_group_value(
    platform: Platform, admin_user: User, order_dir: str, with_ids: bool
) -> None:
    # The first two share a game, so they show as one tile.
    for name, igdb_id, year in (
        ("Alpha (USA)", 1, 2019),
        ("Alpha (Europe)", 1, 2023),
        ("Beta", 2, 2021),
    ):
        rom = make_rom(platform, name, igdb_id=igdb_id)
        rom_user = db_rom_handler.add_rom_user(rom.id, admin_user.id)
        db_rom_handler.update_rom_user(
            rom_user.id, {"last_played": datetime(year, 6, 1, tzinfo=UTC)}
        )

    _, groups = _index(
        "last_played",
        order_dir=order_dir,
        grouped=True,
        user_id=admin_user.id,
        with_ids=with_ids,
    )

    expected = [("2019", 0), ("2021", 1)]
    if order_dir == "desc":
        expected = [("2023", 0), ("2021", 1)]
    assert groups == expected


@pytest.mark.parametrize("with_ids", [True, False])
def test_platforms_group_by_display_name(with_ids: bool) -> None:
    first = make_platform("first_slug", name="Zebra")
    second = make_platform("second_slug", name="Alpha", custom_name="Beta")
    make_rom(first, "one")
    make_rom(second, "two")
    make_rom(second, "three")

    _, groups = _index("platform_id", with_ids=with_ids)

    # Platforms keep their ID order, which the gallery's index serves.
    assert dict(groups) == {"Zebra": 0, "Beta": 1}


@pytest.mark.parametrize("with_ids", [True, False])
def test_platforms_sharing_a_name_keep_their_own_groups(with_ids: bool) -> None:
    first = make_platform("psx", name="PlayStation")
    middle = make_platform("nes", name="NES")
    last = make_platform("ps1", name="PlayStation")
    make_rom(first, "one")
    make_rom(middle, "two")
    make_rom(last, "three")

    _, groups = _index("platform_id", with_ids=with_ids)

    assert groups == [
        ("PlayStation (psx)", 0),
        ("NES", 1),
        ("PlayStation (ps1)", 2),
    ]


def test_an_unknown_sort_falls_back_to_letters(platform: Platform) -> None:
    make_rom(platform, "Alpha")

    _, groups = _index("not_a_column")

    assert groups == [("a", 0)]
