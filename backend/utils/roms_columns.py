"""The `roms` columns the revisions from 0108 on add, in a single table copy.

Every ALTER TABLE roms copies the table: the FULLTEXT index from 0084 rules out
an in-place add, and a STORED generated column takes ALGORITHM=COPY on every
engine. With a JSON blob per provider on each row, that copy is minutes on a
scraped library, so the first revision to find a column missing adds them all,
and its downgrade removes whatever a chain that stopped short still carries.

A later release that widens `roms` appends to the catalog below rather than
starting its own module, so its columns join the same copy. 0108 remains the
floor the front-loading and `drop_roms_columns` are anchored to.
"""

from dataclasses import dataclass
from itertools import compress
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM
from sqlalchemy.engine.interfaces import ReflectedColumn
from sqlalchemy.schema import CreateColumn

from models.limits import TITLE_ID_MAX_LENGTH
from models.rom import (
    ARCADEDB_ID_MAX_LENGTH,
    FULL_PATH_HASH_LENGTH,
    GENRE_SOURCE_MAX_LENGTH,
    IFDB_ID_MAX_LENGTH,
    RomFacets,
    RomSearch,
)
from utils.database import (
    HLTB_MAIN_STORY_COLUMN,
    MIN_AGE_COLUMN,
    ROMS_SEARCH_COVER_COLUMNS,
    ROMS_SEARCH_COVER_INDEX,
    SEARCH_TITLES_COLUMN,
    SORTABLE_NULLABLE_ROM_COLUMNS,
    CustomJSON,
    column_names,
    full_path_digest_sql,
    is_mariadb,
    is_postgresql,
    rom_desc_index_name,
    rom_sort_index_name,
    rom_unset_flag_column,
)

TABLE = "roms"
VIEW = "roms_metadata"

PRIMARY_REGION_COLUMN = "generated_primary_region"
PRIMARY_REGION_LENGTH = 50
FULL_PATH_HASH_COLUMN = "full_path_hash"
RATING_COUNT_COLUMN = "generated_rating_count"
PLAYER_COUNT_COLUMN = "generated_player_count"
FACETS_TABLE = RomFacets.__tablename__

SAVE_TARGET_LAYOUT_COLUMN = "save_target_layout"
SAVE_TARGET_LAYOUT_ENUM = "savetargetlayout"
# A snapshot of `models.rom.SaveTargetLayout`, frozen so the enum this creates
# does not change under a fresh install the day the model grows a member.
SAVE_TARGET_LAYOUT_VALUES = (
    "FOLDER_EXACT",
    "FOLDER_PREFIX",
    "FILE_EXACT",
    "FILE_PREFIX",
    "FOLDER_SPLIT",
)

STEAM_METADATA_COLUMN = "steam_metadata"
GOG_METADATA_COLUMN = "gog_metadata"
ARCADEDB_METADATA_COLUMN = "arcadedb_metadata"
IFDB_METADATA_COLUMN = "ifdb_metadata"

GENRES_COLUMN = "generated_genres"
GENRE_SOURCE_COLUMN = "genre_source"

# Provider precedence per array column, as 0098 and 0112 left it; 0123
# appended Steam at the lowest precedence, and 0169 GOG after it.
STORE_FED_ARRAY_SOURCES: dict[str, list[str]] = {
    "generated_genres": [
        "manual_metadata",
        "igdb_metadata",
        "moby_metadata",
        "ss_metadata",
        "launchbox_metadata",
        "ra_metadata",
        "flashpoint_metadata",
        "gamelist_metadata",
    ],
    "generated_companies": [
        "manual_metadata",
        "igdb_metadata",
        "ss_metadata",
        "ra_metadata",
        "launchbox_metadata",
        "flashpoint_metadata",
        "gamelist_metadata",
    ],
    "generated_game_modes": [
        "manual_metadata",
        "igdb_metadata",
        "ss_metadata",
        "flashpoint_metadata",
    ],
    "generated_publishers": [
        "manual_metadata",
        "igdb_metadata",
        "ss_metadata",
        "ra_metadata",
        "launchbox_metadata",
        "flashpoint_metadata",
        "gamelist_metadata",
    ],
    "generated_developers": [
        "manual_metadata",
        "igdb_metadata",
        "ss_metadata",
        "ra_metadata",
        "launchbox_metadata",
        "flashpoint_metadata",
        "gamelist_metadata",
    ],
}

# Only IGDB supplies the tags and the vote count, plus `manual_metadata` so a
# user override still wins.
_IGDB_SOURCES = ["manual_metadata", "igdb_metadata"]

# (generated column, JSON key) for the IGDB tag columns 0123 introduced.
TAG_COLUMNS = [
    ("generated_keywords", "keywords"),
    ("generated_themes", "themes"),
    ("generated_player_perspectives", "player_perspectives"),
]

# (source, multiplier to milliseconds) for the integer release-date branches.
# The gamelist string branch follows them, then the late providers.
_DATE_SOURCES = [
    ("manual_metadata", 1),
    ("igdb_metadata", 1000),
    ("ss_metadata", 1000),
    ("ra_metadata", 1000),
    ("launchbox_metadata", 1000),
    ("flashpoint_metadata", 1000),
]
# The providers that revisions after 0112 appended to the chains, in precedence
# order. Their release dates are all in epoch seconds.
_LATE_SOURCES = (
    STEAM_METADATA_COLUMN,
    GOG_METADATA_COLUMN,
    ARCADEDB_METADATA_COLUMN,
    IFDB_METADATA_COLUMN,
)

# The array chains 0171 appended Arcade Database to, after GOG.
_ARCADEDB_FED_ARRAYS = (
    "generated_genres",
    "generated_companies",
    "generated_franchises",
)

# The array chains 0175 appended IFDB to, after every other provider.
_IFDB_FED_ARRAYS = (
    "generated_genres",
    "generated_companies",
    "generated_developers",
    "generated_franchises",
)

# The arrays a late provider feeds, for those that don't feed every store-fed one.
_LATE_SOURCE_ARRAYS = {
    ARCADEDB_METADATA_COLUMN: _ARCADEDB_FED_ARRAYS,
    IFDB_METADATA_COLUMN: _IFDB_FED_ARRAYS,
}

