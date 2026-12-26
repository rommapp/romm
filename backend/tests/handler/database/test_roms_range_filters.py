"""Filtering by release year, average rating, file size and game mode."""

from datetime import UTC, datetime
from typing import Any

import pytest
from tests.factories import make_rom

from handler.database import db_collection_handler, db_rom_handler
from handler.database.roms.rom_filters import MAX_FILE_SIZE_BYTES, RomFilterParams
from models.collection import SmartCollection
from models.platform import Platform
from models.user import User

COOP = "Co-operative"
SPLIT = "Split screen"
SINGLE = "Single player"


def _ms(
    year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0
) -> int:
    moment = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    return int(moment.timestamp() * 1000)


def _names(**kwargs: Any) -> set[str]:
    return {rom.name or "" for rom in db_rom_handler.get_roms_scalar(**kwargs)}


@pytest.fixture
def library(platform: Platform) -> None:
    """Games either side of the 1990s, and one with no metadata at all."""
    games: dict[str, dict[str, Any]] = {
        # Only a gamelist date can fall before 1970.
        "sixties": {
            "gamelist_metadata": {"first_release_date": "19691231T235959"},
        },
        "eighties": {
            "manual_metadata": {
                "first_release_date": _ms(1989, 12, 31, 23, 59, 59),
                "game_modes": [SINGLE],
            },
            "igdb_metadata": {"total_rating": 50},
        },
        "first_of_90s": {
            "manual_metadata": {
                "first_release_date": _ms(1990, 1, 1),
                "game_modes": [COOP],
            },
            "igdb_metadata": {"total_rating": 79.5},
        },
        "last_of_90s": {
            "manual_metadata": {
                "first_release_date": _ms(1999, 12, 31, 23, 59, 59),
                "game_modes": [COOP, SPLIT],
            },
            "igdb_metadata": {"total_rating": 80},
        },
        "two_thousand": {
            "manual_metadata": {
                "first_release_date": _ms(2000, 1, 1),
                "game_modes": [SPLIT],
            },
            "igdb_metadata": {"total_rating": 90},
        },
        "unknown": {},
    }
    for position, (name, metadata) in enumerate(games.items()):
        make_rom(platform, name, igdb_id=position + 1, **metadata)


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        (
            {"release_year_min": 1990, "release_year_max": 1999},
            {"first_of_90s", "last_of_90s"},
        ),
        ({"release_year_min": 2000}, {"two_thousand"}),
        ({"release_year_max": 1989}, {"sixties", "eighties"}),
        ({"release_year_max": 1969}, {"sixties"}),
        (
            {"release_year_min": 1970},
            {"eighties", "first_of_90s", "last_of_90s", "two_thousand"},
        ),
        (
            {"release_year_min": 1},
            {"sixties", "eighties", "first_of_90s", "last_of_90s", "two_thousand"},
        ),
        ({"release_year_max": 9999, "release_year_min": 9999}, set()),
        ({"release_year_min": 2000, "release_year_max": 1990}, set()),
    ],
)
def test_release_year_range(
    library: None, bounds: dict[str, int], expected: set[str], grouped: bool
) -> None:
    assert _names(group_by_meta_id=grouped, **bounds) == expected


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        ({"average_rating_min": 80}, {"last_of_90s", "two_thousand"}),
        (
            {"average_rating_min": 79.5, "average_rating_max": 80},
            {"first_of_90s", "last_of_90s"},
        ),
        ({"average_rating_max": 50}, {"eighties"}),
        # A rom nobody rated has no rating, even against a minimum of zero.
        (
            {"average_rating_min": 0},
            {"eighties", "first_of_90s", "last_of_90s", "two_thousand"},
        ),
        ({"average_rating_min": 90, "average_rating_max": 50}, set()),
        # The scale ends at 100, so that bound is allowed and matches every rated rom.
        (
            {"average_rating_max": 100},
            {"eighties", "first_of_90s", "last_of_90s", "two_thousand"},
        ),
        ({"average_rating_min": 100}, set()),
    ],
)
def test_average_rating_range(
    library: None, bounds: dict[str, float], expected: set[str], grouped: bool
) -> None:
    assert _names(group_by_meta_id=grouped, **bounds) == expected


