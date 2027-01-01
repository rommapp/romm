"""`get_gallery_index` lists `get_rom_id_index`'s ids, each letter at its first tile."""

from typing import Any
from unittest import mock

import pytest
from tests.conftest import engine
from tests.factories import make_rom

from handler.auth.rom_visibility import UNRESTRICTED
from handler.cache import gallery_cache
from handler.database import db_rom_handler
from handler.database.roms.rom_filters import RomFilterParams
from handler.database.roms_handler import (
    _char_index_cache_key,
    _filter_values_cache_version,
    _rom_id_index_cache_key,
    _store_versioned_cache,
    _store_versioned_id_list,
)
from models.platform import Platform
from models.rom import Rom
from models.user import User

POSTGRESQL = engine.dialect.name == "postgresql"

# Digits, punctuation, accents and mixed case are where letter runs could split.
NAMES = [
    "1942",
    "007 Racing",
    "'Allo",
    "Alpha",
    "alpine",
    "Ecco",
    "Éclair",
    "Elite",
    "Zelda",
    "Zork",
]


def _first_tiles(firsts: list[str]) -> dict[str, int]:
    """Return each letter's first position. MariaDB counts "é" as a plain "e"."""
    if not POSTGRESQL:
        firsts = ["e" if letter == "é" else letter for letter in firsts]
    return {letter: firsts.index(letter) for letter in firsts}


def _queries(
    filters: RomFilterParams,
    *,
    order_by: str = "name",
    order_dir: str = "asc",
    user_id: int | None = None,
) -> tuple[Any, Any, dict[str, Any]]:
    """Return the filtered and unfiltered gallery queries and their arguments."""
    unfiltered, sort_key = db_rom_handler.get_roms_query(
        user_id=user_id,
        order_by=order_by,
        order_dir=order_dir,
        search_term=filters.search_term,
    )
    filter_kwargs: dict[str, Any] = {
        "sort_key": sort_key,
        "order_by": order_by,
        "order_dir": order_dir,
        "user_id": user_id,
        "visibility": UNRESTRICTED,
    }
    query = db_rom_handler.filter_roms(
        query=unfiltered, filters=filters, include_related=False, **filter_kwargs
    )
    return query, unfiltered, filter_kwargs


def _index(
    filters: RomFilterParams,
    *,
    with_ids: bool = True,
    cache_key: str | None = None,
    **kwargs: Any,
) -> tuple[list[int], list[tuple[str, int]]]:
    query, unfiltered, filter_kwargs = _queries(filters, **kwargs)
    return db_rom_handler.get_gallery_index(
        query,
        unfiltered,
        filters,
        with_ids=with_ids,
        cache_key=cache_key,
        **filter_kwargs,
    )


def _id_reader(filters: RomFilterParams, **kwargs: Any) -> list[int]:
    query, _, _ = _queries(filters, **kwargs)
    return db_rom_handler.get_rom_id_index(query=query)


@pytest.fixture
def library(platform: Platform, admin_user: User) -> User:
    """Ten games, two of them with a second version; one version hidden, one picked."""
    roms = [
        make_rom(platform, f"{name} (USA)", name=name, igdb_id=position + 1)
        for position, name in enumerate(NAMES)
    ]
    hidden = make_rom(platform, "Alpha (Japan)", name="Alpha", igdb_id=4)
    picked = make_rom(platform, "Zork (Japan)", name="Zork II", igdb_id=10)
    for rom, change in (
        (hidden, {"hidden": True}),
        (picked, {"is_main_sibling": True}),
        (roms[7], {"hidden": True}),
    ):
        rom_user = db_rom_handler.add_rom_user(rom.id, admin_user.id)
        db_rom_handler.update_rom_user(rom_user.id, change)
    return admin_user


@pytest.mark.parametrize("order_dir", ["asc", "desc"])
@pytest.mark.parametrize("grouped", [True, False])
def test_one_statement_matches_the_id_reader(
    library: User, order_dir: str, grouped: bool
) -> None:
    filters = RomFilterParams(group_by_meta_id=grouped)

    ids, letters = _index(filters, order_dir=order_dir, user_id=library.id)

    assert ids == _id_reader(filters, order_dir=order_dir, user_id=library.id)
    # One game is hidden in every version. Without grouping, the visible
    # second version makes up the count.
    assert len(ids) == (len(NAMES) - 1 if grouped else len(NAMES))
    # PostgreSQL's collation can sort a run of one letter inside another's, so
    # counting rows per letter would not find its first tile.
    keys = {
        rom.id: str(rom.name_sort_key) for rom in db_rom_handler.get_roms_by_ids(ids)
    }
    assert dict(letters) == _first_tiles([keys[rom_id][0] for rom_id in ids])


@pytest.mark.parametrize("grouped", [True, False])
def test_letters_alone_match_the_full_index(library: User, grouped: bool) -> None:
    filters = RomFilterParams(group_by_meta_id=grouped)

    ids, letters = _index(filters, user_id=library.id, with_ids=False)

    assert ids == []
    assert letters == _index(filters, user_id=library.id)[1]


