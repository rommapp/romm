import pytest
from sqlalchemy import delete, select, update
from tests.factories import make_rom

from handler.database import db_rom_handler
from handler.database.base_handler import sync_engine, sync_session
from models.platform import Platform
from models.rom import Rom, RomSearch
from utils.database import is_postgresql


def _titles(rom_id: int) -> str | None:
    with sync_session.begin() as session:
        return session.scalar(
            select(RomSearch.titles).where(RomSearch.rom_id == rom_id)
        )


def _search_names(term: str) -> set[str | None]:
    return {rom.name for rom in db_rom_handler.get_roms_scalar(search_term=term)}


def test_a_new_rom_gets_its_titles_then_its_filename(platform: Platform):
    rom = make_rom(
        platform,
        "Final Fantasy VII",
        fs_stem="FF7 (USA)",
        igdb_metadata={"alternative_names": ["FF7"]},
    )

    assert _titles(rom.id) == "\x1ffinal fantasy vii\x1fff7\x1fff7 (usa).zip\x1f"


def test_the_titles_follow_the_name_and_the_filename(platform: Platform):
    rom = make_rom(platform, "Chrono Trigger", fs_stem="ct")

    db_rom_handler.update_rom(rom.id, {"name": "Chrono Cross"})
    assert _titles(rom.id) == "\x1fchrono cross\x1fct.zip\x1f"

    with sync_session.begin() as session:
        session.execute(update(Rom).where(Rom.id == rom.id).values(fs_name="cc.7z"))
    assert _titles(rom.id) == "\x1fchrono cross\x1fcc.7z\x1f"


def test_deleting_a_rom_deletes_its_titles(platform: Platform):
    rom = make_rom(platform, "Chrono Trigger")

    with sync_session.begin() as session:
        session.execute(delete(Rom).where(Rom.id == rom.id))

    assert _titles(rom.id) is None


@pytest.fixture
def short_word_library(platform: Platform) -> None:
    make_rom(platform, "Astral Arena", fs_stem="astral")
    make_rom(platform, "Fastest Car", fs_stem="fastest")
    make_rom(platform, "Zork", fs_stem="zork_as_told")
    make_rom(platform, "Quest", fs_stem="quest (as)")


@pytest.mark.usefixtures("short_word_library")
@pytest.mark.parametrize(
    ("term", "expected"),
    [
        # A short word matches where a word starts, not inside one.
        ("as", {"Astral Arena", "Zork", "Quest"}),
        ("AS", {"Astral Arena", "Zork", "Quest"}),
        ("ar", {"Astral Arena"}),
        # Beside a longer word too.
        ("fastest c", {"Fastest Car"}),
    ],
)
def test_a_short_word_matches_the_start_of_a_word(term: str, expected: set[str]):
    assert _search_names(term) == expected


@pytest.mark.skipif(
    is_postgresql(sync_engine), reason="PostgreSQL's LIKE compares accents"
)
def test_the_mariadb_search_ignores_accents(platform: Platform):
    make_rom(platform, "Pokémon Red")

    assert _search_names("pokemon") == {"Pokémon Red"}
