"""The one spelling search compares a title in, whatever script, width or case it was typed in."""

import unicodedata

# Closes every title in `Rom.search_titles`; a control character no title holds.
SEARCH_TITLE_SEPARATOR = "\x1f"

# The kana voicing marks: part of the letter (バ, パ and ハ differ), not an accent.
KANA_VOICING_MARKS = frozenset("゙゚")
# Hiragana sits 0x60 code points below the katakana for the same sound.
HIRAGANA_TO_KATAKANA = {code: code + 0x60 for code in range(0x3041, 0x3097)}
# Marks that are no part of a title's words; NFKD would spell ™ out as "TM".
TITLE_MARKS = str.maketrans("", "", "™®©℠")
# Typographic quotes fold to the ones a keyboard types.
TYPOGRAPHIC_QUOTES = str.maketrans("‘’ʼ“”", "'''\"\"")
# Latin letters with no decomposition, spelled as an English keyboard types them.
LATIN_LETTERS = str.maketrans(
    {"ł": "l", "ø": "o", "đ": "d", "ħ": "h", "ı": "i", "æ": "ae", "œ": "oe", "þ": "th"}
)


def fold_search_title(title: str) -> str:
    """`title` as search compares it: accents dropped, case folded, whitespace collapsed.

    Hiragana folds to katakana, full-width to half-width, ß to ss and ł to l, so
    either spelling finds the other.
    """
    decomposed = unicodedata.normalize(
        "NFKD",
        title.replace(SEARCH_TITLE_SEPARATOR, " ")
        .translate(TITLE_MARKS)
        .translate(TYPOGRAPHIC_QUOTES),
    )
    kept: list[str] = []
    for char in decomposed:
        if char in KANA_VOICING_MARKS and kept:
            # Only the kana recompose: Hangul stays in jamo, so a syllable
            # half-typed on a Korean keyboard still matches.
            kept[-1] = unicodedata.normalize("NFC", kept[-1] + char)
        elif not unicodedata.combining(char):
            kept.append(char)
    bare = "".join(kept).translate(HIRAGANA_TO_KATAKANA)
    return " ".join(bare.split()).casefold().translate(LATIN_LETTERS)


def alias_key(title: str) -> str:
    """`title` as alias de-duplication compares it: case and spacing only.

    Accents and scripts count, so Rokéto and Roketo both stay listed, though
    search finds either through the other.
    """
    return " ".join(title.split()).lower()
