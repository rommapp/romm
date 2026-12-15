"""Release types: what kind of release a ROM is, beyond a standard retail game."""

from __future__ import annotations

import enum
import re
from collections.abc import Iterable, Mapping
from typing import Any, Final


class ReleaseType(enum.StrEnum):
    HOMEBREW = "homebrew"
    HACK = "hack"
    COLOR_PATCH = "color_patch"
    TRANSLATION = "translation"
    FAN_GAME = "fan_game"
    TOTAL_CONVERSION = "total_conversion"
    RANDOMIZER = "randomizer"
    DEMAKE = "demake"
    PORT = "port"
    PROTOTYPE = "prototype"
    UTILITY = "utility"
    TECH_DEMO = "tech_demo"
    UNLICENSED = "unlicensed"


# The ROM columns `compute_release_types` reads, so writers know when to recompute it.
RELEASE_TYPE_SOURCE_COLUMNS: Final = ("manual_metadata", "tags", "regions")

# The tag a translated dump carries, in place of the group and patch version
# the raw tag encodes, which would give every translation its own facet value.
TRANSLATION_TAG: Final = "Translation"

# The region the filename parser files GoodTools' "(Unl)" under.
UNLICENSED_REGION: Final = "Unlicensed"

# Filename and dump-flag tags that name a release type, as the dump sets spell
# them: "(Hack)", GoodTools "[h1]", "[h1C]", "[hI]", "(Beta 2)", No-Intro "(Proto)".
_TAG_PATTERNS: Final = (
    (re.compile(r"hack(ed)?", re.I), ReleaseType.HACK),
    # Case-sensitive, so words like "hd" or "hackers" stay out.
    (re.compile(r"h[0-9A-Z+]*"), ReleaseType.HACK),
    (re.compile(re.escape(TRANSLATION_TAG), re.I), ReleaseType.TRANSLATION),
    (re.compile(r"(alpha|beta|proto(type)?)( \d+)?", re.I), ReleaseType.PROTOTYPE),
    (re.compile(r"homebrew", re.I), ReleaseType.HOMEBREW),
)

_REGION_RELEASE_TYPES: Final = {UNLICENSED_REGION: ReleaseType.UNLICENSED}

_ORDER: Final = {release_type: i for i, release_type in enumerate(ReleaseType)}


def release_types_from_tags(
    tags: Iterable[str], regions: Iterable[str] = ()
) -> list[ReleaseType]:
    """The release types named by a ROM's filename and dump tags and by its regions."""
    from_tags = (
        release_type
        for tag in tags
        for pattern, release_type in _TAG_PATTERNS
        if pattern.fullmatch(tag.strip())
    )
    from_regions = (
        _REGION_RELEASE_TYPES[region]
        for region in regions
        if region in _REGION_RELEASE_TYPES
    )
    return _ordered([*from_tags, *from_regions])


def compute_release_types(metadata: Mapping[str, Any]) -> list[str]:
    """Precompute `Rom.release_types`, where a non-empty manual list replaces
    the types the tags imply, as the other manual metadata lists do.

    Args:
        metadata: Each `RELEASE_TYPE_SOURCE_COLUMNS` column's value, by column name.
    """
    manual = metadata.get("manual_metadata")
    manual_types = manual.get("release_types") if isinstance(manual, Mapping) else None
    types = (
        _ordered(_known(manual_types))
        if isinstance(manual_types, list) and manual_types
        else release_types_from_tags(
            metadata.get("tags") or [], metadata.get("regions") or []
        )
    )
    return [str(t) for t in types]


def _known(values: Iterable[Any]) -> Iterable[ReleaseType]:
    for value in values:
        try:
            yield ReleaseType(value)
        except ValueError:
            continue


def _ordered(release_types: Iterable[ReleaseType]) -> list[ReleaseType]:
    return sorted(set(release_types), key=_ORDER.__getitem__)