# 0098's franchise precedence, which 0169 extends with GOG, 0171 with Arcade
# Database and 0175 with IFDB. Steam has no series.
_FRANCHISE_SOURCES = [
    "manual_metadata",
    "igdb_metadata",
    "ss_metadata",
    "flashpoint_metadata",
    "gamelist_metadata",
]
# 0098's IMMUTABLE helper plus a GOG branch, as an overload beside its
# four-argument one: jsonb_build_array is STABLE, so this cannot be inlined.
POSTGRES_GOG_AGE_RATINGS_FN = """
CREATE OR REPLACE FUNCTION romm_age_ratings(
    manual jsonb, igdb jsonb, ss jsonb, launchbox jsonb, gog jsonb
)
    RETURNS jsonb LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT COALESCE(
        (manual -> 'age_ratings'),
        CASE WHEN igdb IS NOT NULL AND igdb ? 'age_ratings'
            AND jsonb_array_length(igdb -> 'age_ratings') > 0
            THEN jsonb_path_query_array(igdb, '$.age_ratings[*].rating') ELSE NULL END,
        CASE WHEN ss IS NOT NULL AND ss ? 'age_ratings'
            AND jsonb_array_length(ss -> 'age_ratings') > 0
            THEN jsonb_path_query_array(ss, '$.age_ratings[*].rating') ELSE NULL END,
        CASE WHEN launchbox IS NOT NULL AND launchbox ? 'esrb'
            AND launchbox ->> 'esrb' IS NOT NULL
            AND launchbox ->> 'esrb' != ''
            THEN jsonb_build_array(launchbox ->> 'esrb') ELSE NULL END,
        CASE WHEN gog IS NOT NULL AND gog ? 'age_ratings'
            AND jsonb_array_length(gog -> 'age_ratings') > 0
            THEN jsonb_path_query_array(gog, '$.age_ratings[*].rating') ELSE NULL END,
        '[]'::jsonb
    )
$$
"""
DROP_POSTGRES_GOG_AGE_RATINGS_FN = (
    "DROP FUNCTION IF EXISTS romm_age_ratings(jsonb, jsonb, jsonb, jsonb, jsonb)"
)

# (source, key, multiplier to a 0-100 scale) averaged into the rating.
_RATING_SOURCES = [
    ("igdb_metadata", "total_rating", 1),
    ("moby_metadata", "moby_score", 10),
    ("ss_metadata", "ss_score", 10),
    ("launchbox_metadata", "community_rating", 20),
    ("gamelist_metadata", "rating", 100),
]
# Steam carries the Metacritic score, already on a 0-100 scale.
_STEAM_RATING = (STEAM_METADATA_COLUMN, "total_rating", 1)
# GOG carries the gamesdb critic score, also on a 0-100 scale.
_GOG_RATING = (GOG_METADATA_COLUMN, "total_rating", 1)
# IFDB carries its members' average, out of five stars.
_IFDB_RATING = (IFDB_METADATA_COLUMN, "average_rating", 20)

# The player count sources, in the order of precedence 0098 set.
_PLAYER_COUNT_SOURCES = [
    "manual_metadata",
    "ss_metadata",
    "igdb_metadata",
    "gamelist_metadata",
]

# Single-column indexes on generated columns that PostgreSQL drops with the
# column, so a rebuild recreates them.
INDEXED_GENERATED_COLUMNS = [
    "generated_first_release_date",
    "generated_average_rating",
]

# The columns 0123 redefined to read Steam, which 0169 extended with GOG. A
# table still carrying an older expression is rebuilt at the current one.
STORE_FED_COLUMNS = [*STORE_FED_ARRAY_SOURCES, *INDEXED_GENERATED_COLUMNS]
# The 0098 columns that 0169 redefined to read GOG, which Steam does not feed.
GOG_ONLY_FED_COLUMNS = ["generated_franchises", "generated_age_ratings"]
# The columns 0171 redefined to read Arcade Database.
ARCADEDB_FED_COLUMNS = [
    *_ARCADEDB_FED_ARRAYS,
    "generated_first_release_date",
    PLAYER_COUNT_COLUMN,
]
# The columns 0175 redefined to read IFDB.
IFDB_FED_COLUMNS = [*_IFDB_FED_ARRAYS, *INDEXED_GENERATED_COLUMNS]

# 0112 added the other two store-fed columns; these predate 5.3.0, so this
# module redefines them but never adds or drops them.
INHERITED_COLUMNS = frozenset(STORE_FED_COLUMNS + GOG_ONLY_FED_COLUMNS) - {
    "generated_publishers",
    "generated_developers",
}

# Every column `roms_metadata` projects, in the order 0123 left it.
ROMS_METADATA_VIEW_COLUMNS = [
    ("generated_genres", "genres"),
    ("generated_franchises", "franchises"),
    ("generated_collections", "collections"),
    ("generated_companies", "companies"),
    ("generated_game_modes", "game_modes"),
    ("generated_age_ratings", "age_ratings"),
    ("generated_first_release_date", "first_release_date"),
    ("generated_average_rating", "average_rating"),
    (PLAYER_COUNT_COLUMN, "player_count"),
    ("generated_publishers", "publishers"),
    ("generated_developers", "developers"),
    *TAG_COLUMNS,
    (RATING_COUNT_COLUMN, "rating_count"),
]


@dataclass(frozen=True)
class GeneratedColumn:
    name: str
    type_: str
    expression: str

    @property
    def ddl(self) -> str:
        return (
            f"{self.name} {self.type_} GENERATED ALWAYS AS ({self.expression}) STORED"
        )

    @property
    def unset_flag(self) -> "GeneratedColumn":
        """This column's companion flag, over the same expression.

        Repeated rather than referenced: PostgreSQL forbids one generated
        column reading another, and a reference would block the DROP that
        `rebuild_generated_columns` issues.
        """
        return GeneratedColumn(
            rom_unset_flag_column(self.name),
            "BOOLEAN",
            f"({self.expression}) IS NULL",
        )


# ---------------------------------------------------------------------------
# MariaDB / MySQL expressions (0098's, with 0112, 0123 and 0128's additions)
# ---------------------------------------------------------------------------


def _maria_char(expression: str) -> str:
    """A JSON function's text result, comparable with a string literal."""
    # JSON functions take the connection collation and a literal the table's,
    # an illegal mix on a table that is not `general_ci` unless CAST re-derives it.
    return f"CAST({expression} AS CHAR)"


def _maria_text(source: str, path: str) -> str:
    """Unquoted JSON text carrying the surrounding expression's collation."""
    return _maria_char(f"JSON_UNQUOTE(JSON_EXTRACT({source}, '{path}'))")