@pytest.mark.parametrize("order_dir", ["asc", "desc"])
@pytest.mark.parametrize(
    "names",
    [("Ecco", "Éclair", "Eden", "Fox"), ("Éa", "Eb", "Fox")],
    ids=["accent-between", "accent-first"],
)
def test_each_letter_starts_at_its_first_tile(
    platform: Platform, order_dir: str, names: tuple[str, ...]
) -> None:
    roms = [
        make_rom(platform, name, igdb_id=position + 1)
        for position, name in enumerate(names)
    ]
    by_id = {rom.id: str(rom.name)[0].lower() for rom in roms}

    ids, letters = _index(RomFilterParams(group_by_meta_id=True), order_dir=order_dir)

    assert dict(letters) == _first_tiles([by_id[rom_id] for rom_id in ids])


def test_another_lexical_sort_indexes_its_own_column(platform: Platform) -> None:
    for position, (name, stem) in enumerate((("Alpha", "b_game"), ("Zeta", "a_game"))):
        make_rom(platform, name, fs_stem=stem, igdb_id=position + 1)

    _, letters = _index(RomFilterParams(), order_by="fs_name")

    assert letters == [("a", 0), ("b", 1)]


def test_a_sort_without_groups_has_no_letters(rom: Rom) -> None:
    filters = RomFilterParams(group_by_meta_id=True)

    ids, letters = _index(filters, order_by="id")

    assert ids == [rom.id]
    assert letters == []


def test_search_relevance_has_no_letters(platform: Platform) -> None:
    make_rom(platform, "Zelda")
    filters = RomFilterParams(search_term="zelda")

    _, letters = _index(filters, order_by="")

    assert letters == []


def test_a_full_cache_hit_builds_no_statement(rom: Rom) -> None:
    version = _filter_values_cache_version()
    _store_versioned_id_list(_rom_id_index_cache_key("hit", version), version, [7])
    _store_versioned_cache(_char_index_cache_key("hit", version), version, [("q", 0)])

    with mock.patch.object(db_rom_handler, "_gallery_index_rows") as rows:
        ids, letters = _index(RomFilterParams(group_by_meta_id=True), cache_key="hit")

    rows.assert_not_called()
    assert ids == [7]
    assert dict(letters) == {"q": 0}


def test_cached_letters_alone_read_no_id_list(rom: Rom) -> None:
    version = _filter_values_cache_version()
    _store_versioned_cache(
        _char_index_cache_key("letters", version), version, [("q", 0)]
    )

    with mock.patch.object(gallery_cache, "get_ids") as get_ids:
        ids, letters = _index(RomFilterParams(), cache_key="letters", with_ids=False)

    get_ids.assert_not_called()
    assert ids == []
    assert dict(letters) == {"q": 0}


def test_cached_letters_without_their_id_list_are_rebuilt(rom: Rom) -> None:
    version = _filter_values_cache_version()
    _store_versioned_cache(
        _char_index_cache_key("orphan", version), version, [("q", 0)]
    )

    ids, letters = _index(RomFilterParams(), cache_key="orphan")

    assert ids == [rom.id]
    assert letters == [("t", 0)]


@pytest.mark.parametrize("grouped", [True, False])
def test_only_the_ranked_read_filters_again(rom: Rom, grouped: bool) -> None:
    filters = RomFilterParams(group_by_meta_id=grouped)
    query, unfiltered, filter_kwargs = _queries(filters)

    with mock.patch.object(
        db_rom_handler, "filter_roms", wraps=db_rom_handler.filter_roms
    ) as filter_roms:
        ids, _ = db_rom_handler.get_gallery_index(
            query, unfiltered, filters, **filter_kwargs
        )

    assert ids == [rom.id]
    assert filter_roms.call_count == (1 if POSTGRESQL and grouped else 0)


def test_letters_follow_a_cached_id_list(platform: Platform) -> None:
    """Pages read the cached list, so the letters have to index it."""
    first, second = (
        make_rom(platform, name, igdb_id=position + 1)
        for position, name in enumerate(("Alpha", "Beta"))
    )
    version = _filter_values_cache_version()
    _store_versioned_id_list(
        _rom_id_index_cache_key("follow", version), version, [second.id, first.id]
    )

    ids, letters = _index(RomFilterParams(group_by_meta_id=True), cache_key="follow")

    assert ids == [second.id, first.id]
    assert letters == [("b", 0), ("a", 1)]


def test_identical_copies_group_under_the_lowest_id(platform: Platform) -> None:
    copies = [
        make_rom(platform, "Ecco", fs_path=f"{platform.slug}/roms/{folder}", igdb_id=1)
        for folder in ("a", "b")
    ]

    ids = _id_reader(RomFilterParams(group_by_meta_id=True))

    assert ids == [min(rom.id for rom in copies)]
