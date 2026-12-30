import re
import unicodedata
from pathlib import Path

from handler.filesystem.base_handler import region_name_to_provider_shortcode
from models.base import compute_file_name_no_ext, compute_file_name_no_tags
from models.rom import ARTICLES
from utils.datetime import parse_utc_timestamp

from .types import LAUNCHBOX_LOCAL_DIR

# LaunchBox region names that don't map cleanly onto the shared REGIONS table
# (which ROM filename tags use). Keyed lowercase for case-insensitive lookup.
_LAUNCHBOX_REGION_OVERRIDES: dict[str, str] = {
    "north america": "us",
    "united states": "us",
    "united kingdom": "uk",
    "the netherlands": "nl",
}

# Articles No-Intro moves to the end of a title ("Legend of Zelda, The"), which
# LaunchBox keeps in front. The article has to sit at the end of the title or
# right before a subtitle colon, so the group is anchored on both sides.
_INVERTED_ARTICLE_REGEX = re.compile(
    rf"^(?P<title>.+?), (?P<article>{'|'.join(ARTICLES)})(?P<subtitle>:.*)?$",
    re.IGNORECASE,
)

# The macron vowels in LaunchBox's romanized Japanese ("Akumajō"), in NFD form.
_LONG_VOWEL_REGEX = re.compile("[ou]\u0304", re.IGNORECASE)


def deinvert_article(term: str) -> str | None:
    """Move a trailing article back to the front of a title.

    "legend of zelda, the: ocarina of time" becomes
    "the legend of zelda: ocarina of time". Returns None when the term isn't in
    the inverted form.
    """
    match = _INVERTED_ARTICLE_REGEX.match(term.strip())
    if not match:
        return None

    subtitle = match.group("subtitle") or ""
    return f"{match.group('article')} {match.group('title')}{subtitle}"


def fold_title(title: str) -> str:
    """Reduce a title to letters and digits for punctuation-blind comparison.

    Dump titles and ROM filenames disagree on punctuation constantly: LaunchBox
    writes a colon a filename has no room for ("Burnout: Revenge"), keeps
    diacritics a dump filename drops ("Astérix"), and uses characters a
    filesystem forbids ("AC/DC"). Folding both sides to `burnoutrevenge` /
    `asterix` / `acdc` makes those the same key.

    Spaces go too, so "Area-51" and "Area 51" agree. Returns "" for a title
    with nothing left to compare, which callers must treat as no key.

    Letters of every script survive. Keeping only ASCII would reduce a title
    written in one to whatever digits it carries, collapsing "三國立志傳2" and
    "忍者村大战2" onto the same key.

    A mark only goes when it sits on a Latin letter, where it is an accent the
    two sides may disagree about ("Astérix" against "Asterix"). Elsewhere it
    spells the word: Devanagari and Thai build syllables from marks, so dropping
    them would reduce "हिन्दी" to "हनद" and collide titles that differ.
    """
    kept: list[str] = []
    for char in unicodedata.normalize("NFKD", title.casefold()):
        if unicodedata.category(char).startswith("M"):
            if kept and "a" <= kept[-1] <= "z":
                continue
            kept.append(char)
        elif char.isalnum():
            kept.append(char)

    return "".join(kept)


def has_long_vowel(title: str) -> bool:
    """Whether a title marks a long "o" or "u" with a macron."""
    return bool(_LONG_VOWEL_REGEX.search(unicodedata.normalize("NFD", title)))


def fold_long_vowels(title: str) -> str:
    """Fold a title and shorten "ou", "oo" and "uu", so "Akumajou" matches "Akumajō".

    English words are shortened too ("Moon" becomes "mon"), so compare only
    against titles that `has_long_vowel` accepts.
    """
    return re.sub(r"uu+", "u", re.sub(r"o[ou]+", "o", fold_title(title)))


def put_unambiguous(index: dict[str, str], key: str, value: str) -> None:
    """Index a value, leaving "" under a key that two different values claim."""
    index[key] = value if index.get(key, value) == value else ""


def file_name_forms(file_name: str) -> list[str]:
    """Lowercased extension-less forms of a file name, most specific first.

    Reduces both sides of a filename comparison to the same shapes: a library of
    `.zip` archives has to reach a LaunchBox entry naming a `.z64`, and a
    No-Intro stem still carries region tags a title never has.
    """
    forms = [
        form.strip().lower()
        for form in (
            compute_file_name_no_ext(file_name),
            compute_file_name_no_tags(file_name),
        )
    ]
    return list(dict.fromkeys(form for form in forms if form))


def launchbox_region_to_shortcode(region_name: str | None) -> str | None:
    """Map a LaunchBox image Region name to a provider shortcode (e.g. "us").

    LaunchBox labels the US region as "North America", so its names can't be
    compared directly against ROM filename regions; normalize both sides to a
    shortcode before matching.
    """
    if not region_name:
        return None
    key = region_name.strip().lower()
    if key in _LAUNCHBOX_REGION_OVERRIDES:
        return _LAUNCHBOX_REGION_OVERRIDES[key]
    return region_name_to_provider_shortcode(region_name.strip())


def sanitize_filename(stem: str) -> str:
    s = (stem or "").strip()
    s = s.replace("\u2019", "'")
    s = re.sub(r"[:']", "_", s)
    s = re.sub(r"[\\/|<>\"?*]", "_", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"_+", "_", s)
    return s.strip(" .")


def file_uri_for_local_path(path: Path) -> str | None:
    try:
        relative = path.resolve().relative_to(LAUNCHBOX_LOCAL_DIR.resolve())
    except ValueError:
        return None
    return f"launchbox-file://{relative.as_posix()}"


def coalesce(*values: object | None) -> str | None:
    for v in values:
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return None


def parse_list(value: str | None) -> list[str]:
    if not value:
        return []
    parts = re.split(r"[;,]", value)
    return [p.strip() for p in parts if p and p.strip()]


def dedupe_words(values: list[str | None]) -> list[str]:
    seen = {}
    out: list[str] = []

    for v in values:
        if v is None or not v.strip():
            continue

        v = v.strip()
        key = v.lower()
        if key not in seen:
            seen[key] = len(out)
            out.append(v)
        else:
            idx = seen[key]
            if out[idx].islower() and not v.islower():
                out[idx] = v
    return out


def parse_release_date(value: str | None) -> int | None:
    return parse_utc_timestamp(value, ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d"), iso=True)


def parse_playmode(play_mode: str | None) -> bool:
    if not play_mode:
        return False
    pm = play_mode.lower()
    return bool(re.search(r"\b(cooperative|coop|co-op)\b", pm))