def _maria_array_expr(
    key: str, sources: list[str], preferred_by: str | None = None
) -> str:
    def branch(src: str, condition: str = "") -> str:
        return (
            f"CASE WHEN {condition}JSON_LENGTH(JSON_EXTRACT({src}, '$.{key}')) > 0 "
            f"THEN JSON_EXTRACT({src}, '$.{key}') ELSE NULL END"
        )

    branches = [branch(src) for src in sources]
    if preferred_by:
        # These go after `manual_metadata`, which leads every chain.
        branches[1:1] = [
            branch(src, f"{preferred_by} = '{src}' AND ") for src in sources[1:]
        ]
    branches.append("JSON_ARRAY()")
    return "COALESCE(\n    " + ",\n    ".join(branches) + "\n)"


def _maria_int_date_branch(src: str, mult: int) -> str:
    val = _maria_text(src, "$.first_release_date")
    cast = f"CAST({val} AS SIGNED)"
    if mult != 1:
        cast = f"{cast} * {mult}"
    return (
        f"WHEN JSON_CONTAINS_PATH({src}, 'one', '$.first_release_date') "
        f"AND {val} NOT IN ('null', 'None', '0', '0.0') "
        f"AND {val} REGEXP '^[0-9]+$' THEN {cast}"
    )


def _maria_gamelist_date_branch() -> str:
    gl = _maria_text("gamelist_metadata", "$.first_release_date")
    # STR_TO_DATE is barred from a generated column, so the "YYYYMMDDThhmmss"
    # string is reshaped into a datetime literal and range-checked by hand.
    parts = [
        f"SUBSTRING({gl}, 1, 4)",
        "'-'",
        f"SUBSTRING({gl}, 5, 2)",
        "'-'",
        f"SUBSTRING({gl}, 7, 2)",
        "' '",
        f"SUBSTRING({gl}, 10, 2)",
        "':'",
        f"SUBSTRING({gl}, 12, 2)",
        "':'",
        f"SUBSTRING({gl}, 14, 2)",
    ]
    gl_datetime = "CONCAT(" + ", ".join(parts) + ")"
    year, month, day = (f"CAST(SUBSTRING({gl}, {p}, {n}) AS SIGNED)" for p, n in ((1, 4), (5, 2), (7, 2)))  # fmt: skip
    hour, minute, second = (f"CAST(SUBSTRING({gl}, {p}, 2) AS SIGNED)" for p in (10, 12, 14))  # fmt: skip
    leap = f"(({year} % 4 = 0 AND {year} % 100 != 0) OR {year} % 400 = 0)"
    days_in_month = (
        f"CASE {month} WHEN 2 THEN IF({leap}, 29, 28) "
        f"WHEN 4 THEN 30 WHEN 6 THEN 30 WHEN 9 THEN 30 WHEN 11 THEN 30 "
        f"ELSE 31 END"
    )
    calendar_valid = (
        f"{year} >= 1 AND {month} BETWEEN 1 AND 12 "
        f"AND {day} BETWEEN 1 AND ({days_in_month}) "
        f"AND {hour} <= 23 AND {minute} <= 59 AND {second} <= 59"
    )
    return (
        f"WHEN JSON_CONTAINS_PATH(gamelist_metadata, 'one', '$.first_release_date') "
        f"AND {gl} NOT IN ('null', 'None', '0', '0.0') "
        f"AND {gl} REGEXP '^[0-9]{{8}}T[0-9]{{6}}$' "
        f"AND {calendar_valid} "
        f"THEN TIMESTAMPDIFF(SECOND, '1970-01-01 00:00:00', {gl_datetime}) * 1000"
    )


def _maria_first_release_date(late_sources: list[str]) -> str:
    branches = [_maria_int_date_branch(src, mult) for src, mult in _DATE_SOURCES]
    branches.append(_maria_gamelist_date_branch())
    branches += [_maria_int_date_branch(src, 1000) for src in late_sources]
    return "CASE\n    " + "\n    ".join(branches) + "\n    ELSE NULL END"


def _maria_rating(source: str, key: str, multiplier: int) -> str:
    val = _maria_text(source, f"$.{key}")
    cast = f"CAST({val} AS DECIMAL(10,2))"
    if multiplier != 1:
        cast = f"{cast} * {multiplier}"
    return (
        f"CASE WHEN JSON_CONTAINS_PATH({source}, 'one', '$.{key}') "
        f"AND {val} NOT IN ('null', 'None', '0', '0.0') "
        f"AND {val} REGEXP '^[0-9]+(\\\\.[0-9]+)?$' THEN {cast} ELSE NULL END"
    )


def _maria_rating_count() -> str:
    # JSON_UNQUOTE(JSON_EXTRACT(...)) rather than JSON_VALUE, which MySQL only
    # gained in 8.0.21; the digit check keeps a bad blob value from casting to 0.
    branches = []
    for src in _IGDB_SOURCES:
        val = _maria_text(src, "$.total_rating_count")
        branches.append(
            f"CASE WHEN JSON_CONTAINS_PATH({src}, 'one', '$.total_rating_count') "
            f"AND {val} REGEXP '^[0-9]+$' THEN CAST({val} AS SIGNED) ELSE NULL END"
        )
    return "COALESCE(" + ", ".join(branches) + ", 0)"


def _maria_hltb_main_story() -> str:
    val = _maria_text("hltb_metadata", "$.main_story")
    return (
        f"CASE WHEN JSON_CONTAINS_PATH(hltb_metadata, 'one', '$.main_story') "
        f"AND {val} NOT IN ('null', 'None', '0', '0.0') "
        f"AND {val} REGEXP '^[0-9]+$' "
        f"THEN CAST({val} AS SIGNED) ELSE NULL END"
    )


# JSON_EXTRACT yields a quoted scalar, so JSON_UNQUOTE runs first; LEFT caps a
# value `regions` never did, which would fail the INSERT under strict mode.
_MARIA_PRIMARY_REGION = (
    f"LEFT(JSON_UNQUOTE(JSON_EXTRACT(regions, '$[0]')), {PRIMARY_REGION_LENGTH})"
)


def _maria_rating_list_branch(src: str) -> str:
    """The `rating` of each {category, rating} entry, as a JSON array."""
    ratings = f"JSON_EXTRACT({src}, '$.age_ratings[*].rating')"
    return (
        f"CASE WHEN JSON_CONTAINS_PATH({src}, 'one', '$.age_ratings')\n"
        f"        AND JSON_LENGTH(JSON_EXTRACT({src}, '$.age_ratings')) > 0\n"
        f"        THEN IF(\n"
        f"            CAST(JSON_TYPE({ratings}) AS CHAR) = 'ARRAY',\n"
        f"            {ratings},\n"
        f"            JSON_ARRAY(JSON_UNQUOTE({ratings}))\n"
        f"        ) ELSE NULL END"
    )


