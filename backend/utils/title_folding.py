"""The one spelling search compares a title in, whatever script, width or case it was typed in."""

import re
import unicodedata

# Closes every title in `Rom.search_titles`; a control character no title holds.
# Each title opens with a space, so every word in the column follows one.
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
# Words are letters and digits, with apostrophes inside them, as InnoDB's
# FULLTEXT parser reads them; everything else separates words.
NOT_A_WORD = re.compile(r"[^\w']|_|(?<!\w)'|'(?!\w)")
# Scripts written without spaces between words: Han, kana, Thai, Lao, Myanmar
# and Khmer.
UNSPACED_SCRIPT = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u31f0-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]"
)


def fold_search_title(title: str) -> str:
    """`title` as search compares it: accents dropped, case folded, words split by single spaces.

    Hiragana folds to katakana, full-width to half-width, ß to ss and ł to l, so
    either spelling finds the other. Punctuation becomes a space.
    """
    decomposed = unicodedata.normalize(
        "NFKD", title.translate(TITLE_MARKS).translate(TYPOGRAPHIC_QUOTES)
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
    words = NOT_A_WORD.sub(" ", bare.casefold().translate(LATIN_LETTERS))
    return " ".join(words.split())


def is_unspaced(word: str) -> bool:
    """Whether `word` is written in a script that puts no spaces between words."""
    return UNSPACED_SCRIPT.search(word) is not None


def alias_key(title: str) -> str:
    """`title` as alias de-duplication compares it: case and spacing only.

    Accents and scripts count, so Rokéto and Roketo both stay listed, though
    search finds either through the other.
    """
    return " ".join(title.split()).lower()
