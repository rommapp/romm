"""Ranking only grouped ROMs must pick and order the same tiles as a window over every ROM."""

from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select, true
from tests.factories import make_platform, make_rom

from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database import db_rom_handler
from handler.database.base_handler import sync_session
from handler.database.rom_filters import RomFilterParams
from models.platform import Platform
from models.rom import Rom, RomUserStatus
from models.user import User

AGGREGATED_SORTS = {"last_played", "rating"}


def _rom(platform: Platform, name: str, region: str, igdb_id: int | None) -> Rom:
    stem = f"{name} ({region})"
    return make_rom(
        platform,
        name,
        fs_stem=stem,
        fs_name_no_tags=name,
        igdb_id=igdb_id,
        regions=[region.split(")")[0]],
    )


def _set(rom: Rom, user: User, **fields: Any) -> None:
    rom_user = db_rom_handler.add_rom_user(rom_id=rom.id, user_id=user.id)
    db_rom_handler.update_rom_user(rom_user.id, fields)


def _at(year: int) -> datetime:
    return datetime(year, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def library(admin_user: User, platform: Platform) -> dict[str, Any]:
    """Groups and lone ROMs on two platforms, with per-user state on both."""
    other = make_platform("snes")
    roms = {
        "sonic_usa": _rom(platform, "Sonic", "USA", 100),
        "sonic_jpn": _rom(platform, "Sonic", "Japan", 100),
        "sonic_beta": _rom(platform, "Sonic", "Europe) (Beta", 100),
        "tails_usa": _rom(platform, "Tails", "USA", 200),
        "tails_jpn": _rom(platform, "Tails", "Japan", 200),
        "knuckles_usa": _rom(platform, "Knuckles", "USA", 300),
        "knuckles_jpn": _rom(platform, "Knuckles", "Japan", 300),
        "knuckles_eur": _rom(platform, "Knuckles", "Europe", 300),
        "amy": _rom(platform, "Amy", "USA", None),
        "shadow": _rom(platform, "Shadow", "USA", None),
        "rouge": _rom(platform, "Rouge", "Japan", None),
        "cream": _rom(platform, "Cream", "Europe", None),
        "mario_usa": _rom(other, "Mario", "USA", 400),
        "mario_jpn": _rom(other, "Mario", "Japan", 400),
        "luigi": _rom(other, "Luigi", "USA", None),
    }
    _set(roms["sonic_usa"], admin_user, hidden=True, last_played=_at(2026))
    _set(roms["sonic_jpn"], admin_user, last_played=_at(2025), rating=8)
    _set(roms["tails_jpn"], admin_user, now_playing=True, rating=0)
    _set(roms["tails_usa"], admin_user, last_played=_at(2024), rating=3)
    _set(roms["knuckles_eur"], admin_user, last_played=_at(2027), rating=9)
    _set(roms["amy"], admin_user, last_played=_at(2023), rating=5)
    _set(roms["shadow"], admin_user, rating=0)
    _set(roms["rouge"], admin_user, hidden=True, rating=10)
    _set(roms["cream"], admin_user, status=RomUserStatus.FINISHED)
    _set(roms["mario_jpn"], admin_user, is_main_sibling=True, rating=7)
    _set(roms["luigi"], admin_user, now_playing=True, last_played=_at(2022))
    return {"roms": roms, "platform": platform, "other": other}


def _grouped_ids(
    user: User,
    order_by: str,
    order_dir: str,
    filters: RomFilterParams,
    visibility: RomVisibilityFilter,
) -> list[int]:
    query, _ = db_rom_handler.get_roms_query(
        order_by=order_by, order_dir=order_dir, user_id=user.id
    )
    grouped = db_rom_handler.filter_roms(
        query=query,
        filters=filters.model_copy(update={"group_by_meta_id": True}),
        order_by=order_by,
        order_dir=order_dir,
        user_id=user.id,
        visibility=visibility,
    )
    return db_rom_handler.get_rom_id_index(query=grouped)


def _reference_ids(
    user: User,
    order_by: str,
    order_dir: str,
    filters: RomFilterParams,
    visibility: RomVisibilityFilter,
) -> list[int]:
    """Number every row, groups of one included, and order the representatives."""
    query, sort_key = db_rom_handler.get_roms_query(
        order_by=order_by, order_dir=order_dir, user_id=user.id
    )
    # Hidden rows are already gone, which leaves the same representatives as
    # ranking visible versions first.
    rows = db_rom_handler.filter_roms(
        query=query,
        filters=filters,
        order_by=order_by,
        order_dir=order_dir,
        user_id=user.id,
        visibility=visibility,
    )
    aggregate = order_by in AGGREGATED_SORTS
    window = db_rom_handler._sibling_window(
        rows,
        sort_key=sort_key,
        order_dir=order_dir,
        user_id=user.id,
        rom_user_visible=true(),
        aggregate=aggregate,
    )
    columns = [window.c.id]
    if aggregate:
        columns.append(window.c.group_sort_value)
    with sync_session.begin() as session:
        representatives = session.execute(
            select(*columns).where(window.c.row_num == 1)
        ).all()

    if not aggregate:
        # The grouped query keeps the ungrouped ORDER BY.
        keep = {row.id for row in representatives}
        return [
            rom_id
            for rom_id in db_rom_handler.get_rom_id_index(query=rows)
            if rom_id in keep
        ]

    descending = order_dir == "desc"
    valued = sorted(
        (
            (row.group_sort_value, row.id)
            for row in representatives
            if row.group_sort_value is not None
        ),
        reverse=descending,
    )
    unset = sorted(
        (row.id for row in representatives if row.group_sort_value is None),
        reverse=descending,
    )
    return [rom_id for _, rom_id in valued] + unset


FILTER_CASES = {
    "library": lambda lib: RomFilterParams(),
    "one platform": lambda lib: RomFilterParams(platform_ids=[lib["platform"].id]),
    "now playing": lambda lib: RomFilterParams(statuses=["now_playing"]),
    "hidden": lambda lib: RomFilterParams(statuses=["hidden"]),
    "fulltext search": lambda lib: RomFilterParams(search_term="usa"),
}

VISIBILITY_CASES = {
    "unrestricted": lambda lib: UNRESTRICTED,
    "admin-hidden": lambda lib: RomVisibilityFilter(
        hidden_rom_ids=frozenset(
            {lib["roms"]["knuckles_eur"].id, lib["roms"]["mario_jpn"].id}
        )
    ),
}


@pytest.mark.parametrize("visibility_case", VISIBILITY_CASES)
@pytest.mark.parametrize("filter_case", FILTER_CASES)
@pytest.mark.parametrize("order_dir", ["asc", "desc"])
@pytest.mark.parametrize("order_by", ["name", "status", "last_played", "rating"])
def test_grouped_ids_match_a_window_over_every_rom(
    admin_user: User,
    library: dict[str, Any],
    order_by: str,
    order_dir: str,
    filter_case: str,
    visibility_case: str,
) -> None:
    filters = FILTER_CASES[filter_case](library)
    visibility = VISIBILITY_CASES[visibility_case](library)

    expected = _reference_ids(admin_user, order_by, order_dir, filters, visibility)

    assert expected, "every case should leave at least one tile"
    assert (
        _grouped_ids(admin_user, order_by, order_dir, filters, visibility) == expected
    )


def test_lone_rom_with_an_unset_rating_sorts_with_the_unrated(
    admin_user: User, library: dict[str, Any]
) -> None:
    # Shadow's rating is the 0 default, which must fold into the NULL tail
    # even though no group aggregate covers it.
    roms = library["roms"]
    ids = _grouped_ids(
        admin_user,
        "rating",
        "desc",
        RomFilterParams(platform_ids=[library["platform"].id]),
        UNRESTRICTED,
    )
    rated = [roms[key].id for key in ("knuckles_usa", "sonic_jpn", "amy", "tails_usa")]

    assert ids[: len(rated)] == rated
    assert roms["shadow"].id in ids[len(rated) :]


def test_grouped_search_keeps_its_fulltext_index(
    admin_user: User, library: dict[str, Any]
) -> None:
    # MariaDB refuses a MATCH when an index hint leaves out the FULLTEXT index.
    filters = RomFilterParams(search_term="sonic")

    ids = _grouped_ids(admin_user, "name", "asc", filters, UNRESTRICTED)

    assert ids == [library["roms"]["sonic_jpn"].id]
