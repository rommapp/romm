"""The rom_search_text mirror that short search terms are matched against."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import and_, select, text
from sqlalchemy.engine import Dialect
from tests.conftest import session as session_factory
from tests.factories import make_esrb_rated_rom, make_rom
from tests.sql_dialects import MARIADB_DIALECT, POSTGRESQL_DIALECT, compile_sql

from handler.auth.rom_visibility import RomVisibilityFilter
from handler.database import db_rom_handler
from handler.database.base_handler import sync_engine
from handler.database.roms_handler import _mirror_name_like, _name_like
from models.platform import Platform
from models.rom import Rom, RomSearchText
from utils.database import is_postgresql
from utils.fulltext import DEFAULT_FULLTEXT_SETTINGS


def _search_ids(term: str) -> list[int]:
    return [r.id for r in db_rom_handler.get_roms_scalar(search_term=term)]


def _mirror_rows() -> dict[int, tuple[str | None, str, str | None]]:
    with session_factory() as session:
        return {
            row.rom_id: (row.name, row.fs_name, row.search_titles)
            for row in session.execute(
                select(
                    RomSearchText.rom_id,
                    RomSearchText.name,
                    RomSearchText.fs_name,
                    RomSearchText.search_titles,
                )
            )
        }


def _rom_rows() -> dict[int, tuple[str | None, str, str | None]]:
    with session_factory() as session:
        return {
            row.id: (row.name, row.fs_name, row.search_titles)
            for row in session.execute(
                select(Rom.id, Rom.name, Rom.fs_name, Rom.search_titles)
            )
        }


def test_the_mirror_follows_inserts_updates_and_deletes(platform: Platform):
    first = make_rom(platform, "Chrono Trigger")
    second = make_rom(platform, "Chrono Cross")
    assert _mirror_rows() == _rom_rows()

    db_rom_handler.update_rom(first.id, {"name": "Chrono Trigger DS"})
    assert _mirror_rows() == _rom_rows()
    assert _mirror_rows()[first.id][0] == "Chrono Trigger DS"

    db_rom_handler.delete_rom(second.id)
    assert second.id not in _mirror_rows()
    assert _mirror_rows() == _rom_rows()


def test_a_rename_the_collation_treats_as_equal_still_reaches_the_mirror(
    platform: Platform,
):
    rom = make_rom(platform, "Straße")

    db_rom_handler.update_rom(rom.id, {"name": "Strasse"})

    assert _mirror_rows()[rom.id][0] == "Strasse"


def _mirror_updated_at(rom_id: int) -> datetime:
    with session_factory() as session:
        return session.scalars(
            select(RomSearchText.updated_at).where(RomSearchText.rom_id == rom_id)
        ).one()


def test_an_update_that_leaves_the_text_alone_keeps_the_mirror_row(platform: Platform):
    rom = make_rom(platform, "Chrono Trigger")
    # A rewrite would move the mirror row's timestamp off this marker.
    with session_factory.begin() as session:
        session.execute(
            text("UPDATE rom_search_text SET updated_at = :marked WHERE rom_id = :id"),
            {"marked": datetime(2000, 1, 1, tzinfo=timezone.utc), "id": rom.id},
        )
    before = _mirror_rows()[rom.id], _mirror_updated_at(rom.id)

    db_rom_handler.update_rom(rom.id, {"igdb_id": 1234})

    assert (_mirror_rows()[rom.id], _mirror_updated_at(rom.id)) == before


@pytest.mark.parametrize(
    "term",
    [
        # Under the FULLTEXT minimum token size, so these use the mirror.
        "c",
        "ch",
        "tr",
    ],
)
def test_a_short_term_finds_the_same_roms_as_a_scan_of_roms(
    platform: Platform, term: str
):
    for name in ("Chrono Trigger", "Chrono Cross", "Secret of Mana", "Zelda"):
        make_rom(platform, name)

    with session_factory() as session:
        scanned = session.scalars(
            select(Rom.id)
            .where(
                Rom.name.icontains(term, autoescape=True)
                | Rom.fs_name.icontains(term, autoescape=True)
                | Rom.search_titles.icontains(term, autoescape=True)
            )
            .order_by(Rom.id)
        ).all()

    assert sorted(_search_ids(term)) == list(scanned)


def test_a_short_term_matches_the_filename_and_the_aliases(platform: Platform):
    by_file = make_rom(platform, "Name", fs_stem="Qz_Quest")
    by_alias = make_rom(
        platform, "Seiken Densetsu", igdb_metadata={"alternative_names": ["Zq"]}
    )
    make_rom(platform, "Unrelated")

    assert sorted(_search_ids("qz")) == [by_file.id]
    assert _search_ids("zq") == [by_alias.id]


@pytest.mark.parametrize("term", ["%", "_"])
def test_like_wildcards_in_a_short_term_match_literally(platform: Platform, term: str):
    make_rom(platform, "Chrono Trigger")
    literal = make_rom(platform, f"Odd {term} Name")

    assert _search_ids(term) == [literal.id]


def test_every_word_of_a_short_term_must_match(platform: Platform):
    both = make_rom(platform, "Ab Cd")
    make_rom(platform, "Ab Only")

    assert _search_ids("ab cd") == [both.id]


@pytest.mark.parametrize("dialect", [MARIADB_DIALECT, POSTGRESQL_DIALECT])
def test_the_match_reads_the_mirror_the_same_way_on_every_engine(dialect: Dialect):
    sql = compile_sql(_mirror_name_like(["a"]), dialect)

    assert "rom_search_text" in sql
    assert "LIMIT" not in sql.upper()


@pytest.mark.parametrize(
    ("term", "dialect", "uses_mirror"),
    [
        ("the", MARIADB_DIALECT, True),
        ("the", POSTGRESQL_DIALECT, False),
        ("as", POSTGRESQL_DIALECT, True),
        ("the as", POSTGRESQL_DIALECT, False),
    ],
)
def test_postgresql_leaves_words_a_trigram_index_serves_on_roms(
    monkeypatch: pytest.MonkeyPatch, term: str, dialect: Dialect, uses_mirror: bool
):
    monkeypatch.setattr(
        "handler.database.roms_handler.fulltext_settings",
        lambda _engine: DEFAULT_FULLTEXT_SETTINGS,
    )
    (condition,) = db_rom_handler._build_name_conditions([term])

    assert ("rom_search_text" in compile_sql(condition, dialect)) is uses_mirror


def _visible_search_ids(term: str, visibility: RomVisibilityFilter) -> list[int]:
    return [
        r.id
        for r in db_rom_handler.get_roms_scalar(search_term=term, visibility=visibility)
    ]


def test_a_rom_hidden_by_id_stays_out_of_a_short_search(platform: Platform):
    shown = make_rom(platform, "Ax Shown")
    hidden = make_rom(platform, "Ax Hidden")

    visibility = RomVisibilityFilter(hidden_rom_ids=frozenset({hidden.id}))

    assert _visible_search_ids("ax", visibility) == [shown.id]
    assert sorted(_search_ids("ax")) == sorted([shown.id, hidden.id])


def test_a_rom_on_a_hidden_platform_stays_out_of_a_short_search(
    platform: Platform, other_platform: Platform
):
    shown = make_rom(platform, "Ax Shown")
    make_rom(other_platform, "Ax Elsewhere")

    visibility = RomVisibilityFilter(hidden_platform_ids=frozenset({other_platform.id}))

    assert _visible_search_ids("ax", visibility) == [shown.id]


def test_a_rom_above_the_age_limit_stays_out_of_a_short_search(platform: Platform):
    everyone = make_esrb_rated_rom(platform, "Ax Everyone", "E")
    make_esrb_rated_rom(platform, "Ax Mature", "M")

    visibility = RomVisibilityFilter(age_limit=12)

    assert _visible_search_ids("ax", visibility) == [everyone.id]


GOLDEN_NAMES = [
    "Super_Mario_Land",
    "Pokémon Rojo",
    "Pokemon Blue",
    "Café Racer",
    "ファイナルファンタジー",
    "Dr. Mario's Rx",
    "100% Orange Juice",
    "a_b Test",
    "Ánimo Ñandú",
    "Zelda: Link's Awakening",
    "R-Type (USA)",
    "Tetris",
]
GOLDEN_TERMS = [
    "qq",
    "zq",
    "a",
    "e",
    "é",
    "o",
    "_",
    "%",
    "'",
    "ー",
    "ra",
    "r. m",
    "mar",
    "ñ",
    "zz",
    "t t",
]


@pytest.mark.parametrize("term", GOLDEN_TERMS)
def test_the_mirror_returns_the_same_ordered_ids_as_matching_roms_directly(
    platform: Platform, monkeypatch: pytest.MonkeyPatch, term: str
):
    for name in GOLDEN_NAMES:
        make_rom(platform, name)
    make_rom(platform, "Plain Name", fs_stem="Qq_File_Only")
    make_rom(
        platform,
        "Another Name",
        igdb_metadata={"alternative_names": ["Zq Alias Only"]},
    )

    via_mirror = _search_ids(term)
    monkeypatch.setattr(
        "handler.database.roms_handler._mirror_name_like",
        lambda words: and_(*(_name_like(word) for word in words)),
    )
    via_roms = _search_ids(term)

    assert via_mirror == via_roms


@pytest.mark.parametrize("column", ["name", "fs_name", "search_titles"])
def test_the_mirror_columns_match_the_roms_columns(column: str):
    schema = "current_schema()" if is_postgresql(sync_engine) else "database()"
    sql = text(
        "SELECT data_type, character_maximum_length, character_set_name, "  # nosec B608
        "collation_name FROM information_schema.columns "
        f"WHERE table_schema = {schema} AND table_name = :table AND column_name = :column"
    )
    with session_factory() as session:
        roms = session.execute(sql, {"table": "roms", "column": column}).one()
        mirror = session.execute(
            sql, {"table": "rom_search_text", "column": column}
        ).one()

    assert tuple(mirror) == tuple(roms)
