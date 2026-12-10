import pytest
from sqlalchemy import select
from sqlalchemy.engine import Dialect
from tests.sql_dialects import MARIADB_DIALECT, POSTGRESQL_DIALECT, compile_sql

from handler.database import db_rom_handler
from models.rom import Rom


@pytest.mark.parametrize("dialect", [MARIADB_DIALECT, POSTGRESQL_DIALECT])
@pytest.mark.parametrize("term", ["a", "final fantasy 7"])
def test_every_search_length_reads_the_titles_alone(dialect: Dialect, term: str):
    query = db_rom_handler._filter_by_search_term(select(Rom.id), term)

    sql = compile_sql(query, dialect, literal_binds=True)

    assert "MATCH" not in sql
    assert "roms.search_titles LIKE" in sql
    assert "roms.name " not in sql
    assert "roms.fs_name " not in sql


def test_a_search_joined_by_get_roms_query_is_not_joined_again():
    query, _ = db_rom_handler.get_roms_query(search_term="zelda")

    filtered = db_rom_handler._filter_by_search_term(query, "zelda")

    sql = compile_sql(filtered, MARIADB_DIALECT, literal_binds=True)
    assert sql.count("FROM roms AS search_scan") == 1


def test_a_term_that_folds_to_nothing_matches_nothing():
    query = db_rom_handler._filter_by_search_term(select(Rom.id), "\x1f")

    sql = compile_sql(query, MARIADB_DIALECT, literal_binds=True)

    assert "search_titles LIKE" not in sql
