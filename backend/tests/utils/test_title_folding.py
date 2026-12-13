import pytest

from utils.title_folding import alias_key, fold_search_title, is_unspaced

KOREAN = "별의 노래"


@pytest.mark.parametrize(
    ("title", "folded"),
    [
        ("Rokéto", "roketo"),
        ("SuPeR TuRbO", "super turbo"),
        # Ł and ø have no decomposition, so a table spells them as an English
        # keyboard types them.
        ("Łódź", "lodz"),
        ("Ærø", "aero"),
        # Case folding spells ß as ss.
        ("Straße", "strasse"),
        # Full-width letters and the ideographic space fold to their plain forms.
        ("ＮＯＶＡ　ＤＡＷＮ", "nova dawn"),
        # A Roman numeral character spells out as letters.
        ("Star Saga Ⅶ", "star saga vii"),
        ("Kira’s Lantern", "kira's lantern"),
        # ™ and ® are no part of a title's words, and punctuation is a space.
        ("Zip™-Zap®", "zip zap"),
        ("Super_Turbo (USA) [!].zip", "super turbo usa zip"),
        # An apostrophe inside a word stays, as FULLTEXT reads it.
        ("'97 Rock'n'Roll!", "97 rock'n'roll"),
        # A voicing mark is part of the kana, so ド stays ド, not ト.
        ("ドラゴンラリー", "ドラゴンラリー"),
        # Half-width kana and hiragana fold to full-width katakana.
        ("ﾄﾞﾗｺﾞﾝ", "ドラゴン"),
        ("どらごん", "ドラゴン"),
        ("ぽけっと", "ポケット"),
        ("Final\tFantasy  \x1f VII", "final fantasy vii"),
    ],
)
def test_folding_drops_accents_case_and_compatibility_forms(title: str, folded: str):
    assert fold_search_title(title) == folded


def test_folding_tells_voiced_kana_apart():
    assert len({fold_search_title(kana) for kana in ("ハス", "バス", "パス")}) == 3


def test_folding_splits_korean_syllables_into_their_letters():
    folded = fold_search_title(KOREAN)

    # Each syllable decomposes into its jamo, so a half-typed one still matches.
    assert len(folded) > len(KOREAN)
    assert fold_search_title("노래") in folded


def test_folding_twice_changes_nothing():
    for title in ("Pokémon Ⅶ", "ﾄﾞﾗｺﾞﾝ", "Straße", KOREAN, "Zip™-Zap"):
        assert fold_search_title(fold_search_title(title)) == fold_search_title(title)


@pytest.mark.parametrize(
    ("word", "unspaced"),
    [
        ("ドラゴン", True),
        ("勇者", True),
        ("ภาษา", True),
        ("roketo", False),
        ("노래", False),
    ],
)
def test_unspaced_scripts_are_the_ones_without_word_spaces(word: str, unspaced: bool):
    assert is_unspaced(fold_search_title(word)) is unspaced


def test_alias_key_ignores_case_and_spacing_only():
    assert alias_key("  Star   SAGA ") == alias_key("star saga")
    assert alias_key("Rokéto") != alias_key("Roketo")
    assert alias_key("すたー") != alias_key("スター")
