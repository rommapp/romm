"""Golden titles for the folded, byte-compared search titles."""

import pytest
from tests.factories import make_rom

from handler.database import db_rom_handler
from models.platform import Platform
from models.rom import fold_search_title

KOREAN = "젤다의 전설"


@pytest.mark.parametrize(
    ("title", "folded"),
    [
        ("Pokémon", "pokemon"),
        ("POKEMON", "pokemon"),
        ("SuPeR MaRiO", "super mario"),
        # The accents go, the stroke on Ł is a letter of its own.
        ("Łódź", "łodz"),
        # ß is a letter, not an accented s.
        ("Straße", "straße"),
        # Full-width letters and the ideographic space fold to their plain forms.
        ("ＦＩＮＡＬ　ＦＡＮＴＡＳＹ", "final fantasy"),
        # The voicing mark is part of the kana, so ド stays ド, not ト.
        ("ドラゴンクエスト", "ドラゴンクエスト"),
        # Half-width kana and hiragana fold to the full-width katakana.
        ("ﾄﾞﾗｺﾞﾝ", "ドラゴン"),
        ("どらごん", "ドラゴン"),
    ],
)
def test_folding_drops_accents_case_and_compatibility_forms(title: str, folded: str):
    assert fold_search_title(title) == folded


def test_folding_splits_korean_syllables_into_their_letters():
    folded = fold_search_title(KOREAN)

    # Each syllable decomposes into its jamo, so the stored text grows.
    assert len(folded) > len(KOREAN)
    assert fold_search_title("젤다") in folded


def _search_names(term: str) -> set[str | None]:
    return {rom.name for rom in db_rom_handler.get_roms_scalar(search_term=term)}


@pytest.fixture
def golden(platform: Platform) -> None:
    names = (
        "Pokémon Red",
        "Łódź Racer",
        "Straße Fighter",
        "ＦＩＮＡＬ ＦＡＮＴＡＳＹ",
        "ドラゴンクエスト",
        KOREAN,
        "Super Mario Bros",
    )
    # Filenames no term matches, so only the names decide.
    for index, name in enumerate(names):
        make_rom(platform, name, fs_stem=f"golden_{index}")


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("pokemon", {"Pokémon Red"}),
        ("POKÉMON", {"Pokémon Red"}),
        ("łódź", {"Łódź Racer"}),
        ("ŁODZ", {"Łódź Racer"}),
        ("straße", {"Straße Fighter"}),
        ("final fantasy", {"ＦＩＮＡＬ ＦＡＮＴＡＳＹ"}),
        ("ＦＩＮＡＬ", {"ＦＩＮＡＬ ＦＡＮＴＡＳＹ"}),
        ("ドラゴン", {"ドラゴンクエスト"}),
        ("どらごん", {"ドラゴンクエスト"}),
        ("젤다", {KOREAN}),
        ("SuPeR MaRiO", {"Super Mario Bros"}),
        ("MARIO bros", {"Super Mario Bros"}),
    ],
)
@pytest.mark.usefixtures("golden")
def test_golden_titles_are_found_whatever_the_accents_and_case(
    term: str, expected: set[str]
):
    assert _search_names(term) == expected


# Known gaps, pinned so a change to them is a decision rather than an accident.
@pytest.mark.parametrize("term", ["lodz", "strasse", "トラコン"])
@pytest.mark.usefixtures("golden")
def test_letters_that_are_not_accented_forms_stay_distinct(term: str):
    assert _search_names(term) == set()


@pytest.mark.usefixtures("golden")
def test_the_exact_title_ranks_first_whatever_the_accents(platform: Platform):
    make_rom(platform, "Pokémon Red and Blue Mix", fs_stem="golden_mix")

    roms = db_rom_handler.get_roms_scalar(search_term="POKEMON RED")

    assert roms[0].name == "Pokémon Red"