def _maria_age_ratings(with_gog: bool) -> str:
    """0098's age-ratings chain, with GOG at the lowest precedence."""
    branches = [
        "JSON_EXTRACT(manual_metadata, '$.age_ratings')",
        _maria_rating_list_branch("igdb_metadata"),
        _maria_rating_list_branch("ss_metadata"),
        "CASE WHEN JSON_CONTAINS_PATH(launchbox_metadata, 'one', '$.esrb')\n"
        "        AND JSON_EXTRACT(launchbox_metadata, '$.esrb') IS NOT NULL\n"
        "        AND JSON_EXTRACT(launchbox_metadata, '$.esrb') != ''\n"
        "        THEN JSON_ARRAY(JSON_EXTRACT(launchbox_metadata, '$.esrb')) ELSE NULL END",
    ]
    if with_gog:
        branches.append(_maria_rating_list_branch(GOG_METADATA_COLUMN))
    branches.append("JSON_ARRAY()")
    return "COALESCE(\n    " + ",\n    ".join(branches) + "\n)"


# ---------------------------------------------------------------------------
# PostgreSQL expressions
# ---------------------------------------------------------------------------


def _postgres_array_expr(
    key: str, sources: list[str], preferred_by: str | None = None
) -> str:
    branches = [f"NULLIF({src} -> '{key}', '[]'::jsonb)" for src in sources]
    if preferred_by:
        # These go after `manual_metadata`, which leads every chain.
        branches[1:1] = [
            f"CASE WHEN {preferred_by} = '{src}' THEN {value} ELSE NULL END"
            for src, value in zip(sources[1:], branches[1:], strict=True)
        ]
    branches.append("'[]'::jsonb")
    return "COALESCE(\n    " + ",\n    ".join(branches) + "\n)"


def _postgres_int_date_branch(src: str, mult: int) -> str:
    val = f"{src} ->> 'first_release_date'"
    cast = f"({val})::bigint"
    if mult != 1:
        cast = f"{cast} * {mult}"
    return (
        f"WHEN {src} IS NOT NULL AND {src} ? 'first_release_date' "
        f"AND {val} NOT IN ('null', 'None', '0', '0.0') "
        f"AND {val} ~ '^[0-9]+$' THEN {cast}"
    )


def _postgres_first_release_date(late_sources: list[str]) -> str:
    branches = [_postgres_int_date_branch(src, mult) for src, mult in _DATE_SOURCES]
    gl = "gamelist_metadata ->> 'first_release_date'"
    # romm_gamelist_epoch_ms is the IMMUTABLE parser 0098 installed.
    branches.append(
        f"WHEN gamelist_metadata IS NOT NULL AND gamelist_metadata ? 'first_release_date' "
        f"AND {gl} NOT IN ('null', 'None', '0', '0.0') "
        f"AND {gl} ~ '^[0-9]{{8}}T[0-9]{{6}}$' "
        f"THEN romm_gamelist_epoch_ms({gl})"
    )
    branches += [_postgres_int_date_branch(src, 1000) for src in late_sources]
    return "CASE\n    " + "\n    ".join(branches) + "\n    ELSE NULL END"


def _postgres_rating(source: str, key: str, multiplier: int) -> str:
    val = f"{source} ->> '{key}'"
    cast = f"({val})::float"
    if multiplier != 1:
        cast = f"{cast} * {multiplier}"
    return (
        f"CASE WHEN {source} IS NOT NULL AND {source} ? '{key}' "
        f"AND {val} NOT IN ('null', 'None', '0', '0.0') "
        f"AND {val} ~ '^[0-9]+(\\.[0-9]+)?$' THEN {cast} ELSE NULL END"
    )


def _postgres_rating_count() -> str:
    # The blobs are writable verbatim through the raw-metadata form, and an
    # uncastable value in a generated column would reject every write to the row.
    branches = [
        f"CASE WHEN {src} IS NOT NULL AND {src} ? 'total_rating_count' "
        f"AND ({src} ->> 'total_rating_count') ~ '^[0-9]+$' "
        f"THEN ({src} ->> 'total_rating_count')::bigint ELSE NULL END"
        for src in _IGDB_SOURCES
    ]
    return "COALESCE(" + ", ".join(branches) + ", 0)::bigint"


def _postgres_hltb_main_story() -> str:
    val = "hltb_metadata ->> 'main_story'"
    return (
        f"CASE WHEN hltb_metadata IS NOT NULL AND hltb_metadata ? 'main_story' "
        f"AND ({val}) NOT IN ('null', 'None', '0', '0.0') "
        f"AND ({val}) ~ '^[0-9]+$' "
        f"THEN ({val})::bigint ELSE NULL END"
    )


_POSTGRES_PRIMARY_REGION = f"left(regions ->> 0, {PRIMARY_REGION_LENGTH})"


def _postgres_age_ratings(with_gog: bool) -> str:
    """A call to 0098's helper, or to the overload that also reads GOG."""
    args = "manual_metadata, igdb_metadata, ss_metadata, launchbox_metadata"
    if with_gog:
        args += f", {GOG_METADATA_COLUMN}"
    return f"romm_age_ratings({args})"


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def player_count_column(
    pg: bool, *, legacy: bool = False, arcadedb: bool = True
) -> GeneratedColumn:
    """The first player count above one, or else the first count, or NULL if none.

    Args:
        legacy: Build 0098's chain, which reads "1" when no source has a count.
        arcadedb: Read Arcade Database last, as the chain does from 0171 on.
    """
    sources = _PLAYER_COUNT_SOURCES + (
        [ARCADEDB_METADATA_COLUMN] if arcadedb and not legacy else []
    )
    raw = [
        f"{src} ->> 'player_count'" if pg else _maria_text(src, "$.player_count")
        for src in sources
    ]
    if legacy:
        branches = [f"NULLIF({value}, '1')" for value in raw] + ["'1'"]
    else:
        # MariaDB unquotes a JSON null to the string 'null'.
        counts = [f"NULLIF(NULLIF({value}, ''), 'null')" for value in raw]
        branches = [f"NULLIF({count}, '1')" for count in counts] + counts
    expression = "COALESCE(\n    " + ",\n    ".join(branches) + "\n)"
    return GeneratedColumn(PLAYER_COUNT_COLUMN, "VARCHAR(100)", expression)


def _average_expr(ratings: list[str]) -> str:
    any_present = " OR ".join(f"({r}) IS NOT NULL" for r in ratings)
    numerator = " + ".join(f"COALESCE({r}, 0)" for r in ratings)
    denominator = " + ".join(
        f"CASE WHEN ({r}) IS NOT NULL THEN 1 ELSE 0 END" for r in ratings
    )
    return (
        f"CASE WHEN ({any_present}) "
        f"THEN ({numerator}) / ({denominator}) ELSE NULL END"
    )


