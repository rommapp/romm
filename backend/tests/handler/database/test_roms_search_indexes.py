"""The `roms` indexes that carry the range filters, and what keeps them wide.

A range filter on a generated column is answered from an index only when the index
holds every column the query reads. One missing column sends MariaDB through the
whole wide `roms` table, and the result stays correct, so nothing else notices.
"""

import re
from typing import cast

import pytest
import sqlalchemy as sa
from sqlalchemy import Table
from tests.test_migrations import _load_migration

from handler.database import db_rom_handler
from handler.database.base_handler import sync_engine
from handler.database.rom_filters import RomFilterParams
from models.rom import ROM_RANGE_COLUMNS, Rom
from utils.roms_columns import ROM_SEARCH_INDEXES, ensure_roms_columns

RANGE_BOUNDS = {
    "hltb_main_story_min": "generated_hltb_main_story",
    "hltb_main_story_max": "generated_hltb_main_story",
    "release_year_min": "generated_first_release_date",
    "release_year_max": "generated_first_release_date",
    "average_rating_min": "generated_average_rating",
    "average_rating_max": "generated_average_rating",
}


def _declared(name: str) -> list[str]:
    index = next(
        index for index in cast(Table, Rom.__table__).indexes if index.name == name
    )
    return [column.name for column in index.columns]


def _live(name: str) -> list[str]:
    with sync_engine.connect() as connection:
        indexes = {
            index["name"]: [c for c in index["column_names"] if c]
            for index in sa.inspect(connection).get_indexes("roms")
        }
    return indexes[name]


def test_every_range_filter_reads_a_column_the_indexes_carry():
    """A new range filter on another column has to widen the indexes first."""
    for bound, column in RANGE_BOUNDS.items():
        query, _ = db_rom_handler.get_roms_query()
        sql = str(
            db_rom_handler.filter_roms(
                query=query, filters=RomFilterParams.model_validate({bound: 1999})
            )
        )
        where = sql.split("WHERE", 1)[1].split("ORDER BY", 1)[0]

        assert set(re.findall(r"\broms\.(generated_\w+)", where)) == {column}, bound
        assert column in ROM_RANGE_COLUMNS


@pytest.mark.parametrize(
    "index",
    [
        "idx_roms_name_sort_key",
        "idx_roms_sibling_cover",
        "idx_roms_platform_name_sort_key",
    ],
)
def test_the_wide_indexes_carry_every_range_column(index: str):
    assert set(ROM_RANGE_COLUMNS) <= set(_declared(index))


def test_the_name_index_keeps_the_gallery_sort_order():
    """`id` right after the sort key lets the index serve the name sort whole."""
    assert _declared("idx_roms_name_sort_key")[:2] == ["name_sort_key", "id"]


def test_the_name_index_carries_the_platform():
    """A name sort over several platforms filters inside the index, not the rows."""
    assert "platform_id" in _declared("idx_roms_name_sort_key")


def test_the_flag_and_id_indexes_end_in_the_name_sort():
    """Each filter reads its index and sorts by name without touching the rows."""
    assert _declared("idx_roms_is_physical") == ["is_physical", "name_sort_key", "id"]
    assert _declared("idx_roms_ra_id") == ["ra_id", "id", "name_sort_key"]


def test_each_value_index_keeps_the_value_then_id_order():
    """Sorting by the value reads this order; a key between them forces a full sort."""
    for column in ROM_RANGE_COLUMNS:
        name = next(n for n, columns, _ in ROM_SEARCH_INDEXES if columns[0] == column)

        assert _declared(name) == [column, "id", "name_sort_key"]


def test_the_migrated_schema_has_the_declared_indexes():
    for name, columns, _ in ROM_SEARCH_INDEXES:
        assert _live(name) == columns, name
        assert _declared(name) == columns, name


def test_a_rebuild_of_a_range_column_widens_the_indexes_again():
    """Dropping the column narrows (MariaDB) or drops (PostgreSQL) what spans it."""
    column = "generated_hltb_main_story"
    with sync_engine.begin() as connection:
        before = {
            name: _columns_of(connection, name) for name, _, _ in ROM_SEARCH_INDEXES
        }
        connection.execute(sa.text(f"ALTER TABLE roms DROP COLUMN {column}"))
        assert (
            _columns_of(connection, "idx_roms_name_sort_key")
            != before["idx_roms_name_sort_key"]
        )

        ensure_roms_columns(connection)

        assert {
            name: _columns_of(connection, name) for name, _, _ in ROM_SEARCH_INDEXES
        } == before


def _columns_of(connection: sa.Connection, name: str) -> list[str]:
    indexes = {
        index["name"]: [c for c in index["column_names"] if c]
        for index in sa.inspect(connection).get_indexes("roms")
    }
    return indexes.get(name, [])


def test_the_revision_reverses_and_replays():
    migration = _load_migration("0162_roms_widen_search_indexes.py")
    with sync_engine.begin() as connection:
        from alembic.operations import Operations
        from alembic.runtime.migration import MigrationContext

        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert _columns_of(connection, "idx_roms_name_sort_key") == [
                "name_sort_key"
            ]
            assert _columns_of(connection, "idx_roms_generated_average_rating") == [
                "generated_average_rating"
            ]
            assert _columns_of(connection, "idx_roms_ra_id") == ["ra_id"]
            assert _columns_of(connection, "idx_roms_is_physical") == []

            migration.upgrade()
            migration.upgrade()

        for name, columns, _ in ROM_SEARCH_INDEXES:
            assert _columns_of(connection, name) == columns, name
