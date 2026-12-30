import random
from typing import Any

from tools.seeding.catalog.title_words import (
    SEQUEL_TAGS,
    SUBTITLE_LANGUAGES,
    SUBTITLE_TRANSLATIONS,
    TITLE_NOUNS,
    TITLE_PREFIXES,
    TITLE_SUBTITLES,
    TITLE_WORDS_JA_KO,
)

# Unicode blocks by code point, so checking a script needs no reading knowledge of it.
KANA = range(0x3040, 0x3100)  # Hiragana and Katakana
HANGUL_SYLLABLES = range(0xAC00, 0xD7A4)


def has_script(text: str, block: range) -> bool:
    return any(ord(c) in block for c in text)


def slugify(value: str) -> str:
    out = "".join(c.lower() if c.isalnum() else "-" for c in value)
    while "--" in out:
        out = out.replace("--", "-")
    return out.strip("-")[:380]


def make_title(rng: random.Random) -> str:
    title = f"{rng.choice(TITLE_PREFIXES)} {rng.choice(TITLE_NOUNS)}"
    if rng.random() < 0.45:
        title += f": {rng.choice(TITLE_SUBTITLES)}"
    seq = rng.choice(SEQUEL_TAGS)
    if seq:
        title += f" {seq}"
    return title[:300]


def title_parts(title: str) -> tuple[str, str, str, str]:
    """The prefix, noun, subtitle and sequel tag `make_title` built `title` from."""
    main, _, subtitle = title.partition(": ")
    rest = subtitle if subtitle else main
    head, _, last = rest.rpartition(" ")
    sequel = last if head and last in SEQUEL_TAGS else ""
    if sequel:
        rest = head
    if subtitle:
        subtitle = rest
    else:
        main = rest
    prefix = next(p for p in TITLE_PREFIXES if main.startswith(f"{p} "))
    return prefix, main.removeprefix(f"{prefix} "), subtitle, sequel


def _to_hiragana(katakana: str) -> str:
    # Katakana U+30A1 to U+30F6 each sit 0x60 above the hiragana for the same sound.
    return "".join(
        chr(ord(c) - 0x60) if 0x30A1 <= ord(c) <= 0x30F6 else c for c in katakana
    )


def regional_titles(more: random.Random, f: dict[str, Any]) -> list[str]:
    """The names a game is released under around the world, most common first."""
    # Europe keeps the title's words and translates the subtitle; Japan and
    # Korea transliterate the whole title.
    prefix, noun, subtitle, sequel = title_parts(f["title"])
    seq = f" {sequel}" if sequel else ""
    main = f"{prefix} {noun}{seq}"
    translated = dict(
        zip(SUBTITLE_LANGUAGES, SUBTITLE_TRANSLATIONS.get(subtitle, ()), strict=False)
    )
    ja = TITLE_WORDS_JA_KO[prefix][0] + TITLE_WORDS_JA_KO[noun][0] + sequel
    ko = f"{TITLE_WORDS_JA_KO[prefix][1]} {TITLE_WORDS_JA_KO[noun][1]}{seq}"
    if subtitle:
        ja += f" 〜{translated['ja']}〜"
        ko += f": {translated['ko']}"
    europe = [
        (
            f"{main} : {translated[lang]}"
            if lang == "fr"
            else f"{main}: {translated[lang]}"
        )
        for lang in ("de", "fr", "es", "it", "pt")
        if subtitle
    ]
    more.shuffle(europe)
    first, *partners = f["companies"]
    initials = "".join(
        word[0] for word in f"{prefix} {noun}".split() if word[0].isupper()
    )
    names = [f"{initials} {sequel}" if len(sequel) > 3 else f"{initials}{sequel}"]
    if subtitle:
        names.append(main)
    names += europe
    names += [f"{first} {f['title']}", f"{first}'s {f['title']}"]
    names += [f"{first}•{partner} {f['title']}" for partner in partners]
    names += [ko, ja]
    # A franchise's publisher brands every regional release too.
    if f["franchises"]:
        brands = [first, *(f"{first}-{partner}" for partner in partners)]
        names += [f"{brand} {name}" for brand in brands for name in europe]
    # Children's releases in Japan are often spelled in hiragana.
    if more.random() < 0.3:
        names.append(_to_hiragana(ja))
    return names