@pytest.fixture
def sized_library(platform: Platform) -> None:
    for name, size in {
        "no_files": 0,
        "tiny": 40_000,
        "cd": 700_000_000,
        "blu_ray": 45_000_000_000,
    }.items():
        make_rom(platform, name, fs_size_bytes=size)


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        ({"fs_size_bytes_max": 700_000_000}, {"tiny", "cd"}),
        ({"fs_size_bytes_min": 700_000_000}, {"cd", "blu_ray"}),
        (
            {"fs_size_bytes_min": 40_001, "fs_size_bytes_max": 44_999_999_999},
            {"cd"},
        ),
        # A game with no files has no size, even against a minimum of zero.
        ({"fs_size_bytes_min": 0}, {"tiny", "cd", "blu_ray"}),
        ({"fs_size_bytes_max": 0}, set()),
        ({"fs_size_bytes_min": 2, "fs_size_bytes_max": 1}, set()),
        ({"fs_size_bytes_max": MAX_FILE_SIZE_BYTES}, {"tiny", "cd", "blu_ray"}),
    ],
)
def test_file_size_range(
    sized_library: None, bounds: dict[str, int], expected: set[str], grouped: bool
) -> None:
    assert _names(group_by_meta_id=grouped, **bounds) == expected


def test_a_group_shows_the_version_that_fits(platform: Platform) -> None:
    """The size applies before grouping, so a smaller version stands in for its group."""
    make_rom(platform, "Game (USA)", igdb_id=1, fs_size_bytes=900)
    make_rom(platform, "Game (Japan)", igdb_id=1, fs_size_bytes=100)

    assert _names(group_by_meta_id=True, fs_size_bytes_max=500) == {"Game (Japan)"}


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize(
    ("logic", "expected"),
    [
        ("any", {"first_of_90s", "last_of_90s", "two_thousand"}),
        ("all", {"last_of_90s"}),
        # A rom with no modes is not marked with either of them.
        ("none", {"sixties", "eighties", "unknown"}),
    ],
)
def test_game_modes(
    library: None, logic: str, expected: set[str], grouped: bool
) -> None:
    names = _names(
        game_modes=[COOP, SPLIT], game_modes_logic=logic, group_by_meta_id=grouped
    )

    assert names == expected


@pytest.mark.parametrize("grouped", [True, False])
def test_ranges_narrow_a_search(library: None, grouped: bool) -> None:
    names = _names(
        search_term="eighties|first_of_90s|last_of_90s|two_thousand|unknown",
        release_year_min=1990,
        average_rating_max=80,
        group_by_meta_id=grouped,
    )

    assert names == {"first_of_90s", "last_of_90s"}


def test_the_filters_combine(library: None) -> None:
    names = _names(
        release_year_min=1990,
        release_year_max=1999,
        average_rating_min=80,
        game_modes=[COOP],
    )

    assert names == {"last_of_90s"}


@pytest.mark.parametrize(
    "criteria",
    [
        {"release_year_min": 1990},
        {"release_year_max": 1999},
        {"average_rating_min": 80},
        {"average_rating_max": 80},
        {"fs_size_bytes_min": 0},
        {"fs_size_bytes_max": 1},
        {"game_modes": [COOP]},
    ],
)
def test_each_filter_narrows_the_result(criteria: dict[str, Any]) -> None:
    """If `has_filters` missed a filter, its results would be cached as the full list."""
    assert RomFilterParams(**criteria).has_filters()


def test_a_smart_collection_saves_the_filters(library: None, admin_user: User) -> None:
    smart_collection = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Co-op 90s",
            description="",
            user_id=admin_user.id,
            is_public=False,
            filter_criteria={
                "release_year_min": 1990,
                "release_year_max": 1999,
                "average_rating_min": 80,
                # A single saved value reads as a list of one.
                "game_modes": COOP,
            },
        )
    )

    names = _names(smart_collection_id=smart_collection.id, user_id=admin_user.id)

    assert names == {"last_of_90s"}


def test_a_smart_collection_saves_the_size_range(
    sized_library: None, admin_user: User
) -> None:
    smart_collection = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Fits on a CD",
            description="",
            user_id=admin_user.id,
            is_public=False,
            filter_criteria={"fs_size_bytes_max": 700_000_000},
        )
    )

    refreshed = db_collection_handler.refresh_smart_collection(smart_collection.id)

    assert refreshed is not None
    assert len(refreshed.rom_ids) == 2
    names = _names(smart_collection_id=smart_collection.id, user_id=admin_user.id)
    assert names == {"tiny", "cd"}
