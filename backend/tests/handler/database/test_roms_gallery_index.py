"""`get_gallery_index` has to answer exactly as the two single-list readers do."""

import pytest
from tests.conftest import engine
from tests.factories import make_rom

from handler.database import db_rom_handler
from handler.database.rom_filters import RomFilterParams
from handler.database.roms_handler import (
    _char_index_redis_key,
    _filter_values_cache_version,
    _store_versioned_cache,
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


@pytest.fixture
def library(platform: Platform, admin_user: User) -> User:
    """Ten games, two of them with a second version; one version hidden, one picked."""
    roms = [
        make_rom(platform, f"{name} (USA).zip", name=name, igdb_id=position + 1)
        for position, name in enumerate(NAMES)
    ]
    hidden = make_rom(platform, "Alpha (Japan).zip", name="Alpha", igdb_id=4)
    picked = make_rom(platform, "Zork (Japan).zip", name="Zork II", igdb_id=10)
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
def test_one_statement_matches_the_two_readers(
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
        user_id=library.id,
    )
    if not POSTGRESQL and not grouped:
        assert rows is None
        return
    assert rows is not None

    ids, letters = db_rom_handler.get_gallery_index(rows)

    assert ids == db_rom_handler.get_rom_id_index(query=query)
    # One game is wholly hidden; ungrouped, the second versions make up for it.
    assert len(ids) == (len(NAMES) - 1 if grouped else len(NAMES))
    assert letters == db_rom_handler.with_char_index(
        query=query, order_by_attr=sort_key.column, order_dir=order_dir
    )


@pytest.mark.parametrize("order_dir", ["asc", "desc"])
@pytest.mark.parametrize(
    "names",
    [("Ecco", "Éclair", "Eden", "Fox"), ("Éa", "Eb", "Fox")],
    ids=["accent-between", "accent-first"],
)
def test_each_letter_starts_at_its_first_tile(
    platform: Platform, order_dir: str, names: tuple[str, ...]
) -> None:
    """PostgreSQL lists "é" apart; MariaDB counts it as "e", labelled plain."""
    roms = [
        make_rom(platform, f"{name}.zip", name=name, igdb_id=position + 1)
        for position, name in enumerate(names)
    ]
    by_id = {rom.id: str(rom.name)[0].lower() for rom in roms}
    unfiltered, sort_key = db_rom_handler.get_roms_query(order_dir=order_dir)
    rows = db_rom_handler.gallery_index_rows(
        unfiltered,
        RomFilterParams(group_by_meta_id=True),
        sort_key=sort_key,
        order_dir=order_dir,
    )
    assert rows is not None

    ids, letters = db_rom_handler.get_gallery_index(rows)

    firsts = [by_id[rom_id] for rom_id in ids]
    if not POSTGRESQL:
        firsts = ["e" if letter == "é" else letter for letter in firsts]
    assert dict(letters) == {letter: firsts.index(letter) for letter in firsts}


def test_counted_letters_never_answer_for_first_tiles(rom: Rom) -> None:
    unfiltered, sort_key = db_rom_handler.get_roms_query()
    # Stands in for counted positions that miss the first tile.
    version = _filter_values_cache_version()
    counted_key = _char_index_redis_key("probe", version)
    _store_versioned_cache(counted_key, version, [["t", 41]])
    rows = db_rom_handler.gallery_index_rows(
        unfiltered,
        RomFilterParams(group_by_meta_id=True),
        sort_key=sort_key,
        order_dir="asc",
    )
    assert rows is not None

    _, letters = db_rom_handler.get_gallery_index(rows, cache_key="probe")

    assert [position for _, position in letters] == [0]
    assert db_rom_handler.with_char_index(
        query=unfiltered, order_by_attr=sort_key.column, cache_key="probe"
    ) == [["t", 41]]


@pytest.mark.skipif(POSTGRESQL, reason="PostgreSQL reads them at once")
def test_mariadb_keeps_the_separate_readers_ungrouped(platform: Platform) -> None:
    unfiltered, sort_key = db_rom_handler.get_roms_query()

    rows = db_rom_handler.gallery_index_rows(
        unfiltered, RomFilterParams(), sort_key=sort_key, order_dir="asc"
    )

    assert rows is None
