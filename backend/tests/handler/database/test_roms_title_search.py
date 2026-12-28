"""What a search finds, whatever the accents, case, width or script, on every engine.

Titles are invented. Each stands for a kind of real title search has missed.
"""

import pytest
from tests.factories import make_rom

from handler.database import db_rom_handler
from models.platform import Platform

KOREAN = "별의 노래"


def _search_names(term: str) -> set[str | None]:
    return {rom.name for rom in db_rom_handler.get_roms_scalar(search_term=term)}


@pytest.fixture
def library(platform: Platform) -> None:
    names = (
        "Rokéto Racer",
        "Łódź Rally",
        "Straße Fighter",
        "ＮＯＶＡ ＤＡＷＮ",
        "Star Saga Ⅶ",
        "ドラゴンラリー",
        KOREAN,
        "БУРАН",
        "Kira’s Lantern",
        "Zip™-Zap",
        "Super Turbo Bros",
    )
    # Filenames no term matches, so only the names decide.
    for index, name in enumerate(names):
        make_rom(platform, name, fs_stem=f"title_{index}")


@pytest.mark.usefixtures("library")
@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("roketo", {"Rokéto Racer"}),
        ("ROKÉTO", {"Rokéto Racer"}),
        ("roke", {"Rokéto Racer"}),
        ("łódź", {"Łódź Rally"}),
        ("lodz", {"Łódź Rally"}),
        ("straße", {"Straße Fighter"}),
        ("strasse", {"Straße Fighter"}),
        ("nova dawn", {"ＮＯＶＡ ＤＡＷＮ"}),
        ("ＮＯＶＡ", {"ＮＯＶＡ ＤＡＷＮ"}),
        ("star saga vii", {"Star Saga Ⅶ"}),
        ("ドラゴン", {"ドラゴンラリー"}),
        ("どらごん", {"ドラゴンラリー"}),
        ("ﾄﾞﾗｺﾞﾝ", {"ドラゴンラリー"}),
        ("노래", {KOREAN}),
        ("буран", {"БУРАН"}),
        ("kira's", {"Kira’s Lantern"}),
        ("kira’s", {"Kira’s Lantern"}),
        ("zip-zap", {"Zip™-Zap"}),
        # Punctuation is a space, typed or stored.
        ("zip zap", {"Zip™-Zap"}),
        ("-", set()),
        # Long enough to be ranked, with nothing left to rank by.
        ("%_([", set()),
        ("TURBO bros", {"Super Turbo Bros"}),
        # A word matches only where a word starts, at any length.
        ("ro", {"Rokéto Racer"}),
        ("ke", set()),
        ("keto", set()),
        # A script written without spaces matches anywhere.
        ("ラリー", {"ドラゴンラリー"}),
        # A kana without its voicing mark is another letter: ト is not ド.
        ("トラコン", set()),
    ],
)
def test_a_title_is_found_whatever_its_accents_case_and_script(
    term: str, expected: set[str]
):
    assert _search_names(term) == expected


def test_a_filename_is_found_whatever_its_accents(platform: Platform):
    make_rom(platform, "Red Version", fs_stem="Pokémon Red (USA)")

    assert _search_names("pokemon red") == {"Red Version"}


@pytest.mark.usefixtures("library")
def test_the_exact_title_ranks_first_whatever_its_accents(platform: Platform):
    make_rom(platform, "Rokéto Racer Turbo Mix", fs_stem="title_mix")

    roms = db_rom_handler.get_roms_scalar(search_term="ROKETO RACER")

    assert [rom.name for rom in roms] == ["Rokéto Racer", "Rokéto Racer Turbo Mix"]