def store_fed_columns(
    pg: bool,
    *,
    with_steam: bool,
    with_gog: bool | None = None,
    with_arcadedb: bool = False,
    with_ifdb: bool = False,
    with_genre_source: bool = False,
) -> list[GeneratedColumn]:
    """The columns 0123 redefined, with or without each of `_LATE_SOURCES` in their chains.

    Args:
        with_gog: Defaults to `with_steam`, since every table that reads Steam
            reads GOG as well once 0169 has run.
        with_arcadedb: Whether the genre, company and release date chains read
            Arcade Database, as they do from 0171 on.
        with_ifdb: Whether the genre, company, developer, release date and rating
            columns read IFDB, as they do from 0175 on.
        with_genre_source: Whether the genre chain tries the provider that
            `genre_source` names before the others, as it does from 0177 on.
    """
    if with_gog is None:
        with_gog = with_steam
    included = (with_steam, with_gog, with_arcadedb, with_ifdb)
    late_sources = list(compress(_LATE_SOURCES, included))
    array_expr = _postgres_array_expr if pg else _maria_array_expr
    columns = []
    for name, sources in STORE_FED_ARRAY_SOURCES.items():
        key = name[len("generated_") :]
        chain = sources + [
            source
            for source in late_sources
            if name in _LATE_SOURCE_ARRAYS.get(source, STORE_FED_ARRAY_SOURCES)
        ]
        preferred_by = (
            GENRE_SOURCE_COLUMN if with_genre_source and name == GENRES_COLUMN else None
        )
        columns.append(
            GeneratedColumn(
                name,
                "JSONB" if pg else "JSON",
                array_expr(key, chain, preferred_by),
            )
        )

    date_expr = _postgres_first_release_date if pg else _maria_first_release_date
    release_date = GeneratedColumn(
        "generated_first_release_date",
        "BIGINT",
        date_expr(late_sources),
    )

    rating_expr = _postgres_rating if pg else _maria_rating
    rating_sources = _RATING_SOURCES + ([_STEAM_RATING] if with_steam else [])
    rating_sources += [_GOG_RATING] if with_gog else []
    rating_sources += [_IFDB_RATING] if with_ifdb else []
    ratings = [rating_expr(src, key, mult) for src, key, mult in rating_sources]
    average_rating = GeneratedColumn(
        "generated_average_rating",
        "DOUBLE PRECISION" if pg else "DOUBLE",
        _average_expr(ratings),
    )

    # A flag repeats its value's expression, so `_reads_source` finds a provider in
    # both and the pair is always rebuilt together.
    columns += [release_date, release_date.unset_flag]
    columns += [average_rating, average_rating.unset_flag]
    return columns


def gog_fed_columns(
    pg: bool, *, with_gog: bool, with_arcadedb: bool = False, with_ifdb: bool = False
) -> list[GeneratedColumn]:
    """The 0098 columns only GOG extends, with or without it in their chains.

    Args:
        with_arcadedb: Whether the franchise chain reads Arcade Database after
            GOG, as it does from 0171 on.
        with_ifdb: Whether the franchise chain then reads IFDB, as it does from 0175 on.
    """
    array_expr = _postgres_array_expr if pg else _maria_array_expr
    franchise_sources = _FRANCHISE_SOURCES + ([GOG_METADATA_COLUMN] if with_gog else [])
    franchise_sources += [ARCADEDB_METADATA_COLUMN] if with_arcadedb else []
    franchise_sources += [IFDB_METADATA_COLUMN] if with_ifdb else []
    return [
        GeneratedColumn(
            "generated_franchises",
            "JSONB" if pg else "JSON",
            array_expr("franchises", franchise_sources),
        ),
        GeneratedColumn(
            "generated_age_ratings",
            "JSONB" if pg else "JSON",
            _postgres_age_ratings(with_gog) if pg else _maria_age_ratings(with_gog),
        ),
    ]


def provider_fed_columns(pg: bool, *, current: bool) -> list[GeneratedColumn]:
    """Every array, date and rating column that a provider in `_LATE_SOURCES` feeds.

    Args:
        current: Whether to read all of those providers and `genre_source`, or
            none of them.
    """
    return [
        *store_fed_columns(
            pg,
            with_steam=current,
            with_arcadedb=current,
            with_ifdb=current,
            with_genre_source=current,
        ),
        *gog_fed_columns(
            pg, with_gog=current, with_arcadedb=current, with_ifdb=current
        ),
    ]


def arcadedb_fed_columns(pg: bool, *, with_arcadedb: bool) -> list[GeneratedColumn]:
    """The columns 0171 redefined, with or without Arcade Database in their chains."""
    columns = [
        *store_fed_columns(pg, with_steam=True, with_arcadedb=with_arcadedb),
        *gog_fed_columns(pg, with_gog=True, with_arcadedb=with_arcadedb),
    ]
    names = {
        *ARCADEDB_FED_COLUMNS,
        rom_unset_flag_column("generated_first_release_date"),
    }
    return [column for column in columns if column.name in names] + [
        player_count_column(pg, arcadedb=with_arcadedb)
    ]


def ifdb_fed_columns(pg: bool, *, with_ifdb: bool) -> list[GeneratedColumn]:
    """The columns 0175 redefined, with or without IFDB in their chains."""
    columns = [
        *store_fed_columns(
            pg, with_steam=True, with_arcadedb=True, with_ifdb=with_ifdb
        ),
        *gog_fed_columns(pg, with_gog=True, with_arcadedb=True, with_ifdb=with_ifdb),
    ]
    names = {
        *IFDB_FED_COLUMNS,
        *(rom_unset_flag_column(name) for name in INDEXED_GENERATED_COLUMNS),
    }
    return [column for column in columns if column.name in names]


def genre_columns(pg: bool, *, with_genre_source: bool) -> list[GeneratedColumn]:
    """The column 0177 redefined, with or without `genre_source` in its chain."""
    columns = store_fed_columns(
        pg,
        with_steam=True,
        with_arcadedb=True,
        with_ifdb=True,
        with_genre_source=with_genre_source,
    )
    return [column for column in columns if column.name == GENRES_COLUMN]


