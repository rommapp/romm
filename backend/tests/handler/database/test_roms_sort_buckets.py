"""`get_gallery_index` groups the sorts that have no first letter."""

from datetime import UTC, datetime
from typing import Any

import pytest
from tests.factories import make_platform, make_rom

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_rom_handler
from handler.database.rom_filters import RomFilterParams
from models.platform import Platform
from models.user import User


def _index(
    order_by: str,
    *,
    order_dir: str = "asc",
    grouped: bool = False,
    user_id: int | None = None,
    with_ids: bool = True,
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
    return db_rom_handler.get_gallery_index(
        query, unfiltered, filters, with_ids=with_ids, **kwargs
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

    assert dict(groups) == {"90+": 0, "60–69": 1, "Unknown": 3}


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


def test_an_unknown_sort_falls_back_to_letters(platform: Platform) -> None:
    make_rom(platform, "Alpha")

    _, groups = _index("not_a_column")

    assert groups == [("a", 0)]
