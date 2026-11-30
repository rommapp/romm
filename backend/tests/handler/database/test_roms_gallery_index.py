"""`get_gallery_index` lists `get_rom_id_index`'s ids, each letter at its first tile."""

import pytest
from tests.conftest import engine
from tests.factories import make_rom

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_rom_handler
from handler.database.rom_filters import RomFilterParams
from handler.database.roms_handler import (
    _char_index_redis_key,
    _filter_values_cache_version,
    _rom_id_index_redis_key,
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
    """Each letter's first position; MariaDB counts "é" as "e", labelled plain."""
    if not POSTGRESQL:
        firsts = ["e" if letter == "é" else letter for letter in firsts]
    return {letter: firsts.index(letter) for letter in firsts}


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
    unfiltered, sort_key = db_rom_handler.get_roms_query(
        user_id=library.id, order_dir=order_dir
    )
    query = db_rom_handler.filter_roms(
        query=unfiltered,
        filters=filters,
        sort_key=sort_key,
        order_dir=order_dir,
        user_id=library.id,
        include_related=False,
    )
    rows = db_rom_handler.gallery_index_rows(
        unfiltered,
        filters,
        sort_key=sort_key,
        order_dir=order_dir,
        visibility=UNRESTRICTED,
        user_id=library.id,
    )
    if not POSTGRESQL and not grouped:
        assert rows is None
        return
    assert rows is not None

    ids, letters = db_rom_handler.get_gallery_index(rows)

    assert ids == db_rom_handler.get_rom_id_index(query=query)
    # One game is hidden in every version. Without grouping, the visible
    # second version makes up the count.
    assert len(ids) == (len(NAMES) - 1 if grouped else len(NAMES))
    # PostgreSQL's collation can sort a run of one letter inside another's, so
    # counting rows per letter would not find its first tile.
    keys = {
        rom.id: str(rom.name_sort_key) for rom in db_rom_handler.get_roms_by_ids(ids)
    }
    assert dict(letters) == _first_tiles([keys[rom_id][0] for rom_id in ids])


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
    unfiltered, sort_key = db_rom_handler.get_roms_query(order_dir=order_dir)
    rows = db_rom_handler.gallery_index_rows(
        unfiltered,
        RomFilterParams(group_by_meta_id=True),
        sort_key=sort_key,
        order_dir=order_dir,
        visibility=UNRESTRICTED,
    )
    assert rows is not None

    ids, letters = db_rom_handler.get_gallery_index(rows)

    assert dict(letters) == _first_tiles([by_id[rom_id] for rom_id in ids])


def test_counted_letters_never_answer_for_first_tiles(rom: Rom) -> None:
    unfiltered, sort_key = db_rom_handler.get_roms_query()
    # Seed a counted index under the same key, at a position past the first tile.
    version = _filter_values_cache_version()
    counted_key = _char_index_redis_key("probe", version)
    _store_versioned_cache(counted_key, version, [["t", 41]])
    rows = db_rom_handler.gallery_index_rows(
        unfiltered,
        RomFilterParams(group_by_meta_id=True),
        sort_key=sort_key,
        order_dir="asc",
        visibility=UNRESTRICTED,
    )
    assert rows is not None

    _, letters = db_rom_handler.get_gallery_index(rows, cache_key="probe")

    assert [position for _, position in letters] == [0]
    counted = db_rom_handler.with_char_index(
        query=unfiltered, order_by_attr=sort_key.column, cache_key="probe"
    )
    assert dict(counted) == {"t": 41}


@pytest.mark.skipif(POSTGRESQL, reason="PostgreSQL reads them at once")
def test_mariadb_keeps_the_separate_readers_ungrouped(platform: Platform) -> None:
    unfiltered, sort_key = db_rom_handler.get_roms_query()

    rows = db_rom_handler.gallery_index_rows(
        unfiltered,
        RomFilterParams(),
        sort_key=sort_key,
        order_dir="asc",
        visibility=UNRESTRICTED,
    )

    assert rows is None


def test_another_sort_reads_the_lists_apart(rom: Rom) -> None:
    unfiltered, sort_key = db_rom_handler.get_roms_query(order_by="fs_size_bytes")

    rows = db_rom_handler.gallery_index_rows(
        unfiltered,
        RomFilterParams(group_by_meta_id=True),
        sort_key=sort_key,
        order_by="fs_size_bytes",
        order_dir="asc",
        visibility=UNRESTRICTED,
    )

    assert rows is None


def test_letters_follow_a_cached_id_list(platform: Platform) -> None:
    """Pages read the cached list, so the letters have to index it."""
    first, second = (
        make_rom(platform, name, igdb_id=position + 1)
        for position, name in enumerate(("Alpha", "Beta"))
    )
    version = _filter_values_cache_version()
    _store_versioned_id_list(
        _rom_id_index_redis_key("follow", version), version, [second.id, first.id]
    )
    unfiltered, sort_key = db_rom_handler.get_roms_query()
    rows = db_rom_handler.gallery_index_rows(
        unfiltered,
        RomFilterParams(group_by_meta_id=True),
        sort_key=sort_key,
        order_dir="asc",
        visibility=UNRESTRICTED,
    )
    assert rows is not None

    ids, letters = db_rom_handler.get_gallery_index(rows, cache_key="follow")

    assert ids == [second.id, first.id]
    assert letters == [("a", 1), ("b", 0)]


def test_identical_copies_group_under_the_lowest_id(platform: Platform) -> None:
    copies = [
        make_rom(platform, "Ecco", fs_path=f"{platform.slug}/roms/{folder}", igdb_id=1)
        for folder in ("a", "b")
    ]
    unfiltered, sort_key = db_rom_handler.get_roms_query()
    query = db_rom_handler.filter_roms(
        query=unfiltered,
        filters=RomFilterParams(group_by_meta_id=True),
        sort_key=sort_key,
        include_related=False,
    )

    assert db_rom_handler.get_rom_id_index(query=query) == [
        min(rom.id for rom in copies)
    ]