def generated_columns(pg: bool) -> list[GeneratedColumn]:
    """Every generated column in the catalog, at its current definition."""
    array_expr = _postgres_array_expr if pg else _maria_array_expr
    hltb_main_story = GeneratedColumn(
        HLTB_MAIN_STORY_COLUMN,
        "BIGINT",
        _postgres_hltb_main_story() if pg else _maria_hltb_main_story(),
    )
    return [
        GeneratedColumn(
            PRIMARY_REGION_COLUMN,
            f"VARCHAR({PRIMARY_REGION_LENGTH})",
            _POSTGRES_PRIMARY_REGION if pg else _MARIA_PRIMARY_REGION,
        ),
        *provider_fed_columns(pg, current=True),
        *[
            GeneratedColumn(
                name, "JSONB" if pg else "JSON", array_expr(key, _IGDB_SOURCES)
            )
            for name, key in TAG_COLUMNS
        ],
        GeneratedColumn(
            RATING_COUNT_COLUMN,
            "BIGINT",
            _postgres_rating_count() if pg else _maria_rating_count(),
        ),
        hltb_main_story,
        hltb_main_story.unset_flag,
    ]


def _save_target_layout_type() -> ENUM:
    """The PostgreSQL type behind `save_target_layout`, which the other engines inline."""
    return ENUM(
        *SAVE_TARGET_LAYOUT_VALUES, name=SAVE_TARGET_LAYOUT_ENUM, create_type=False
    )


def drop_save_target_layout_type(conn: sa.Connection) -> None:
    if is_postgresql(conn):
        _save_target_layout_type().drop(conn, checkfirst=True)


NAME_SORT_KEY_CUSTOM_COLUMN = "name_sort_key_custom"

# The stored columns in the catalog, minus `full_path_hash`.
PLAIN_COLUMNS: list[sa.Column[Any]] = [
    sa.Column("is_physical", sa.Boolean(), nullable=False, server_default=sa.false()),
    sa.Column("upc", sa.String(length=64)),
    sa.Column(
        "is_metadata_only", sa.Boolean(), nullable=False, server_default=sa.false()
    ),
    sa.Column("locked_fields", CustomJSON()),
    sa.Column("demozoo_id", sa.Integer()),
    sa.Column("pouet_id", sa.Integer()),
    sa.Column("csdb_id", sa.Integer()),
    sa.Column("demozoo_metadata", CustomJSON()),
    sa.Column("pouet_metadata", CustomJSON()),
    sa.Column("csdb_metadata", CustomJSON()),
    sa.Column("steam_id", sa.Integer()),
    sa.Column(STEAM_METADATA_COLUMN, CustomJSON()),
    sa.Column("title_id", sa.String(length=TITLE_ID_MAX_LENGTH)),
    sa.Column("save_target", sa.String(length=TITLE_ID_MAX_LENGTH)),
    sa.Column(
        SAVE_TARGET_LAYOUT_COLUMN,
        sa.Enum(*SAVE_TARGET_LAYOUT_VALUES, name=SAVE_TARGET_LAYOUT_ENUM),
    ),
    sa.Column(SEARCH_TITLES_COLUMN, sa.Text()),
    sa.Column(MIN_AGE_COLUMN, sa.Integer()),
    sa.Column(
        NAME_SORT_KEY_CUSTOM_COLUMN,
        sa.Boolean(),
        nullable=False,
        server_default=sa.false(),
    ),
    sa.Column("release_types", CustomJSON()),
    # GOG product IDs already pass 1.9 billion, close to the INTEGER ceiling.
    sa.Column("gog_id", sa.BigInteger()),
    sa.Column("gog_metadata", CustomJSON()),
    sa.Column("arcadedb_id", sa.String(length=ARCADEDB_ID_MAX_LENGTH)),
    sa.Column("arcadedb_metadata", CustomJSON()),
    sa.Column("ifdb_id", sa.String(length=IFDB_ID_MAX_LENGTH)),
    sa.Column(IFDB_METADATA_COLUMN, CustomJSON()),
    sa.Column(GENRE_SOURCE_COLUMN, sa.String(length=GENRE_SOURCE_MAX_LENGTH)),
    sa.Column("path_hero", sa.Text()),
    sa.Column("url_hero", sa.Text()),
]


def _plain_column_ddl(conn: sa.Connection, column: sa.Column[Any]) -> str:
    # CreateColumn needs the column bound to a table to render its DDL.
    bound = column._copy()
    sa.Table(TABLE, sa.MetaData(), bound)
    return CreateColumn(bound).compile(dialect=conn.dialect).string


def _full_path_hash_ddl(conn: sa.Connection) -> str:
    """`full_path_hash`, filled for every existing row where the engine allows."""
    # MariaDB evaluates a column-referencing DEFAULT per row during the copy, so
    # 0126 finds the column filled; PostgreSQL and MySQL refuse such a default.
    ddl = f"{FULL_PATH_HASH_COLUMN} VARCHAR({FULL_PATH_HASH_LENGTH})"
    if is_mariadb(conn):
        return f"{ddl} NOT NULL DEFAULT ({full_path_digest_sql(conn)})"
    return ddl


def roms_metadata_view_sql(pg: bool, columns: list[tuple[str, str]]) -> str:
    projections = ",\n    ".join(
        # 0098 exposed player_count as text; kept so later CREATE OR REPLACE
        # VIEW statements on PostgreSQL still match the column's type.
        (
            f"{name}::text AS {alias}"
            if pg and alias == "player_count"
            else f"{name} AS {alias}"
        )
        for name, alias in columns
    )
    return (
        f"CREATE VIEW {VIEW} AS\n"  # nosec B608
        "SELECT\n"
        "    id AS rom_id,\n"
        "    NOW() AS created_at,\n"
        "    NOW() AS updated_at,\n"
        f"    {projections}\n"
        f"FROM {TABLE}"
    )


def _index(
    name: str, columns: list[str], expression: str
) -> tuple[str, list[str], str]:
    return name, columns, f"CREATE INDEX {name} ON {TABLE} ({expression})"


_RANGE_COLUMNS = [
    "generated_average_rating",
    "generated_first_release_date",
    "generated_hltb_main_story",
]

# Copied here so revision 0163 does not change when the model does. MariaDB narrows
# these when a rebuild drops a column they span, so each is restored from this list.
ROM_SEARCH_INDEXES = [
    _index(name, columns, ", ".join(columns))
    for name, columns in (
        (
            "idx_roms_name_sort_key",
            ["name_sort_key", "id", "platform_id", *_RANGE_COLUMNS],
        ),
        (
            "idx_roms_sibling_cover",
            [
                "platform_id",
                "igdb_id",
                "moby_id",
                "ss_id",
                "launchbox_id",
                "ra_id",
                "hasheous_id",
                "tgdb_id",
                "flashpoint_id",
                "steam_id",
                "fs_name_no_ext",
                "generated_primary_region",
                "id",
                *_RANGE_COLUMNS,
            ],
        ),
        (
            "idx_roms_generated_first_release_date",
            ["generated_first_release_date", "id", "name_sort_key"],
        ),
        (
            "idx_roms_generated_average_rating",
            ["generated_average_rating", "id", "name_sort_key"],
        ),
        (
            "idx_roms_hltb_main_story",
            ["generated_hltb_main_story", "id", "name_sort_key"],
        ),
        (
            "idx_roms_platform_name_sort_key",
            ["platform_id", "name_sort_key", "id", *_RANGE_COLUMNS],
        ),
        ("idx_roms_is_physical", ["is_physical", "name_sort_key", "id"]),
        ("idx_roms_ra_id", ["ra_id", "id", "name_sort_key"]),
    )
]


def _generated_column_indexes(
    conn: sa.Connection, *, widen_search_indexes: bool
) -> list[tuple[str, list[str], str]]:
    """(name, columns read, CREATE statement) for every index a rebuild restores."""
    pg = is_postgresql(conn)
    indexes = (
        list(ROM_SEARCH_INDEXES)
        if widen_search_indexes
        else [_index(f"idx_{TABLE}_{c}", [c], c) for c in INDEXED_GENERATED_COLUMNS]
    )
    indexes.append(
        _index(
            f"idx_{TABLE}_{PLAYER_COUNT_COLUMN}",
            [PLAYER_COUNT_COLUMN],
            PLAYER_COUNT_COLUMN,
        )
    )
    for column in SORTABLE_NULLABLE_ROM_COLUMNS:
        flag = rom_unset_flag_column(column)
        # Each spans through to `id`, the gallery's tiebreak: without it
        # PostgreSQL sorts every tie, and unset roms are one tie of everything.
        indexes.append(
            _index(
                rom_sort_index_name(column),
                [flag, column, "id"],
                f"{flag}, {column}, id",
            )
        )
        # MariaDB and MySQL place NULLs last on DESC already, and an index
        # there is ordered the same way. PostgreSQL needs both spelled out.
        if pg:
            indexes.append(
                _index(
                    rom_desc_index_name(column),
                    [column, "id"],
                    f"{column} DESC NULLS LAST, id DESC",
                )
            )
    # It serves the join from `roms_search`, so it lives and dies with that
    # table. PostgreSQL's narrow rows make the join's primary-key reads cheap.
    if not pg and sa.inspect(conn).has_table(RomSearch.__tablename__):
        columns = list(ROMS_SEARCH_COVER_COLUMNS)
        indexes.append(_index(ROMS_SEARCH_COVER_INDEX, columns, ", ".join(columns)))
    return indexes


def _drop_index_sql(conn: sa.Connection, name: str) -> str:
    """DROP INDEX, which PostgreSQL spells without the table."""
    return f"DROP INDEX {name}" if is_postgresql(conn) else f"DROP INDEX {name} ON {TABLE}"  # fmt: skip


def restore_generated_indexes(
    conn: sa.Connection, *, widen_search_indexes: bool = False
) -> None:
    """Create or re-widen every generated-column index the table is missing.

    Matches on the columns spanned rather than the name: a rebuild drops the
    index on PostgreSQL but narrows it on MariaDB and MySQL.

    Args:
        widen_search_indexes: widen the search indexes even if 0163 has not run.
    """
    existing = {
        index["name"]: tuple(c for c in index["column_names"] if c)
        for index in sa.inspect(conn).get_indexes(TABLE)
    }
    present = column_names(conn, TABLE)
    # This index held the sort key alone before 0163, so a wider one means 0163 has run.
    widen = widen_search_indexes or existing.get("idx_roms_name_sort_key") != (
        "name_sort_key",
    )
    for name, columns, create in _generated_column_indexes(
        conn, widen_search_indexes=widen
    ):
        if not set(columns) <= present or existing.get(name) == tuple(columns):
            continue
        if name in existing:
            conn.execute(sa.text(_drop_index_sql(conn, name)))
        conn.execute(sa.text(create))


def _drop_indexes_spanning(conn: sa.Connection, columns: set[str]) -> None:
    """Drop the indexes a DROP COLUMN would otherwise narrow rather than remove."""
    # PostgreSQL drops an index with its column; MariaDB and MySQL keep a
    # composite one over the columns that remain, unique and all.
    if not columns or is_postgresql(conn):
        return
    for index in sa.inspect(conn).get_indexes(TABLE):
        spanned = {name for name in index["column_names"] if name}
        name = index["name"]
        if name and spanned & columns and not spanned <= columns:
            conn.execute(sa.text(_drop_index_sql(conn, name)))


def rebuild_generated_columns(
    conn: sa.Connection,
    *,
    add: list[GeneratedColumn],
    drop: list[str],
    view_columns: list[tuple[str, str]],
) -> None:
    """Swap generated columns in one ALTER TABLE, around the view over them.

    Args:
        add: columns to (re)define; one already present is dropped first.
        drop: columns to remove outright.
        view_columns: what `roms_metadata` projects afterwards.
    """
    pg = is_postgresql(conn)
    present = column_names(conn, TABLE)
    actions = [
        f"DROP COLUMN {name}"
        for name in [column.name for column in add] + drop
        if name in present
    ] + [f"ADD COLUMN {column.ddl}" for column in add]

    _drop_indexes_spanning(conn, {name for name in drop if name in present})
    # The view projects columns being dropped, so it goes first.
    conn.execute(sa.text(f"DROP VIEW IF EXISTS {VIEW}"))
    conn.execute(sa.text(f"ALTER TABLE {TABLE}\n" + ",\n".join(actions)))  # nosec B608
    restore_generated_indexes(conn)
    conn.execute(sa.text(roms_metadata_view_sql(pg, view_columns)))


def ensure_roms_columns(conn: sa.Connection) -> None:
    """Add every column of this module the table lacks, in one ALTER TABLE."""
    pg = is_postgresql(conn)
    present = {column["name"]: column for column in sa.inspect(conn).get_columns(TABLE)}

    missing_plain = [column for column in PLAIN_COLUMNS if column.name not in present]
    missing_generated = [
        column for column in generated_columns(pg) if column.name not in present
    ]
    # The engine reports a generated column's expression, so an outdated chain is
    # recognisable by the late provider or `genre_source` it does not read yet.
    outdated = [
        column
        for column in provider_fed_columns(pg, current=True)
        if column.name in present
        and any(
            source in column.expression
            and not _reads_source(present[column.name], source)
            for source in (*_LATE_SOURCES, GENRE_SOURCE_COLUMN)
        )
    ]
    player_count_outdated = PLAYER_COUNT_COLUMN in present and (
        _counts_unrated_as_single_player(present[PLAYER_COUNT_COLUMN])
        or not _reads_source(present[PLAYER_COUNT_COLUMN], ARCADEDB_METADATA_COLUMN)
    )
    if player_count_outdated:
        outdated.append(player_count_column(pg))

    actions = [f"DROP COLUMN {column.name}" for column in outdated]
    actions += [
        f"ADD COLUMN {_plain_column_ddl(conn, column)}" for column in missing_plain
    ]
    if FULL_PATH_HASH_COLUMN not in present:
        actions.append(f"ADD COLUMN {_full_path_hash_ddl(conn)}")
    actions += [f"ADD COLUMN {column.ddl}" for column in outdated + missing_generated]

    if actions:
        if pg and any(c.name == SAVE_TARGET_LAYOUT_COLUMN for c in missing_plain):
            _save_target_layout_type().create(conn, checkfirst=True)
        if pg and outdated + missing_generated:
            conn.execute(sa.text(POSTGRES_GOG_AGE_RATINGS_FN))
        # PostgreSQL will not drop a column the view projects.
        if outdated:
            conn.execute(sa.text(f"DROP VIEW IF EXISTS {VIEW}"))
        conn.execute(
            sa.text(f"ALTER TABLE {TABLE}\n" + ",\n".join(actions))
        )  # nosec B608

    # Outside the block above so a replay after a run that died mid-ALTER
    # still indexes the columns it did add.
    restore_generated_indexes(conn)

    if player_count_outdated:
        refresh_facet_player_counts(conn)

    # Outside the block above so a run that died between the ALTER and this
    # statement gets its view back on the replay.
    if not sa.inspect(conn).has_table(VIEW):
        conn.execute(sa.text(roms_metadata_view_sql(pg, ROMS_METADATA_VIEW_COLUMNS)))

    # The digest default only exists to fill the copy; the model has none. A
    # run that died between the two statements finishes here on the replay.
    if has_server_default(conn, FULL_PATH_HASH_COLUMN):
        conn.execute(
            sa.text(
                f"ALTER TABLE {TABLE} ALTER COLUMN {FULL_PATH_HASH_COLUMN} DROP DEFAULT"
            )
        )


def drop_roms_columns(conn: sa.Connection) -> None:
    """Remove every column this module adds, in one ALTER TABLE.

    The reverse of `ensure_roms_columns`, for 0108's downgrade.
    """
    pg = is_postgresql(conn)
    present = {column["name"]: column for column in sa.inspect(conn).get_columns(TABLE)}

    # Generated columns go first: PostgreSQL will not drop a column one reads.
    owned = [
        *[c.name for c in generated_columns(pg) if c.name not in INHERITED_COLUMNS],
        *[c.name for c in PLAIN_COLUMNS],
        FULL_PATH_HASH_COLUMN,
    ]
    drop = [name for name in owned if name in present]
    restored = [
        column
        for column in provider_fed_columns(pg, current=False)
        if column.name in INHERITED_COLUMNS
        and column.name in present
        and any(_reads_source(present[column.name], source) for source in _LATE_SOURCES)
    ]
    player_count_current = (
        PLAYER_COUNT_COLUMN in present
        and not _counts_unrated_as_single_player(present[PLAYER_COUNT_COLUMN])
    )
    if player_count_current:
        restored.append(player_count_column(pg, legacy=True))

    if drop or restored:
        rebuild_generated_columns(
            conn,
            add=restored,
            drop=drop,
            view_columns=[
                projection
                for projection in ROMS_METADATA_VIEW_COLUMNS
                if projection[0] in present and projection[0] not in drop
            ],
        )
    if player_count_current:
        refresh_facet_player_counts(conn)
    _drop_sort_indexes(conn)
    drop_save_target_layout_type(conn)
    if pg:
        conn.execute(sa.text(DROP_POSTGRES_GOG_AGE_RATINGS_FN))


def _drop_sort_indexes(conn: sa.Connection) -> None:
    """Remove the sort indexes, which outlive the columns they were added for.

    A descending one reads an inherited column, so nothing above drops it.
    """
    existing = {index["name"] for index in sa.inspect(conn).get_indexes(TABLE)}
    for column in SORTABLE_NULLABLE_ROM_COLUMNS:
        for name in (rom_sort_index_name(column), rom_desc_index_name(column)):
            if name in existing:
                conn.execute(sa.text(_drop_index_sql(conn, name)))


def _reads_source(column: ReflectedColumn, source: str) -> bool:
    """Whether a reflected generated column already has `source` in its chain."""
    # A column the engine did not report as generated counts as not reading
    # it, so `ensure_roms_columns` rebuilds it rather than raising.
    computed = column.get("computed")
    return computed is not None and source in computed.get("sqltext", "")


def _counts_unrated_as_single_player(column: ReflectedColumn) -> bool:
    """Whether a reflected player count still uses 0098's chain, which reads "1" for no count."""
    # The current chain reads each source twice, and 0098's reads it once.
    computed = column.get("computed")
    return computed is None or computed.get("sqltext", "").count(
        "player_count"
    ) < 2 * len(_PLAYER_COUNT_SOURCES)


def refresh_facet_player_counts(conn: sa.Connection) -> None:
    """Copy the player count into `roms_facets`, since its triggers do not fire on a table rebuild."""
    current = f"{TABLE}.{PLAYER_COUNT_COLUMN}"
    mirrored = f"{FACETS_TABLE}.player_count"
    if is_postgresql(conn):
        differs = f"{current} IS DISTINCT FROM {mirrored}"
    else:
        # Compare bytes, since `<>` errors when the two tables use different collations.
        differs = f"NOT (CAST({current} AS BINARY) <=> CAST({mirrored} AS BINARY))"
    conn.execute(
        sa.text(
            f"UPDATE {FACETS_TABLE} SET player_count = ("  # nosec B608
            f"SELECT {current} FROM {TABLE} WHERE {TABLE}.id = {FACETS_TABLE}.rom_id"
            f") WHERE EXISTS (SELECT 1 FROM {TABLE} "
            f"WHERE {TABLE}.id = {FACETS_TABLE}.rom_id AND {differs})"
        )
    )


def has_server_default(conn: sa.Connection, column: str) -> bool:
    """Whether `column` still has a server default; only MariaDB is ever given one."""
    # information_schema rather than the inspector, which drops an expression
    # default it cannot parse.
    if not is_mariadb(conn):
        return False
    return bool(
        conn.execute(
            sa.text(
                "SELECT COLUMN_DEFAULT IS NOT NULL FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table "
                "AND COLUMN_NAME = :column"
            ),
            {"table": TABLE, "column": column},
        ).scalar()
    )
