import functools
import json
import re
import secrets
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from itertools import batched
from types import SimpleNamespace
from typing import Any, Literal, NamedTuple
from typing import cast as typing_cast

from redis.exceptions import WatchError
from sqlalchemy import (
    ColumnExpressionArgument,
    DateTime,
    Enum,
    Integer,
    Row,
    SQLColumnExpression,
    String,
    Subquery,
    Text,
    and_,
    case,
    cast,
    delete,
    event,
    false,
    func,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import literal, not_, or_, select, true, union, update
from sqlalchemy.dialects import mysql as sa_mysql
from sqlalchemy.dialects import postgresql as sa_pg
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import (
    ColumnProperty,
    Mapper,
    QueryableAttribute,
    Session,
    joinedload,
    load_only,
    raiseload,
    selectinload,
    undefer,
)
from sqlalchemy.orm.interfaces import ORMOption
from sqlalchemy.sql.dml import Insert
from sqlalchemy.sql.elements import ColumnElement, UnaryExpression
from sqlalchemy.sql.selectable import Select

from adapters.services.sigil import SIGIL_FILE_COLUMNS
from config.config_manager import config_manager as cm
from decorators.database import INJECTED_SESSION, begin_session
from exceptions.database_exceptions import RomFileOwnerChangedError
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database.roms.rom_filters import (
    NO_STATUS,
    ROM_FILTER_SPECS,
    FilterKind,
    RomFilterParams,
    RomFiltersDict,
    RomFilterSpec,
)
from handler.filesystem.roms_handler import rom_file_unchanged
from handler.redis_handler import sync_cache
from handler.snapshots.file_key import FileKey
from logger.logger import log
from models.assets import Save, Screenshot, State
from models.base import PRERELEASE_FILENAME_TAGS, compute_file_name_parts
from models.collection import Collection, CollectionRom, SmartCollection
from models.music import MusicFavoriteTrack, MusicPlaylistTrack
from models.platform import Platform
from models.rom import (
    ALTERNATIVE_NAME_SOURCES,
    IDENTITY_KEY_SOURCE_COLUMNS,
    METADATA_SOURCE_FACET_COLUMNS,
    ROM_IS_IDENTIFIED,
    ROM_VISIBILITY_COLUMNS,
    SEARCH_TITLE_COLUMNS,
    TOP_LEVEL_FILE_CLAUSE,
    Rom,
    RomDeletionTarget,
    RomFacets,
    RomFile,
    RomFileCategory,
    RomFileDocMeta,
    RomFileUser,
    RomIdentityKey,
    RomInstallTarget,
    RomMetadata,
    RomNote,
    RomSearch,
    RomSiblingGroup,
    RomUser,
    RomUserStatus,
    RomVisibility,
    RomVisibilityLabel,
    SiblingRom,
    TrackMeta,
    alternative_name_metadata,
    compute_full_path_hash,
    compute_name_sort_key,
    compute_search_titles,
    rom_without_file,
)
from models.steam_library import SteamLibraryEntry
from utils import get_version
from utils.age_ratings import MIN_AGE_SOURCE_COLUMNS, compute_min_age
from utils.arcade_platforms import PLAYABLE_ARCADE_SET_PLATFORMS
from utils.database import (
    ROMS_SEARCH_COVER_INDEX,
    SORTABLE_NULLABLE_ROM_COLUMNS,
    epoch_ms_in_ranges,
    is_non_blank,
    is_postgresql,
    release_day_ranges,
    rom_unset_flag_column,
    year_range_ms,
)
from utils.facets import facet_names
from utils.fulltext import (
    FULLTEXT_TOKEN_REGEX,
    fulltext_settings,
    split_fulltext_words,
)
from utils.media_types import ALLOWED_IMAGE_EXTENSIONS, ALLOWED_VIDEO_EXTENSIONS
from utils.platform_slugs import UniversalPlatformSlug as UPS
from utils.release_types import RELEASE_TYPE_SOURCE_COLUMNS, compute_release_types
from utils.sql_dialect import (
    Analyze,
    DialectCase,
    exact_equals,
    force_index_on_mysql,
    fulltext_match,
    json_array_contains_all,
    json_array_contains_any,
    json_array_contains_value,
    nulls_last,
    optimizer_hint_on_mysql,
    straight_join_on_mysql,
)
from utils.title_folding import SEARCH_TITLE_SEPARATOR, fold_search_title

from .base_handler import DBBaseHandler, affected_rows, sync_engine
from .roms import sibling_groups
from .roms.gallery_buckets import (
    BUCKETED_SORT_KEYS,
    PLATFORM_KEY,
    SortBucket,
    sort_bucket,
    splits_by_local_year,
)
from .roms.sibling_groups import sibling_group_key
from .snapshots_handler import link_channels_to_keys, move_channels

type RomSelect = Select[Rom]

# Carries the column a grouped query orders by when it isn't the sort key's own.
_GROUP_SORT_COLUMN_OPTION = "romm_group_sort_column"

EJS_SUPPORTED_PLATFORMS = [
    UPS._3DO,
    UPS.AMIGA,
    UPS.AMIGA_CD,
    UPS.AMIGA_CD32,
    *sorted(PLAYABLE_ARCADE_SET_PLATFORMS),
    UPS.NEOGEOAES,
    UPS.NEOGEOMVS,
    UPS.ATARI2600,
    UPS.ATARI5200,
    UPS.ATARI7800,
    UPS.C_PLUS_4,
    UPS.CPET,
    UPS.C64,
    UPS.C128,
    UPS.COLECOVISION,
    UPS.JAGUAR,
    UPS.LYNX,
    UPS.DOOM,
    UPS.DOS,
    UPS.NEO_GEO_POCKET,
    UPS.NEO_GEO_POCKET_COLOR,
    UPS.NES,
    UPS.FAMICOM,
    UPS.FDS,
    UPS.N64,
    UPS.N64DD,
    UPS.NDS,
    UPS.NINTENDO_DSI,
    UPS.GB,
    UPS.GBA,
    UPS.GBC,
    UPS.PC_FX,
    UPS.PHILIPS_CD_I,
    UPS.PSX,
    UPS.PSP,
    UPS.SEGACD,
    UPS.SEGA32,
    UPS.GENESIS,
    UPS.SMS,
    UPS.GAMEGEAR,
    UPS.SATURN,
    UPS.SNES,
    UPS.SFAM,
    UPS.TG16,
    UPS.VIC_20,
    UPS.VIRTUALBOY,
    UPS.WONDERSWAN,
    UPS.WONDERSWAN_COLOR,
]

RUFFLE_SUPPORTED_PLATFORMS = [
    UPS.BROWSER,
]

# A term reaches the hash columns only when it is hex of exactly a digest
# length, so an ordinary name search builds no hash SQL at all. Hashes are
# stored lowercase, which keeps the lookup an indexed equality.
HEX_DIGEST_REGEX = re.compile(r"[0-9a-fA-F]+")

# Primary keys offered per round trip when picking a random rom. Sixteen
# lands a hit ~99% of the time on a library occupying a quarter of its id
# range, which is what deletions leave behind on a long-lived instance.
RANDOM_ID_SAMPLE_SIZE = 16

# CRC32 (8), MD5 and RetroAchievements (32), SHA-1 (40).
ROM_HASH_COLUMNS_BY_DIGEST_LENGTH: dict[int, tuple[QueryableAttribute[Any], ...]] = {
    8: (Rom.crc_hash,),
    32: (Rom.md5_hash, Rom.ra_hash),
    40: (Rom.sha1_hash,),
}

# Multi-file games (multi-disc, multi-track) keep their hashes per file, which
# is the hash a user has in hand. `chd_sha1_hash` is the uncompressed disc's
# digest, the one datfiles publish for a CHD.
ROM_FILE_HASH_COLUMNS_BY_DIGEST_LENGTH: dict[
    int, tuple[QueryableAttribute[Any], ...]
] = {
    8: (RomFile.crc_hash,),
    32: (RomFile.md5_hash, RomFile.ra_hash),
    40: (RomFile.sha1_hash, RomFile.chd_sha1_hash),
}

# Every column here is indexed on `roms`, so the sort key needs no join to
# the view.
ROM_METADATA_ORDER_COLUMNS: dict[str, QueryableAttribute[Any]] = {
    "first_release_date": Rom.generated_first_release_date,
    "average_rating": Rom.generated_average_rating,
    "player_count": Rom.generated_player_count,
    "hltb_main_story": Rom.generated_hltb_main_story,
}

# Keyed by the column each flag stands in for. `idx_roms_<column>_sort` spans
# the flag, the value and the `id` tiebreak, so the ascending sort reads the
# whole ordering out of an index.
ROM_UNSET_SORT_FLAGS: dict[str, QueryableAttribute[Any]] = {
    column: getattr(Rom, rom_unset_flag_column(column))
    for column in SORTABLE_NULLABLE_ROM_COLUMNS
}


def _nulls_last_ordering(
    sort_key: SQLColumnExpression[Any], descending: bool
) -> tuple[ColumnExpressionArgument[bool] | None, ColumnElement[Any]]:
    """NULL sort keys land last on every engine.

    Returns:
        A leading unset term (or None) and the directed sort clause.
    """
    if not descending:
        # A materialized flag lets the ascending sort read out of an index; a
        # key without one (rom_user, the view, a grouped aggregate) costs a sort.
        flag = ROM_UNSET_SORT_FLAGS.get(getattr(sort_key, "key", ""))
        if flag is not None:
            return flag, sort_key.asc()
    return None, nulls_last(sort_key, descending)


# What a gallery search matches: each ROM's folded name, aliases and filename.
SEARCH_TITLES = RomSearch.titles

# A shorter word matches most of a library anywhere in a title, so it matches
# the start of a word instead, and a one-word search that short isn't ranked,
# which would sort every match instead of walking the name index.
SEARCH_RANK_MIN_LENGTH = 3

# What can come right before a word in the titles: the start of a title, a
# space, or the punctuation that opens a tag or joins a filename's words.
SEARCH_WORD_BOUNDARIES = (SEARCH_TITLE_SEPARATOR, " ", "(", "[", "-", "_", ".")


def _word_like(word: str) -> ColumnElement[bool]:
    """Whether the titles hold the folded `word`, at the start of a word when it is short."""
    if len(word) >= SEARCH_RANK_MIN_LENGTH:
        return SEARCH_TITLES.contains(word, autoescape=True)
    return or_(
        *(
            SEARCH_TITLES.contains(f"{boundary}{word}", autoescape=True)
            for boundary in SEARCH_WORD_BOUNDARIES
        )
    )


def _fulltext_match(boolean_query: str) -> ColumnElement[Any]:
    """A MariaDB/MySQL FULLTEXT match of the titles."""
    return fulltext_match(SEARCH_TITLES.expression, boolean_query=boolean_query)


def _of_this_rom(value: ColumnElement[int]) -> ColumnElement[int]:
    """`value`, computed from the outer query's ROM's titles; 0 if it has none."""
    # A lookup by primary key in the narrow table, so a sort never reads `roms`.
    looked_up = select(value).where(RomSearch.rom_id == Rom.id).scalar_subquery()
    return func.coalesce(looked_up, 0)


def _search_terms(search_term: str) -> list[str]:
    """The `|`-separated alternatives of a search, blanks dropped."""
    return [term for term in (part.strip() for part in search_term.split("|")) if term]


def _regex_literal(text: str) -> str:
    """`text` as a regex that matches it literally, on both engines."""
    # Both engines' dialects read a backslash before a non-alphanumeric
    # character as that character.
    return "".join(char if char.isalnum() else f"\\{char}" for char in text)


def _name_starts_with(title: str) -> ColumnElement[bool]:
    """Whether the folded name in the titles starts with `title`, ending a word there."""
    sep = SEARCH_TITLE_SEPARATOR
    # The name comes first, so it is the title the column starts with.
    starts = SEARCH_TITLES.startswith(f"{sep}{title}", autoescape=True)
    # A title ending in punctuation has already ended its word.
    if not title[-1].isalnum():
        return starts
    # The LIKE narrows the rows the regex reads.
    return and_(
        starts,
        SEARCH_TITLES.regexp_match(f"^{sep}{_regex_literal(title)}[^[:alnum:]]"),
    )


def _search_rank(terms: Sequence[str]) -> ColumnElement[int]:
    """2 when the name, an alias or the filename equals a term, 1 when the name starts with one, else 0."""
    sep = SEARCH_TITLE_SEPARATOR
    folded = [title for term in terms if (title := fold_search_title(term))]
    exact = or_(
        *(
            SEARCH_TITLES.contains(f"{sep}{title}{sep}", autoescape=True)
            for title in folded
        )
    )
    prefix = or_(*(_name_starts_with(title) for title in folded))
    return _of_this_rom(case((exact, 2), (prefix, 1), else_=0))


def _search_relevance(phrases: Sequence[str]) -> ColumnElement[int]:
    """1 when the name, an alias or the filename holds a phrase, words in order, else 0."""
    # A FULLTEXT phrase MATCH would cost an index lookup per matched row, phrase
    # or not; LIKE only reads the row the filter already found.
    holds_a_phrase = or_(
        *(SEARCH_TITLES.contains(phrase, autoescape=True) for phrase in phrases)
    )
    return _of_this_rom(case((holds_a_phrase, 1), else_=0))


# (column, the columns it is computed from, how) for the `roms` columns a
# mapper event keeps in sync, which `update_rom` has to recompute itself.
_DERIVED_ROM_COLUMNS: tuple[
    tuple[str, tuple[str, ...], Callable[[Mapping[str, Any]], Any]], ...
] = (
    ("min_age", MIN_AGE_SOURCE_COLUMNS, compute_min_age),
    ("release_types", RELEASE_TYPE_SOURCE_COLUMNS, compute_release_types),
)

# Filter dropdowns read the narrow `roms_facets` mirror instead of `roms`,
# whose rows carry the raw metadata blobs. Keys are `RomFiltersDict` fields.
_FILTER_JSON_COLUMNS = {
    "genres": RomFacets.genres,
    "franchises": RomFacets.franchises,
    "collections": RomFacets.collections,
    "companies": RomFacets.companies,
    "publishers": RomFacets.publishers,
    "developers": RomFacets.developers,
    "game_modes": RomFacets.game_modes,
    "age_ratings": RomFacets.age_ratings,
    "regions": RomFacets.regions,
    "languages": RomFacets.languages,
    "tags": RomFacets.tags,
    "release_types": RomFacets.release_types,
}
# Cast to text in SQL: PostgreSQL's driver would otherwise decode JSONB itself.
_FILTER_VALUES_SELECT = select(
    *(cast(column, Text) for column in _FILTER_JSON_COLUMNS.values()),
    RomFacets.player_count,
    RomFacets.platform_id,
)


# Filter rows stream in batches of this size; MySQL's driver still buffers them.
_FILTER_VALUES_BATCH_SIZE = 5000

# A `rom_user` INSERT binds a parameter per column per row, and PostgreSQL
# refuses a statement with more than 65535.
_ROM_USER_WRITE_BATCH_SIZE = 1000

_ROM_FILES_PAGE_SIZE = 2000

# Statuses only the user sets, which the RetroAchievements sync never replaces.
_USER_OWNED_ROM_USER_STATUSES = (RomUserStatus.RETIRED, RomUserStatus.NEVER_PLAYING)

# The strings the status column binds: each status's value or its member name.
_ROM_USER_STATUS_NAMES = frozenset(
    {*(status.value for status in RomUserStatus), *RomUserStatus.__members__}
)


# Cached gallery sidecars (filter values, letter index, id list) so they
# aren't recomputed on every gallery request
ROM_FILTERS_CACHE_VERSION_KEY = "filter_values:ver"
ROM_FILTERS_CACHE_TTL = 60 * 60 * 24 * 7  # 7 days
ROM_FILTERS_CACHE_SCHEMA_VERSION = get_version().replace(".", "_")

# Columns copied from a scanned (transient) RomFile onto its database row.
ROM_FILE_SCANNED_COLUMNS = (
    "file_name",
    "file_path",
    "file_size_bytes",
    "last_modified",
    "crc_hash",
    "md5_hash",
    "sha1_hash",
    "ra_hash",
    "chd_sha1_hash",
    "title_id",
    "title_version",
    "converto_read_at",
    *SIGIL_FILE_COLUMNS,
    "archive_members",
    "category",
)

TRACK_META_SCANNED_COLUMNS = (
    "title",
    "artist",
    "album",
    "genre",
    "year",
    "track",
    "disc",
    "duration_seconds",
    "has_embedded_cover",
    "cover_path",
)


@functools.cache
def _nullable_columns(model: type) -> frozenset[str]:
    mapper: Mapper[Any] = sa_inspect(model)
    return frozenset(c.key for c in mapper.columns if c.nullable)


def _copy_scanned_columns(
    source: RomFile | TrackMeta,
    target: RomFile | TrackMeta,
    columns: Sequence[str],
    model: type,
    keep_when_unset: frozenset[str] = frozenset(),
) -> None:
    """Copy scanned values onto a row, writing only the columns that changed.

    A column left unset on the scanned row reads as None, and the model default
    only applies on insert, so writing it through would break the NOT NULL
    columns on the update path. `keep_when_unset` extends that protection to
    nullable columns the scanner doesn't own.
    """
    for column in columns:
        value = getattr(source, column)
        if value is None and (
            column in keep_when_unset or column not in _nullable_columns(model)
        ):
            continue
        if getattr(target, column) != value:
            setattr(target, column, value)


class SyncedRomFiles(NamedTuple):
    files: list[RomFile]
    orphaned_cover_paths: list[str]


def _rom_file_content_key(rom_file: RomFile) -> tuple[str, str, str] | None:
    """Identity of a file by content, or None when it can't be identified.

    All three hashes are required, mirroring `get_matching_missing_rom`: a
    partial match is not strong enough to move a row onto a different file.
    """
    if not (rom_file.crc_hash and rom_file.md5_hash and rom_file.sha1_hash):
        return None
    return (rom_file.crc_hash, rom_file.md5_hash, rom_file.sha1_hash)


def _same_content(row: RomFile, scanned: RomFile) -> bool:
    """Whether a rescanned file still holds the bytes its row was written from."""
    content_key = _rom_file_content_key(scanned)
    stored_key = _rom_file_content_key(row)
    # Fresh hashes outrank a size and mtime a copy can preserve.
    if content_key is not None and stored_key is not None:
        return content_key == stored_key
    return scanned.last_modified is not None and rom_file_unchanged(
        row,
        size=scanned.file_size_bytes,
        mtime=scanned.last_modified,
        hashable=False,
    )


def _cache_value_to_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


def _cache_version(key: str) -> str:
    return _cache_value_to_str(sync_cache.get(key)) or "0"


def _filter_values_cache_version() -> str:
    return _cache_version(ROM_FILTERS_CACHE_VERSION_KEY)


def _filter_values_cache_keys_key(version: str) -> str:
    return f"filter_values:keys:v{version}"


def _user_sort_version_key(user_id: int) -> str:
    return f"sidecar:user_ver:{user_id}"


def _user_sibling_version_key(user_id: int) -> str:
    return f"sidecar:user_sib_ver:{user_id}"


def user_sort_cache_version(user_id: int) -> str:
    """Version component for one user's RomUser-sorted sidecar cache keys."""
    return _cache_version(_user_sort_version_key(user_id))


def user_sibling_cache_version(user_id: int) -> str:
    """Version component for one user's grouped sidecar cache keys, moved
    only by main-sibling picks."""
    return _cache_version(_user_sibling_version_key(user_id))


def _sidecar_redis_key(prefix: str, cache_key: str, version: str) -> str:
    """Every gallery sidecar key shares this shape, so none can omit the schema version."""
    return f"{prefix}:{ROM_FILTERS_CACHE_SCHEMA_VERSION}:{cache_key}:v{version}"


def _filter_values_redis_key(cache_key: str, version: str) -> str:
    return _sidecar_redis_key("filter_values", cache_key, version)


def _char_index_redis_key(cache_key: str, version: str) -> str:
    return _sidecar_redis_key("char_index", cache_key, version)


def _is_lexical(column: Any) -> bool:
    """Whether first-letter positions can index a result ordered by `column`."""
    # `Enum` subclasses `String`, but the database orders native enums by
    # declaration order.
    return isinstance(column.type, (String, Text)) and not isinstance(column.type, Enum)


def _rom_id_index_redis_key(cache_key: str, version: str) -> str:
    return _sidecar_redis_key("rom_id_list", cache_key, version)


# Bounds the arguments of each RPUSH that writes a cached id list.
ROM_ID_LIST_PUSH_CHUNK = 10_000


def _store_versioned_id_list(redis_key: str, version: str, ids: list[int]) -> None:
    """Like `_store_versioned_cache`, as a Redis list a page can range over.

    An empty list is not stored, since Redis has no empty list to tell it from a miss.
    """
    if not ids:
        return
    version_keys_set = _filter_values_cache_keys_key(version)
    with sync_cache.pipeline() as pipe:
        try:
            pipe.watch(ROM_FILTERS_CACHE_VERSION_KEY)
            current_version = (
                _cache_value_to_str(pipe.get(ROM_FILTERS_CACHE_VERSION_KEY)) or "0"
            )
            if current_version != version:
                pipe.unwatch()
            else:
                pipe.multi()
                pipe.delete(redis_key)
                for start in range(0, len(ids), ROM_ID_LIST_PUSH_CHUNK):
                    pipe.rpush(redis_key, *ids[start : start + ROM_ID_LIST_PUSH_CHUNK])
                pipe.expire(redis_key, ROM_FILTERS_CACHE_TTL)
                pipe.sadd(version_keys_set, redis_key)
                pipe.expire(version_keys_set, ROM_FILTERS_CACHE_TTL)
                pipe.execute()
        except WatchError:
            pass


def _store_versioned_cache(redis_key: str, version: str, result: Any) -> None:
    version_keys_set = _filter_values_cache_keys_key(version)
    with sync_cache.pipeline() as pipe:
        try:
            pipe.watch(ROM_FILTERS_CACHE_VERSION_KEY)
            current_version = (
                _cache_value_to_str(pipe.get(ROM_FILTERS_CACHE_VERSION_KEY)) or "0"
            )
            if current_version != version:
                pipe.unwatch()
            else:
                pipe.multi()
                pipe.set(redis_key, json.dumps(result), ex=ROM_FILTERS_CACHE_TTL)
                pipe.sadd(version_keys_set, redis_key)
                pipe.expire(version_keys_set, ROM_FILTERS_CACHE_TTL)
                pipe.execute()
        except WatchError:
            pass


def _representative_order(
    *,
    is_main_sibling: ColumnElement[Any] | QueryableAttribute[Any] | None,
    prerelease_rank: ColumnElement[Any],
    region_rank: ColumnElement[Any],
    fs_name_no_ext: ColumnElement[Any] | QueryableAttribute[Any],
    rom_id: ColumnElement[Any] | QueryableAttribute[Any],
) -> list[ColumnElement[Any]]:
    """Order a group's versions by the user's pick, then a full release, then the
    configured region priority, then the filename, then the id.
    """
    order: list[ColumnElement[Any]] = [
        prerelease_rank.asc(),
        region_rank.asc(),
        fs_name_no_ext.asc(),
        # Versions often share a filename stem, and an open tie lets the
        # representative change from one query to the next.
        rom_id.asc(),
    ]
    if is_main_sibling is not None:
        # NULL (no rom_user row) sorts with false, after the picked version.
        order.insert(0, func.coalesce(cast(is_main_sibling, Integer), 0).desc())
    return order


def _region_rank() -> ColumnElement[Any]:
    """Rank a rom by where its region sits in the configured region priority.

    Reads the generated scalar rather than the `regions` JSON so the dedup
    window stays inside idx_roms_sibling_cover. Roms whose region is not in the
    list rank last, so a Japan-only release still wins a group of one.
    """
    # Imported here because handler.filesystem and handler.metadata import each
    # other, and reaching filesystem first from this module trips the cycle.
    from handler.filesystem.base_handler import region_ranks_for_priority

    ranks = region_ranks_for_priority(cm.get_config().SCAN_REGION_PRIORITY)
    if not ranks:
        return literal(0)

    return case(
        ranks,
        value=Rom.generated_primary_region,
        else_=max(ranks.values()) + 1,
    )


# "(" then any tag, so "(Demo)", "(Beta 2)" and "(Prototype)" match and a title that
# merely contains "demo" does not.
_PRERELEASE_PATTERN = (
    rf"\(({'|'.join(re.escape(tag) for tag in PRERELEASE_FILENAME_TAGS)})"
)


def _prerelease_rank() -> ColumnElement[Any]:
    """Rank pre-release dumps after full releases within a sibling group."""
    # The filename: `tags` keeps the dumper's casing and the covering index lacks it.
    # One regex beats a LOWER() per ILIKE on MariaDB; PostgreSQL's ILIKEs are faster.
    is_prerelease = DialectCase(
        postgresql=or_(
            *[Rom.fs_name_no_ext.ilike(f"%({tag}%") for tag in PRERELEASE_FILENAME_TAGS]
        ),
        mysql=Rom.fs_name_no_ext.regexp_match(_PRERELEASE_PATTERN, flags="i"),
    )
    return case((is_prerelease, 1), else_=0)


# The RomUser column types whose MIN/MAX matches ORDER BY semantics on every
# dialect; enum and boolean keys stay on the representative.
_GROUP_SORT_AGGREGATE_TYPES = (DateTime, Integer)


class _GallerySortKey(NamedTuple):
    column: QueryableAttribute[Any]
    source: Literal["rom", "rom_user", "rom_metadata"]
    # Nullable keys get the NULLS LAST treatment; an indexed Rom column is
    # sorted as-is.
    nullable: bool = False


def _mapped_sort_column(model: type, order_by: str) -> QueryableAttribute[Any] | None:
    """The mapped column `order_by` names on `model`, or None for non-columns."""
    attr = getattr(model, order_by, None)
    if isinstance(attr, QueryableAttribute) and isinstance(
        attr.property, ColumnProperty
    ):
        return attr
    return None


def _rom_user_not_hidden() -> ColumnElement[bool]:
    """NULL-safe visibility check; a missing rom_user row counts as visible."""
    return or_(RomUser.hidden.is_(False), RomUser.hidden.is_(None))


def _zero_unset_folded(column: Any) -> Any:
    """NULLIF folds the marked zero-as-unset metrics into the NULL bucket."""
    if getattr(column, "info", {}).get("zero_is_unset"):
        return func.nullif(column, 0)
    return column


def _resolve_gallery_sort_key(order_by: str, user_id: int | None) -> _GallerySortKey:
    """Map a gallery `order_by` name to its sort column and source table."""
    rom_column = _mapped_sort_column(Rom, order_by)
    if user_id and rom_column is None:
        rom_user_column = _mapped_sort_column(RomUser, order_by)
        if rom_user_column is not None:
            return _GallerySortKey(rom_user_column, "rom_user", nullable=True)
    if order_by in ROM_METADATA_ORDER_COLUMNS:
        column = ROM_METADATA_ORDER_COLUMNS[order_by]
        # The player count has no unset flag, so putting its NULLs last needs a
        # sort that its index cannot serve.
        return _GallerySortKey(
            column,
            "rom",
            nullable=column.key in SORTABLE_NULLABLE_ROM_COLUMNS
            or column is Rom.generated_player_count,
        )
    if rom_column is None:
        metadata_column = _mapped_sort_column(RomMetadata, order_by)
        if metadata_column is not None:
            return _GallerySortKey(metadata_column, "rom_metadata", nullable=True)

    column = rom_column if rom_column is not None else Rom.name
    # Use indexed `name_sort_key` to have fast access to names without the
    # leading articles `sorting.articles` names. The key is derived from
    # `name` at write time, or holds a custom override when one is set.
    if column is Rom.name:
        column = Rom.name_sort_key
    return _GallerySortKey(column, "rom")


def sorts_by_rom_user_column(order_by: str, user_id: int) -> bool:
    """True when this sort key resolves to a per-user RomUser column."""
    return _resolve_gallery_sort_key(order_by, user_id).source == "rom_user"


# Default for a `query` parameter that with_details and with_simple_details fill before the body runs.
INJECTED_ROM_QUERY = typing_cast(RomSelect, None)


def _rom_card_loaders(
    *,
    files: bool = True,
    file_meta: bool = True,
    file_stats: bool = True,
    siblings: bool = True,
    notes: bool = True,
) -> list[ORMOption]:
    """The loads `SimpleRomSchema` reads, each optional part switched by its flag."""
    options: list[ORMOption] = [
        selectinload(Rom.platform),
        selectinload(Rom.rom_users).options(
            raiseload(RomUser.rom), raiseload(RomUser.user)
        ),
        selectinload(Rom.metadatum).options(raiseload(RomMetadata.rom)),
    ]
    if files:
        rom_backref = joinedload(RomFile.rom).load_only(Rom.fs_path, Rom.fs_name)
        options.append(
            selectinload(Rom.files).options(
                rom_backref,
                selectinload(RomFile.track_meta),
                selectinload(RomFile.doc_meta),
            )
            if file_meta
            else selectinload(Rom.files).options(rom_backref)
        )
    if file_stats:
        options += [
            undefer(Rom.multi_file),
            undefer(Rom.top_level_file_count),
            undefer(Rom.has_soundtrack),
            undefer(Rom.is_easyrpg_game),
            undefer(Rom.has_jsdos_bundle),
        ]
    if siblings:
        options.append(
            selectinload(Rom.sibling_roms).options(
                raiseload(Rom.platform),
                raiseload(Rom.metadatum),
                # is_main_sibling needs each sibling's RomUser (`lazy="raise"`).
                selectinload(Rom.rom_users).options(
                    raiseload(RomUser.rom), raiseload(RomUser.user)
                ),
                load_only(
                    *ROM_VISIBILITY_COLUMNS,
                    Rom.name,
                    Rom.fs_name_no_tags,
                    Rom.fs_name_no_ext,
                ),
            )
        )
    if notes:
        options.append(selectinload(Rom.notes))
    return options


def with_details[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        kwargs["query"] = select(Rom).options(
            *_rom_card_loaders(),
            selectinload(Rom.saves).options(
                raiseload(Save.rom),
                raiseload(Save.user),
            ),
            selectinload(Rom.states).options(
                raiseload(State.rom),
                raiseload(State.user),
            ),
            selectinload(Rom.screenshots).options(
                raiseload(Screenshot.rom),
            ),
            selectinload(Rom.collections),
        )
        return func(*args, **kwargs)

    return wrapper


def with_simple_details[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """Eager-load only what the `SimpleRomSchema` (v2 gallery card) serializes."""

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        kwargs["query"] = select(Rom).options(*_rom_card_loaders())
        return func(*args, **kwargs)

    return wrapper


# The fields the recommendation feed scores on. Every writer of `rom_user`
# goes through `update_rom_user` or `set_rom_user_statuses`, so the cached
# feed is dropped there rather than at each of the call sites that move these.
RECOMMENDATION_SEED_FIELDS = frozenset(
    {"rating", "status", "last_played", "now_playing", "hidden"}
)

# A write that changes a gallery sort key sets this in `session.info`; the cached
# sidecars are then dropped once, after the transaction commits.
FILTER_VALUES_BUMP_KEY = "filter_values_bump"


@event.listens_for(Session, "after_commit")
def _bump_filter_values_after_commit(session: Session) -> None:
    if not session.info.pop(FILTER_VALUES_BUMP_KEY, False):
        return
    # The write is already durable; a stale entry falls to the TTL.
    try:
        DBRomsHandler.invalidate_filter_values_cache()
    except Exception:
        log.exception("Failed to invalidate cached filter values")


@event.listens_for(Session, "after_rollback")
def _drop_filter_values_bump(session: Session) -> None:
    # A rolled-back savepoint fires this too, and the bumps queued before it
    # must survive; the outer rollback still drops them.
    if session.in_nested_transaction():
        return
    session.info.pop(FILTER_VALUES_BUMP_KEY, None)


# Per-user cache invalidations queued by `_queue_user_cache_bumps`, keyed by
# user id; they run once the transaction commits.
USER_CACHE_BUMPS_KEY = "user_cache_bumps"


@event.listens_for(Session, "after_commit")
def _bump_user_caches_after_commit(session: Session) -> None:
    bumps: dict[int, set[str]] = session.info.pop(USER_CACHE_BUMPS_KEY, {})
    # No keys-set bookkeeping: entries under an old version become
    # unreachable and are reaped by the TTL or the next global bump.
    for uid, uid_flags in bumps.items():
        # The write is already durable, so a cache failure only logs; the
        # stale entry falls to the TTL.
        try:
            if "sort" in uid_flags:
                sync_cache.incr(_user_sort_version_key(uid))
            if "sib" in uid_flags:
                sync_cache.incr(_user_sibling_version_key(uid))
            if "feed" in uid_flags:
                # Imported here because the recommendation package reads
                # this module.
                from handler.recommendation import invalidate_cached_feed

                invalidate_cached_feed(uid)
        except Exception:
            log.exception("Failed to bump user %s cache versions", uid)


@event.listens_for(Session, "after_rollback")
def _drop_user_cache_bumps(session: Session) -> None:
    if session.in_nested_transaction():
        return
    session.info.pop(USER_CACHE_BUMPS_KEY, None)


def _queue_user_cache_bumps(
    session: Session,
    user_id: int,
    *,
    sort_keys: bool = False,
    siblings: bool = False,
    feed: bool = False,
) -> None:
    """Queues per-user cache invalidations for after this transaction
    commits, so a rollback bumps nothing and a concurrent reader cannot
    cache pre-commit rows under the new version."""
    bumps: dict[int, set[str]] = session.info.setdefault(USER_CACHE_BUMPS_KEY, {})
    bumps.setdefault(user_id, set()).update(
        flag
        for flag, queued in (("sort", sort_keys), ("sib", siblings), ("feed", feed))
        if queued
    )


def _track_text_match(search: str) -> ColumnElement[bool]:
    return or_(
        TrackMeta.title.icontains(search, autoescape=True),
        TrackMeta.artist.icontains(search, autoescape=True),
        TrackMeta.album.icontains(search, autoescape=True),
        # Untagged tracks, chiptunes among them, are named by file.
        RomFile.file_name.icontains(search, autoescape=True),
    )


class DBRomsHandler(DBBaseHandler):
    @begin_session
    @with_details
    def add_rom(
        self,
        rom: Rom,
        query: RomSelect = INJECTED_ROM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Rom:
        rom = session.merge(rom)
        state = sa_inspect(rom)
        identity_changed = state.pending or any(
            state.attrs[column].history.has_changes()
            for column in IDENTITY_KEY_SOURCE_COLUMNS
        )
        session.flush()
        if identity_changed:
            sibling_groups.regroup(session, [rom.id])

        return session.scalars(query.filter_by(id=rom.id).limit(1)).one()

    @begin_session
    @with_details
    def get_rom(
        self,
        id: int,
        *,
        query: RomSelect = INJECTED_ROM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Rom | None:
        return session.scalar(query.filter_by(id=id).limit(1))

    @begin_session
    def get_rom_visibility(
        self,
        id: int,
        *,
        session: Session = INJECTED_SESSION,
    ) -> RomVisibility | None:
        """The columns a visibility check needs, nothing else."""
        row = session.execute(
            select(*ROM_VISIBILITY_COLUMNS).where(Rom.id == id)
        ).one_or_none()
        return RomVisibility(**row._mapping) if row else None

    @begin_session
    def get_rom_visibility_label(
        self,
        id: int,
        *,
        session: Session = INJECTED_SESSION,
    ) -> RomVisibilityLabel | None:
        """`get_rom_visibility` plus the name pair the file-delete logs need."""
        row = session.execute(
            select(*ROM_VISIBILITY_COLUMNS, Rom.name, Rom.fs_name).where(Rom.id == id)
        ).one_or_none()
        return RomVisibilityLabel(**row._mapping) if row else None

    @begin_session
    def get_rom_install_target(
        self,
        id: int,
        *,
        session: Session = None,  # type: ignore[assignment]
    ) -> RomInstallTarget | None:
        """The columns a device install request checks, in one query."""
        row = session.execute(
            select(
                *ROM_VISIBILITY_COLUMNS,
                Platform.slug.label("platform_slug"),
                Rom.missing_from_fs,
            )
            .join(Platform, Rom.platform_id == Platform.id)
            .where(Rom.id == id)
        ).one_or_none()
        return RomInstallTarget(**row._mapping) if row else None

    @begin_session
    def get_rom_deletion_target(
        self,
        id: int,
        *,
        session: Session = INJECTED_SESSION,
    ) -> RomDeletionTarget | None:
        """The columns the bulk-delete route reads off one rom, and no relations."""
        row = session.execute(
            select(
                *ROM_VISIBILITY_COLUMNS,
                Rom.name,
                Rom.fs_name,
                Rom.fs_path,
                Platform.slug.label("platform_slug"),
                Platform.name.label("platform_name"),
                Platform.custom_name.label("platform_custom_name"),
            )
            .join(Platform, Rom.platform_id == Platform.id)
            .where(Rom.id == id)
        ).one_or_none()
        return RomDeletionTarget(**row._mapping) if row else None

    @begin_session
    @with_simple_details
    def get_rom_simple(
        self,
        id: int,
        *,
        query: RomSelect = INJECTED_ROM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Rom | None:
        """Get a rom by ID with only the loads `SimpleRomSchema` needs."""
        return session.scalar(query.filter_by(id=id).limit(1))

    @begin_session
    @with_details
    def get_roms_by_ids(
        self,
        ids: list[int],
        *,
        query: RomSelect = INJECTED_ROM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Rom]:
        """Get multiple ROMs by their IDs."""
        if not ids:
            return []
        return session.scalars(query.filter(Rom.id.in_(ids))).all()

    @begin_session
    @with_simple_details
    def get_roms_simple_by_ids(
        self,
        ids: Sequence[int],
        *,
        query: RomSelect = INJECTED_ROM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Rom]:
        """Get multiple ROMs by ID with only the loads `SimpleRomSchema` needs."""
        if not ids:
            return []
        return session.scalars(query.filter(Rom.id.in_(ids))).all()

    @begin_session
    def get_roms_by_ra_ids(
        self,
        ra_ids: Sequence[int],
        *,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Row[int, int | None]]:
        """Get `(id, ra_id)` for every ROM matching any of `ra_ids`."""
        if not ra_ids:
            return []
        return session.execute(
            select(Rom.id, Rom.ra_id).where(Rom.ra_id.in_(ra_ids))
        ).all()

    def get_files_for_roms(
        self,
        rom_ids: list[int],
        *,
        session: Session,
    ) -> dict[int, list[RomFile]]:
        """Return {rom_id: [RomFile, ...]} for the given rom IDs in a single query.

        Used by the list endpoint to serialize files without relying on the
        query's relationship eager-load surviving pagination.
        """
        if not rom_ids:
            return {}

        files = session.scalars(
            select(RomFile)
            .where(RomFile.rom_id.in_(rom_ids))
            .options(selectinload(RomFile.track_meta))
        ).all()

        buckets: dict[int, list[RomFile]] = {rom_id: [] for rom_id in rom_ids}
        for file in files:
            buckets[file.rom_id].append(file)

        return buckets

    def get_roms_for_media(
        self,
        *,
        visibility: RomVisibilityFilter,
        rom_ids: Sequence[int] | None,
        platform_id: int | None,
        limit: int,
        offset: int,
        session: Session,
    ) -> tuple[Sequence[Rom], int]:
        """A page of visible roms by id, with only the columns media resolution reads.

        Returns:
            The page's roms, and how many roms match across all pages.
        """
        clauses = list(visibility.clauses())
        if rom_ids is not None:
            clauses.append(Rom.id.in_(rom_ids))
        if platform_id is not None:
            clauses.append(Rom.platform_id == platform_id)

        total = session.scalar(select(func.count(Rom.id)).where(*clauses)) or 0
        roms = session.scalars(
            select(Rom)
            .where(*clauses)
            .options(
                load_only(
                    Rom.platform_id,
                    Rom.fs_path,
                    Rom.fs_name,
                    Rom.path_cover_l,
                    Rom.path_cover_s,
                    Rom.path_manual,
                    Rom.path_screenshots,
                    Rom.ss_metadata,
                    Rom.gamelist_metadata,
                    Rom.launchbox_metadata,
                ),
                raiseload("*"),
            )
            .order_by(Rom.id)
            .limit(limit)
            .offset(offset)
        ).all()
        return roms, total

    def get_library_media_files_for_roms(
        self,
        rom_ids: list[int],
        *,
        session: Session,
    ) -> dict[int, list[RomFile]]:
        """The top-level image and video files of each rom, keyed by rom id.

        Nested files are filtered out in SQL, so a large folder dump loads only
        the few files beside its rom.
        """
        if not rom_ids:
            return {}

        extensions = ALLOWED_IMAGE_EXTENSIONS | ALLOWED_VIDEO_EXTENSIONS
        files = session.scalars(
            select(RomFile)
            .join(Rom, Rom.id == RomFile.rom_id)
            .where(
                RomFile.rom_id.in_(rom_ids),
                RomFile.missing_from_fs.is_(False),
                TOP_LEVEL_FILE_CLAUSE,
                or_(
                    *(
                        func.lower(RomFile.file_name).like(f"%{extension}")
                        for extension in sorted(extensions)
                    )
                ),
            )
            .options(raiseload(RomFile.track_meta), raiseload(RomFile.doc_meta))
        ).all()

        buckets: dict[int, list[RomFile]] = {rom_id: [] for rom_id in rom_ids}
        for file in files:
            buckets[file.rom_id].append(file)
        return buckets

    def get_siblings_for_roms(
        self,
        rom_ids: list[int],
        user_id: int,
        *,
        session: Session,
        visibility: RomVisibilityFilter = UNRESTRICTED,
    ) -> dict[int, list[tuple[Rom, bool]]]:
        """Return {rom_id: [(sibling Rom, is_main_sibling), ...]} in a single query.

        Joins sibling_roms → roms (only the columns SiblingRomSchema needs) and
        left-joins rom_user for the requesting user, so the per-user
        `is_main_sibling` flag is resolved without hydrating the wide roms table
        or its JSON metadata on every page. Siblings hidden from the caller
        (their platform or the sibling itself) are excluded.
        """
        if not rom_ids:
            return {}

        query = (
            select(
                SiblingRom.rom_id,
                Rom,
                func.coalesce(RomUser.is_main_sibling, false()).label(
                    "is_main_sibling"
                ),
            )
            .join(Rom, Rom.id == SiblingRom.sibling_rom_id)
            .outerjoin(
                RomUser,
                and_(
                    RomUser.rom_id == SiblingRom.sibling_rom_id,
                    RomUser.user_id == user_id,
                ),
            )
            .where(SiblingRom.rom_id.in_(rom_ids), *visibility.clauses())
            .options(
                # Both default to `lazy="joined"`, and `load_only` narrows
                # columns but not relationships.
                raiseload(Rom.platform),
                raiseload(Rom.metadatum),
                load_only(
                    Rom.name,
                    Rom.fs_name_no_tags,
                    Rom.fs_name_no_ext,
                ),
            )
        )
        buckets: dict[int, list[tuple[Rom, bool]]] = {rom_id: [] for rom_id in rom_ids}
        for rom_id, sibling, is_main in session.execute(query).all():
            buckets[rom_id].append((sibling, bool(is_main)))

        return buckets

    @begin_session
    def get_sibling_group_keys(
        self,
        rom_ids: Sequence[int],
        *,
        present_only: bool = False,
        session: Session = INJECTED_SESSION,
    ) -> dict[int, int]:
        """Return each ROM's `sibling_group_key`, shared by all versions of a game."""
        return sibling_groups.group_keys(session, rom_ids, present_only=present_only)

    @begin_session
    def get_sibling_group_members(
        self,
        rom_ids: Sequence[int],
        *,
        session: Session = INJECTED_SESSION,
    ) -> set[int]:
        """Return `rom_ids` plus every other version of the same games."""
        return sibling_groups.group_members(session, rom_ids)

    @begin_session
    def get_sibling_representatives(
        self,
        rom_ids: Sequence[int],
        *,
        user_id: int | None,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> dict[int, int]:
        """Map each ROM to its game's grouped-gallery version, if one is visible and on disk."""
        group_keys = self.get_sibling_group_keys(rom_ids, session=session)
        if not group_keys:
            return {}
        # Filtering on member ids keeps the lookup on the primary key.
        member_ids = sibling_groups.group_members(session, group_keys.keys())

        group_key = sibling_group_key()
        hidden_last = (
            case((func.coalesce(RomUser.hidden, false()), 1), else_=0).asc()
            if user_id is not None
            else literal(0)
        )
        members = (
            select(
                Rom.id,
                group_key.label("group_key"),
                func.row_number()
                .over(
                    partition_by=group_key,
                    order_by=[
                        hidden_last,
                        *_representative_order(
                            is_main_sibling=(
                                RomUser.is_main_sibling if user_id is not None else None
                            ),
                            prerelease_rank=_prerelease_rank(),
                            region_rank=_region_rank(),
                            fs_name_no_ext=Rom.fs_name_no_ext,
                            rom_id=Rom.id,
                        ),
                    ],
                )
                .label("row_num"),
            )
            .outerjoin(RomSiblingGroup, RomSiblingGroup.rom_id == Rom.id)
            .outerjoin(
                RomUser, and_(RomUser.rom_id == Rom.id, RomUser.user_id == user_id)
            )
            .where(
                Rom.id.in_(member_ids),
                Rom.missing_from_fs.is_(False),
                *visibility.clauses(),
            )
            .subquery()
        )
        representatives = dict(
            session.execute(
                select(members.c.group_key, members.c.id).where(members.c.row_num == 1)
            ).all()
        )
        return {
            rom_id: representatives[key]
            for rom_id, key in group_keys.items()
            if key in representatives
        }

    def get_rom_ids_with_notes(
        self,
        rom_ids: list[int],
        user_id: int,
        *,
        session: Session,
    ) -> set[int]:
        """Return the subset of `rom_ids` carrying a note the caller can see."""
        if not rom_ids:
            return set()

        return set(
            session.scalars(
                select(RomNote.rom_id)
                .where(
                    RomNote.rom_id.in_(rom_ids),
                    or_(RomNote.is_public, RomNote.user_id == user_id),
                )
                .distinct()
            ).all()
        )

    def filter_by_platform_id(self, query: RomSelect, platform_id: int) -> RomSelect:
        return query.filter(Rom.platform_id == platform_id)

    def _filter_by_platform_ids[S: Select[*tuple[Any, ...]]](
        self, query: S, platform_ids: Sequence[int], exclude: bool = False
    ) -> S:
        condition = Rom.platform_id.in_(platform_ids)
        return query.filter(~condition if exclude else condition)

    def _filter_by_collection_id[S: Select[*tuple[Any, ...]]](
        self, query: S, collection_id: int, user_id: int | None
    ) -> S:
        # Membership stays an indexed subquery, so no ids are fetched into Python.
        # Another user's private collection matches nothing, like an unknown id.
        return query.filter(
            Rom.id.in_(
                select(CollectionRom.rom_id)
                .join(Collection, Collection.id == CollectionRom.collection_id)
                .where(
                    CollectionRom.collection_id == collection_id,
                    or_(Collection.is_public, Collection.user_id == user_id),
                )
            )
        )

    def _filter_by_virtual_collection_id[S: Select[*tuple[Any, ...]]](
        self, query: S, virtual_collection_id: str
    ) -> S:
        from . import db_collection_handler

        return query.filter(
            Rom.id.in_(
                db_collection_handler.get_virtual_collection_rom_ids(
                    virtual_collection_id
                )
            )
        )

    def _filter_by_smart_collection_id[S: Select[*tuple[Any, ...]]](
        self,
        query: S,
        session: Session,
        smart_collection_id: int,
        user_id: int | None,
    ) -> S:
        from . import db_collection_handler

        smart_collection = db_collection_handler.get_smart_collection(
            smart_collection_id, session=session
        )
        if not smart_collection or not (
            smart_collection.is_public or smart_collection.user_id == user_id
        ):
            return query.filter(false())

        # MariaDB's semi-join plan for this IN (subquery) rescans the whole
        # library per query; MariaDB before 12 reads the hint as a comment.
        member_ids = self._join_rom_user(
            optimizer_hint_on_mysql(select(Rom.id), "NO_SEMIJOIN()"), user_id
        )
        return query.filter(
            Rom.id.in_(
                db_collection_handler.build_smart_collection_query(
                    query=member_ids,
                    smart_collection=smart_collection,
                    user_id=user_id,
                    session=session,
                )
            )
        )

    def _join_rom_user[S: Select[*tuple[Any, ...]]](
        self, query: S, user_id: int | None
    ) -> S:
        if not user_id:
            return query

        return query.outerjoin(
            RomUser, and_(RomUser.rom_id == Rom.id, RomUser.user_id == user_id)
        )

    @begin_session
    def get_smart_collection_matches(
        self,
        *,
        smart_collection: SmartCollection,
        rom_ids: Iterable[int],
        user_id: int | None,
        session: Session = INJECTED_SESSION,
    ) -> set[int]:
        """Which of `rom_ids` currently match the collection's criteria.

        Restricting the criteria to a few ids keeps this an indexed lookup, so a
        caller can ask whether one ROM moved without scanning the library.
        """
        from . import db_collection_handler

        query = self._join_rom_user(select(Rom.id), user_id).filter(Rom.id.in_(rom_ids))
        return set(
            session.scalars(
                db_collection_handler.build_smart_collection_query(
                    query=query,
                    smart_collection=smart_collection,
                    user_id=user_id,
                    session=session,
                )
            ).all()
        )

    def _build_search_phrases(self, search_term: str) -> list[str]:
        """The multi-word terms of a search, folded, which relevance ranks by."""
        return [
            folded
            for term in _search_terms(search_term)
            if len(FULLTEXT_TOKEN_REGEX.findall(folded := fold_search_title(term))) > 1
        ]

    def _build_name_conditions(self, terms: Sequence[str]) -> tuple[list[Any], bool]:
        """One condition per term, matching it against the ROM's name, filename and aliases.

        Returns:
            The conditions, and whether a FULLTEXT match drives any of them on
            MariaDB and MySQL.
        """
        settings = fulltext_settings(sync_engine)
        conditions: list[Any] = []
        uses_fulltext = False
        for term in terms:
            # The titles are stored folded, and compared byte for byte.
            words = fold_search_title(term).split()
            likes = {word: _word_like(word) for word in words}
            like = and_(*likes.values())
            # Unreadable settings leave LIKE alone to decide.
            indexed, unindexed = (
                split_fulltext_words(words, settings) if settings else ([], words)
            )
            if not indexed:
                conditions.append(like)
                continue
            # PostgreSQL's pg_trgm indexes serve the LIKE. On MariaDB and MySQL
            # FULLTEXT drives the query and LIKE checks the words it can't hold.
            uses_fulltext = True
            match = _fulltext_match(" ".join(f"+{word}*" for word in indexed))
            conditions.append(
                DialectCase(
                    postgresql=like,
                    mysql=and_(match, *(likes[word] for word in unindexed)),
                )
            )
        return conditions, uses_fulltext

    def _build_hash_selects(self, terms: Iterable[str]) -> list[Select[int]]:
        """Id-yielding selects for terms shaped like a hash digest.

        A ROM's own hashes and its files' are queried separately so each side
        keeps its own index. Returns nothing when no term looks like a digest,
        which is the case for every ordinary name search.
        """
        rom_predicates: list[ColumnElement[bool]] = []
        file_predicates: list[ColumnElement[bool]] = []

        for term in terms:
            rom_columns = ROM_HASH_COLUMNS_BY_DIGEST_LENGTH.get(len(term))
            if rom_columns is None or not HEX_DIGEST_REGEX.fullmatch(term):
                continue
            digest = term.lower()
            rom_predicates.extend(column == digest for column in rom_columns)
            file_predicates.extend(
                column == digest
                for column in ROM_FILE_HASH_COLUMNS_BY_DIGEST_LENGTH[len(term)]
            )

        if not rom_predicates:
            return []

        return [
            select(Rom.id).where(or_(*rom_predicates)),
            select(RomFile.rom_id.label("id")).where(or_(*file_predicates)),
        ]

    def _filter_by_search_term[S: Select[*tuple[Any, ...]]](
        self, query: S, search_term: str
    ) -> S:
        terms = _search_terms(search_term)
        if not terms:
            return query

        # Matched off the narrow `roms_search`, so `roms` is read only through
        # the gallery's own narrow indexes, or for the ROMs that match.
        name_conditions, uses_fulltext = self._build_name_conditions(terms)
        titled = select(RomSearch.rom_id.label("id")).where(or_(*name_conditions))
        # Each side resolves through its own index, and the ids are unioned.
        hash_selects = self._build_hash_selects(terms)
        # Joined, and DISTINCT so MariaDB can't merge it into the query: either
        # way, it would run the FULLTEXT search again for every row of `roms`.
        matches = (
            union(titled, *hash_selects) if hash_selects else titled.distinct()
        ).subquery()
        query = query.join(matches, matches.c.id == Rom.id)
        if uses_fulltext:
            # MariaDB reads each FULLTEXT match's wide `roms` row by primary key
            # otherwise. A shorter search matches broadly and walks a name index.
            query = force_index_on_mysql(
                query, Rom, ROMS_SEARCH_COVER_INDEX, for_join=True
            )
        return query

    def _filter_by_matched[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool
    ) -> S:
        """Filter based on whether the rom is matched to a metadata provider.

        Args:
            value: True for matched ROMs, False for unmatched ROMs
        """
        return query.filter(ROM_IS_IDENTIFIED if value else not_(ROM_IS_IDENTIFIED))

    def _filter_by_favorite[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool, user_id: int | None
    ) -> S:
        """Filter based on whether the rom is in the user's favorites collection."""
        if not user_id:
            return query

        # An empty (or missing) favorites collection needs no special case: the
        # subquery yields no rows, so IN matches nothing and NOT IN matches all.
        favorites = (
            select(CollectionRom.rom_id)
            .join(Collection, Collection.id == CollectionRom.collection_id)
            .where(Collection.is_favorite, Collection.user_id == user_id)
        )
        predicate = Rom.id.in_(favorites)
        if not value:
            predicate = not_(predicate)
        return query.filter(predicate)

    def _filter_by_duplicate[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool
    ) -> S:
        """Filter based on whether the rom has duplicates."""
        predicate = Rom.sibling_roms.any()
        if not value:
            predicate = not_(predicate)
        return query.filter(predicate)

    def _filter_by_playable[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool
    ) -> S:
        """Filter based on whether the rom is playable on supported platforms."""
        predicate = or_(
            Platform.slug.in_(EJS_SUPPORTED_PLATFORMS),
            Platform.slug.in_(RUFFLE_SUPPORTED_PLATFORMS),
        )
        if not value:
            predicate = not_(predicate)
        return query.join(Platform).filter(predicate)

    def _filter_by_last_played[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool, user_id: int | None = None
    ) -> S:
        """Filter based on whether the rom has a last played value for the user."""
        if not user_id:
            return query

        has_last_played = (
            RomUser.last_played.is_(None)
            if not value
            else RomUser.last_played.isnot(None)
        )
        return query.filter(has_last_played)

    def _filter_by_has_ra[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool
    ) -> S:
        predicate = Rom.ra_id.isnot(None)
        if not value:
            predicate = not_(predicate)
        return query.filter(predicate)

    def _filter_by_has_saves[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool, user_id: int | None = None
    ) -> S:
        """Filter based on whether the rom has saves visible to the current
        user: their own plus other users' public (community) saves."""
        if not user_id:
            return query
        predicate = Rom.saves.any(or_(Save.user_id == user_id, Save.is_public))
        if not value:
            predicate = not_(predicate)
        return query.filter(predicate)

    def _filter_by_owned_on_steam[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool, user_id: int | None = None
    ) -> S:
        """Filter based on whether the current user's Steam account owns the
        rom's Steam app."""
        if not user_id:
            return query
        predicate: ColumnElement[bool] = (
            select(SteamLibraryEntry.id)
            .where(
                SteamLibraryEntry.user_id == user_id,
                SteamLibraryEntry.steam_app_id == Rom.steam_id,
            )
            .exists()
        )
        if not value:
            predicate = not_(predicate)
        return query.filter(predicate)

    def _filter_by_has_states[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool, user_id: int | None = None
    ) -> S:
        """Filter based on whether the rom has save states visible to the
        current user: their own plus other users' public (community) states."""
        if not user_id:
            return query
        predicate = Rom.states.any(or_(State.user_id == user_id, State.is_public))
        if not value:
            predicate = not_(predicate)
        return query.filter(predicate)

    def _filter_by_missing_from_fs[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool
    ) -> S:
        # The column is NOT NULL, so equality matches the same rows as the
        # `IS [NOT] FALSE` form. MariaDB only treats the equality as indexable
        # though, and this filter backs the Missing tab's whole-library scan.
        if not value:
            return query.filter(Rom.missing_from_fs == false())
        # A game without a file is never "missing"; exclude it so a stray flag can
        # never make one eligible for the missing-roms cleanup that hard-deletes.
        return query.filter(
            and_(Rom.missing_from_fs == true(), not_(rom_without_file()))
        )

    def _filter_by_verified[S: Select[*tuple[Any, ...]]](
        self, query: S, value: bool
    ) -> S:
        keys_to_check = [
            "tosec_match",
            "mame_arcade_match",
            "mame_mess_match",
            "nointro_match",
            "redump_match",
            "mame_redump_match",
            "whdload_match",
            "ra_match",
            "fbneo_match",
            "puredos_match",
        ]

        # A missing key or a JSON null can extract as NULL, which would poison the
        # OR and its negation; coalesce folds it to false on every engine.
        predicate = or_(
            *(
                func.coalesce(Rom.hasheous_metadata[key].as_boolean(), false())
                for key in keys_to_check
            ),
            func.coalesce(Rom.ra_metadata["hash_match"].as_boolean(), false()),
        )
        if not value:
            predicate = not_(predicate)
        return query.filter(predicate)

    def _rom_user_visibility(self, filters: RomFilterParams) -> ColumnElement[bool]:
        """The per-user predicate a rom must pass to show in the gallery."""
        values = filters.statuses
        if not values:
            return _rom_user_not_hidden()

        status_filters: list[ColumnElement[bool]] = []
        for selected_status in values:
            if selected_status == "now_playing":
                status_filters.append(RomUser.now_playing.is_(True))
            elif selected_status == "backlogged":
                status_filters.append(RomUser.backlogged.is_(True))
            elif selected_status == "hidden":
                status_filters.append(RomUser.hidden.is_(True))
            elif selected_status == NO_STATUS:
                # The outer join leaves status NULL for a rom with no rom_user row too.
                status_filters.append(RomUser.status.is_(None))
            elif selected_status in _ROM_USER_STATUS_NAMES:
                # A rom with no status compares as NULL, and negating NULL for "none" would drop it.
                status_filters.append(
                    and_(RomUser.status.is_not(None), RomUser.status == selected_status)
                )
            else:
                # PostgreSQL's native enum rejects an unknown label with an error.
                status_filters.append(false())

        comb = and_ if filters.statuses_logic == "all" else or_
        condition = comb(*status_filters)
        if filters.statuses_logic == "none":
            condition = ~condition

        # Selecting the hidden status is what opts hidden roms back in
        if "hidden" in values:
            return condition

        return and_(condition, _rom_user_not_hidden())

    def _apply_filter_spec[S: Select[*tuple[Any, ...]]](
        self,
        query: S,
        spec: RomFilterSpec,
        *,
        values: Sequence[str],
        match_all: bool = False,
        match_none: bool = False,
    ) -> S:
        """Narrow `query` to the roms matching `values` under `spec`."""
        column = spec.column
        if column is None:
            # PROVIDER_IDS is the only kind without a single column: each
            # selected provider names its own id column on the mirror.
            return self._filter_by_metadata_providers(
                query,
                values=values,
                match_all=match_all,
                match_none=match_none,
            )

        if spec.kind == FilterKind.SCALAR_IN:
            # A scalar column can't hold every selected value, so "all" has no
            # meaning here and matches "any".
            condition = column.in_(values)
        else:
            op = json_array_contains_all if match_all else json_array_contains_any
            condition = op(column, values)

        return query.filter(~condition) if match_none else query.filter(condition)

    def _filter_by_metadata_providers[S: Select[*tuple[Any, ...]]](
        self,
        query: S,
        *,
        values: Sequence[str],
        match_all: bool = False,
        match_none: bool = False,
    ) -> S:
        """Filter on which metadata providers a ROM matched, keyed off each
        provider's id column on the facets mirror.

        - "any":  matched at least one of the selected providers.
        - "all":  matched every selected provider.
        - "none": matched none of the selected providers.
        """
        columns = [
            METADATA_SOURCE_FACET_COLUMNS[value]
            for value in values
            if value in METADATA_SOURCE_FACET_COLUMNS
        ]
        # Unknown slugs (stale bookmark / hand-edited URL) leave nothing to
        # filter on; treat that as a no-op rather than an empty result set.
        if not columns:
            return query

        predicates = [is_non_blank(column) for column in columns]
        if match_none:
            return query.filter(not_(or_(*predicates)))
        if match_all:
            return query.filter(and_(*predicates))
        return query.filter(or_(*predicates))

    @begin_session
    def filter_roms[S: Select[*tuple[Any, ...]]](
        self,
        query: S,
        filters: RomFilterParams | None = None,
        *,
        # The grouped dedup aggregates the active sort key over each group;
        # get_roms_query callers pass the key they resolved for the query.
        sort_key: _GallerySortKey | None = None,
        order_by: str = "",
        order_dir: str = "asc",
        user_id: int | None = None,
        # Whose access a `collection_id` filter is checked against, when not
        # `user_id`: a smart collection's criteria answer for its owner.
        collection_user_id: int | None = None,
        updated_after: datetime | None = None,
        released_days: Sequence[tuple[int, int]] | None = None,
        released_before_year: int | None = None,
        include_files: bool = False,
        include_related: bool = True,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        session: Session = INJECTED_SESSION,
    ) -> S:
        filters = filters or RomFilterParams()
        order_dir = order_dir.lower()

        # Callers that select bare columns (a membership subquery) pass
        # include_related=False: loader options can't apply without an entity.
        if include_related:
            query = query.options(
                # Feeds read the files for download paths, never their metadata.
                *_rom_card_loaders(
                    files=include_files, file_meta=False, file_stats=False
                )
            )

        # A rom has one platform, so platforms match "any" or "none", never "all"
        if filters.platform_ids:
            query = self._filter_by_platform_ids(
                query,
                filters.platform_ids,
                exclude=filters.platforms_logic == "none",
            )

        if filters.collection_id:
            query = self._filter_by_collection_id(
                query,
                filters.collection_id,
                collection_user_id if collection_user_id is not None else user_id,
            )

        if filters.virtual_collection_id:
            query = self._filter_by_virtual_collection_id(
                query, filters.virtual_collection_id
            )

        if filters.smart_collection_id:
            query = self._filter_by_smart_collection_id(
                query, session, filters.smart_collection_id, user_id
            )

        if filters.search_term:
            query = self._filter_by_search_term(query, filters.search_term)

        if filters.matched is not None:
            query = self._filter_by_matched(query, value=filters.matched)

        if filters.favorite is not None:
            query = self._filter_by_favorite(
                query, value=filters.favorite, user_id=user_id
            )

        if filters.duplicate is not None:
            query = self._filter_by_duplicate(query, value=filters.duplicate)

        if filters.last_played is not None:
            query = self._filter_by_last_played(
                query, value=filters.last_played, user_id=user_id
            )

        if filters.playable is not None:
            query = self._filter_by_playable(query, value=filters.playable)

        if filters.has_ra is not None:
            query = self._filter_by_has_ra(query, value=filters.has_ra)

        if filters.has_saves is not None:
            query = self._filter_by_has_saves(
                query, value=filters.has_saves, user_id=user_id
            )

        if filters.owned_on_steam is not None:
            query = self._filter_by_owned_on_steam(
                query, value=filters.owned_on_steam, user_id=user_id
            )

        if filters.has_states is not None:
            query = self._filter_by_has_states(
                query, value=filters.has_states, user_id=user_id
            )

        if filters.missing is not None:
            query = self._filter_by_missing_from_fs(query, value=filters.missing)

        if filters.physical is not None:
            query = query.filter(Rom.is_physical.is_(filters.physical))

        if filters.metadata_only is not None:
            query = query.filter(Rom.is_metadata_only.is_(filters.metadata_only))

        if filters.verified is not None:
            query = self._filter_by_verified(query, value=filters.verified)

        if filters.has_soundtrack is not None:
            query = (
                query.filter(Rom.has_soundtrack)
                if filters.has_soundtrack
                else query.filter(~Rom.has_soundtrack)
            )

        if updated_after:
            query = query.filter(Rom.updated_at > updated_after)

        if released_days:
            query = query.filter(
                epoch_ms_in_ranges(
                    Rom.generated_first_release_date,
                    release_day_ranges(released_days, before_year=released_before_year),
                )
            )

        # A NULL length is excluded by either comparison, so a range filter
        # only ever returns roms HowLongToBeat actually has a time for.
        if filters.hltb_main_story_min is not None:
            query = query.filter(
                Rom.generated_hltb_main_story >= filters.hltb_main_story_min
            )

        if filters.hltb_main_story_max is not None:
            query = query.filter(
                Rom.generated_hltb_main_story <= filters.hltb_main_story_max
            )

        # As above, a rom without the value matches neither bound.
        if filters.release_year_min is not None:
            start, _ = year_range_ms(filters.release_year_min)
            query = query.filter(Rom.generated_first_release_date >= start)

        if filters.release_year_max is not None:
            _, end = year_range_ms(filters.release_year_max)
            query = query.filter(Rom.generated_first_release_date < end)

        if filters.average_rating_min is not None:
            query = query.filter(
                Rom.generated_average_rating >= filters.average_rating_min
            )

        if filters.average_rating_max is not None:
            query = query.filter(
                Rom.generated_average_rating <= filters.average_rating_max
            )

        # One join serves every filter below. It has to land before them: the
        # dedup subquery is derived from `query` and would inherit them without
        # it.
        if any(filters.selected(spec.name)[0] for spec in ROM_FILTER_SPECS):
            query = query.outerjoin(RomFacets, RomFacets.rom_id == Rom.id)

        # Applied before the `group_by_meta_id` window below, so a title whose
        # match sits on a non-primary version still reaches the gallery.
        for spec in ROM_FILTER_SPECS:
            values, logic = filters.selected(spec.name)
            if values:
                query = self._apply_filter_spec(
                    query,
                    spec,
                    values=values,
                    match_all=(logic == "all"),
                    match_none=(logic == "none"),
                )

        # Admin-driven visibility (opt-out): hide platforms/roms an admin has
        # hidden from this user/group. Applied before the grouped dedup window
        # so a permission-hidden sibling can neither represent a group nor
        # drive its sort key.
        query = query.filter(*visibility.clauses())

        # The RomUser table is already joined if user_id is set
        rom_user_visible = self._rom_user_visibility(filters) if user_id else true()

        # BEWARE YE WHO ENTERS HERE 💀
        if filters.group_by_meta_id:
            if sort_key is None:
                sort_key = _resolve_gallery_sort_key(order_by, user_id)
            # A group sorts by its best sibling's key; only rom_user keys
            # aggregate, since a roms-side key would leave the covering index.
            aggregates_sort_key = sort_key.source == "rom_user" and isinstance(
                sort_key.column.type, _GROUP_SORT_AGGREGATE_TYPES
            )
            # A ROM without a group is its own representative, so only grouped
            # ROMs go through the window.
            group_subquery = self._sibling_window(
                query,
                sort_key=sort_key,
                order_dir=order_dir,
                user_id=user_id,
                rom_user_visible=rom_user_visible,
                aggregate=aggregates_sort_key,
                grouped_only=True,
            )

            if aggregates_sort_key:
                # ids are partition-unique, so the join cannot fan out, and the
                # IS NULL arm keeps it outer for the ungrouped ROMs.
                query = query.outerjoin(
                    group_subquery, Rom.id == group_subquery.c.id
                ).filter(
                    or_(group_subquery.c.id.is_(None), group_subquery.c.row_num == 1)
                )
                # An ungrouped ROM that survives the visibility filter below is
                # visible, so its own key is the one its group of one would carry.
                group_sort_value = case(
                    (
                        group_subquery.c.id.is_(None),
                        _zero_unset_folded(sort_key.column),
                    ),
                    else_=group_subquery.c.group_sort_value,
                )
                query = (
                    query.execution_options(
                        **{_GROUP_SORT_COLUMN_OPTION: group_sort_value}
                    )
                    .order_by(None)
                    .order_by(
                        *self._gallery_order_clauses(
                            order_by=order_by,
                            order_dir=order_dir,
                            sort_column=group_sort_value,
                            nulls_last=sort_key.nullable,
                            search_term=filters.search_term,
                        )
                    )
                )
            else:
                # An anti-join, as MariaDB runs a NOT IN over the window as a
                # rescan per outer row once FULLTEXT drives the query.
                query = query.outerjoin(
                    group_subquery,
                    and_(Rom.id == group_subquery.c.id, group_subquery.c.row_num > 1),
                ).filter(group_subquery.c.id.is_(None))

        if user_id:
            query = query.filter(rom_user_visible)

        return query

    def _sibling_window(
        self,
        query: Select[*tuple[Any, ...]],
        *,
        sort_key: _GallerySortKey,
        order_dir: str,
        user_id: int | None,
        rom_user_visible: ColumnElement[bool],
        aggregate: bool = False,
        carry: Sequence[Any] = (),
        grouped_only: bool = False,
    ) -> Subquery:
        """Number each group's versions so its primary one is row 1.

        Args:
            query: the filtered rows the groups are built from.
            aggregate: also carry the group's best sort key as `group_sort_value`.
            carry: `Rom` columns carried out of the window beside the id.
            grouped_only: number only the ROMs that belong to a sibling group.
        """
        # Create a subquery that identifies the primary ROM in each group,
        # preferring one visible to this user, then `_representative_order`.
        # Materialize only the columns the dedup window needs (not all of
        # Rom, whose JSON metadata blobs make the derived table huge), and
        # drop the carried-over ORDER BY the window doesn't use.
        base = (
            query.order_by(None)
            .join(
                RomSiblingGroup,
                RomSiblingGroup.rom_id == Rom.id,
                isouter=not grouped_only,
            )
            .with_only_columns(
                Rom.id,
                Rom.fs_name_no_ext,
                _prerelease_rank().label("prerelease_rank"),
                _region_rank().label("region_rank"),
                sibling_group_key().label("group_key"),
                *carry,
            )
        )
        if grouped_only:
            # Read roms off the narrow index, or MariaDB drives from
            # rom_sibling_groups and fetches each grouped ROM's wide row.
            base = force_index_on_mysql(base, Rom, "idx_roms_sibling_cover")
        base_subquery = base.subquery()
        partition_key = base_subquery.c.group_key

        # Only id, the row number and the group sort key flow downstream;
        # wider columns here spill the window's temp-table sort to disk.
        window_order = _representative_order(
            is_main_sibling=RomUser.is_main_sibling if user_id else None,
            prerelease_rank=base_subquery.c.prerelease_rank,
            region_rank=base_subquery.c.region_rank,
            fs_name_no_ext=base_subquery.c.fs_name_no_ext,
            rom_id=base_subquery.c.id,
        )
        if user_id:
            # A sibling the visibility filter below drops can't represent
            # its group while a visible one exists.
            window_order.insert(0, case((rom_user_visible, 0), else_=1).asc())
        window_columns: list[ColumnElement[Any]] = [
            func.row_number()
            .over(partition_by=partition_key, order_by=window_order)
            .label("row_num"),
            *(base_subquery.c[column.key] for column in carry),
        ]
        if aggregate:
            # MIN/MAX skip NULL siblings, and a filtered-out sibling's key
            # is masked to NULL so it cannot drive a group it is absent from.
            visible_sort_key = case(
                (rom_user_visible, _zero_unset_folded(sort_key.column))
            )
            group_aggregate = func.max if order_dir == "desc" else func.min
            window_columns.append(
                # Sharing row_number's window spec keeps the derived table
                # on one sort pass; the frame still spans the partition.
                group_aggregate(visible_sort_key)
                .over(
                    partition_by=partition_key,
                    order_by=window_order,
                    rows=(None, None),
                )
                .label("group_sort_value")
            )

        window = (
            select(base_subquery.c.id)
            .select_from(base_subquery)
            .outerjoin(
                RomUser,
                and_(base_subquery.c.id == RomUser.rom_id, RomUser.user_id == user_id),
            )
            .add_columns(*window_columns)
        )
        if grouped_only:
            # The base merges into this select, so the join order is set here.
            window = straight_join_on_mysql(window)
        return window.subquery()

    def _gallery_index_rows(
        self,
        query: RomSelect,
        unfiltered_query: RomSelect,
        filters: RomFilterParams,
        *,
        sort_key: _GallerySortKey,
        order_by: str,
        order_dir: str,
        user_id: int | None = None,
        session: Session,
        bucket: SortBucket | None = None,
        **filter_kwargs: Any,
    ) -> Select[*tuple[Any, ...]]:
        """Build the statement for each tile's ID and group value, in gallery order.

        Returns:
            Rows of the ID and the bucket value. Without a bucket, a row holds the
            first letter instead, plus its collation weight on MariaDB.
        """
        if bucket is not None:
            return query.with_only_columns(Rom.id, bucket.expression)
        postgres = is_postgresql(session.get_bind())
        # The dedup window already carries the name, so a grouped name sort reads
        # it there instead of looking each tile up in `roms`. A search also
        # orders by relevance, which needs the `roms` columns.
        if (
            postgres
            and filters.group_by_meta_id
            and not filters.search_term
            and sort_key.column is Rom.name_sort_key
        ):
            # Dropping hidden rows before the window keeps the same primaries,
            # since the window ranks visible versions first.
            rows = self.filter_roms(
                query=unfiltered_query,
                filters=filters.model_copy(update={"group_by_meta_id": False}),
                sort_key=sort_key,
                order_by=order_by,
                order_dir=order_dir,
                user_id=user_id,
                include_related=False,
                session=session,
                **filter_kwargs,
            )
            ranked = self._sibling_window(
                rows,
                sort_key=sort_key,
                order_dir=order_dir,
                user_id=user_id,
                rom_user_visible=true(),
                carry=[Rom.name_sort_key],
            ).c
            return (
                select(ranked.id, func.substring(ranked.name_sort_key, 1, 1))
                .where(ranked.row_num == 1)
                .order_by(
                    # The page query's order, so cached ids match live pages.
                    *self._gallery_order_clauses(
                        order_by=order_by,
                        order_dir=order_dir,
                        sort_column=ranked.name_sort_key,
                        nulls_last=sort_key.nullable,
                        search_term=None,
                        id_column=ranked.id,
                    )
                )
            )
        letter = func.substring(sort_key.column, 1, 1)
        if postgres:
            return query.with_only_columns(Rom.id, letter)
        # The collation weight groups "é" with "e" the way MariaDB sorts them,
        # without the extra sort a window function costs.
        return query.with_only_columns(Rom.id, letter, func.weight_string(letter))

    @begin_session
    def get_gallery_index(
        self,
        query: RomSelect,
        unfiltered_query: RomSelect,
        filters: RomFilterParams,
        *,
        sort_key: _GallerySortKey,
        order_by: str,
        visibility: RomVisibilityFilter,
        with_ids: bool = True,
        with_groups: bool = True,
        utc_offset_minutes: int = 0,
        cache_key: str | None = None,
        session: Session = INJECTED_SESSION,
        **filter_kwargs: Any,
    ) -> tuple[list[int], list[tuple[str, int]]]:
        """Return every tile's ID in gallery order and where each sort group starts.

        Args:
            query: the filtered gallery query.
            unfiltered_query: the same query before `filter_roms`.
            utc_offset_minutes: the caller's offset, for the years of a timestamp sort.
            filter_kwargs: the rest of `filter_roms`'s arguments.

        Returns:
            The IDs when `with_ids` is set, and the groups in gallery order when
            `with_groups` is set. A text sort groups by first letter and the other
            sorts by `sort_bucket`. There are no groups when search relevance leads.
        """
        bucketed = sort_key.column.key in BUCKETED_SORT_KEYS
        with_groups = (
            with_groups
            and (bucketed or _is_lexical(sort_key.column))
            and not self._search_relevance_leads(order_by, filters.search_term)
        )
        if not with_groups:
            if not with_ids:
                return [], []
            ids = self.get_rom_id_index(
                query=query, cache_key=cache_key, session=session
            )
            return ids, []

        if not splits_by_local_year(sort_key.column.key):
            utc_offset_minutes = 0
        cached_ids: list[int] = []
        if cache_key:
            version = _filter_values_cache_version()
            id_key = _rom_id_index_redis_key(cache_key, version)
            group_key = _char_index_redis_key(cache_key, version)
            if utc_offset_minutes:
                group_key = f"{group_key}:utc{utc_offset_minutes:+d}"
            with sync_cache.pipeline(transaction=False) as pipe:
                pipe.get(group_key)
                pipe.lrange(id_key, 0, -1)
                cached_groups, raw_ids = pipe.execute()
            cached_ids = [int(rom_id) for rom_id in raw_ids]
            # An index request rebuilds groups cached without their id list.
            if cached_groups is not None and (cached_ids or not with_ids):
                return cached_ids if with_ids else [], json.loads(cached_groups)

        bucket = (
            self._gallery_bucket(query, sort_key, utc_offset_minutes, session=session)
            if bucketed
            else None
        )
        ids = []
        if bucket is not None and not with_ids and not cached_ids:
            groups = self._count_bucket_starts(
                query,
                bucket,
                descending=filter_kwargs.get("order_dir") == "desc",
                session=session,
            )
        else:
            rows = self._gallery_index_rows(
                query,
                unfiltered_query,
                filters,
                sort_key=sort_key,
                order_by=order_by,
                visibility=visibility,
                bucket=bucket,
                session=session,
                **filter_kwargs,
            )
            fetched: Sequence[Any] = session.execute(rows).all()
            ids = [row[0] for row in fetched]
            if cached_ids:
                # Pages read the cached id list, so the groups are placed along it.
                by_id = {row[0]: row for row in fetched}
                fetched = [by_id.get(rom_id) for rom_id in cached_ids]
            groups = self._group_starts(fetched, bucket)

        if cache_key:
            # Only an index request builds the id list that pages read.
            if with_ids and not cached_ids:
                _store_versioned_id_list(id_key, version, ids)
            _store_versioned_cache(group_key, version, groups)
        return (cached_ids or ids) if with_ids else [], groups

    def _gallery_bucket(
        self,
        query: RomSelect,
        sort_key: _GallerySortKey,
        utc_offset_minutes: int,
        *,
        session: Session,
    ) -> SortBucket | None:
        """Group by whatever `query` orders by, which a grouped query may replace."""
        column = query.get_execution_options().get(_GROUP_SORT_COLUMN_OPTION)
        if column is None:
            column = _zero_unset_folded(sort_key.column)
        platform_names: dict[int, str] = {}
        if sort_key.column.key == PLATFORM_KEY:
            platforms = session.execute(
                select(
                    Platform.id, Platform.custom_name, Platform.name, Platform.fs_slug
                )
            ).all()
            names = {row.id: row.custom_name or row.name for row in platforms}
            shared = Counter(names.values())
            # A shared label would file one platform's games under the other's.
            platform_names = {
                row.id: (
                    f"{names[row.id]} ({row.fs_slug})"
                    if shared[names[row.id]] > 1
                    else names[row.id]
                )
                for row in platforms
            }
        return sort_bucket(
            sort_key.column.key, column, platform_names, utc_offset_minutes
        )

    @staticmethod
    def _group_starts(
        rows: Sequence[Any], bucket: SortBucket | None
    ) -> list[tuple[str, int]]:
        """Return each group's label and first position along `rows`, in order.

        Args:
            rows: `_gallery_index_rows` results, with None for a tile the query lost.
            bucket: the grouping those rows carry, or None for first letters.
        """
        if bucket is not None:
            lost = object()
            values = [lost if row is None else row[1] for row in rows]
            # Building the map from the end keeps each value's first position
            # without a Python loop over every tile.
            first = dict(
                zip(reversed(values), range(len(values) - 1, -1, -1), strict=True)
            )
            first.pop(lost, None)
            # A label two values share keeps its first position.
            labelled: dict[str, int] = {}
            for value, start in sorted(first.items(), key=lambda item: item[1]):
                labelled.setdefault(bucket.label(value), start)
            return list(labelled.items())

        # Maps each letter group to its label and first position.
        starts: dict[Any, tuple[str, int]] = {}
        for position, row in enumerate(rows):
            if row is None:
                continue
            _, letter, *weight = row
            if letter is None:
                continue
            group = weight[0] if weight else letter
            label, start = starts.get(group, (letter, position))
            # The lowest spelling labels the group, so a plain letter covers its
            # accented forms.
            starts[group] = (min(label, letter), start)
        return sorted(starts.values(), key=lambda group: group[1])

    @staticmethod
    def _count_bucket_starts(
        query: RomSelect,
        bucket: SortBucket,
        *,
        descending: bool,
        session: Session,
    ) -> list[tuple[str, int]]:
        """Like `_group_starts`, but from a count per bucket instead of every tile."""
        # Grouping a subquery's column keeps the expression's binds in one place,
        # which PostgreSQL needs to match SELECT against GROUP BY.
        values = (
            query.with_only_columns(bucket.expression.label("bucket"))
            .order_by(None)
            .subquery()
        )
        counts = (
            select(values.c.bucket, func.count())
            .group_by(values.c.bucket)
            .order_by(nulls_last(values.c.bucket, descending))
        )
        labelled: dict[str, int] = {}
        offset = 0
        for value, count in session.execute(counts).all():
            labelled.setdefault(bucket.label(value), offset)
            offset += count
        return list(labelled.items())

    def _search_relevance_leads(self, order_by: str, search_term: str | None) -> bool:
        """Whether a gallery query orders by search relevance ahead of its sort key."""
        if order_by or not search_term:
            return False
        return bool(self._build_search_phrases(search_term)) or any(
            len(term) >= SEARCH_RANK_MIN_LENGTH for term in _search_terms(search_term)
        )

    def _gallery_order_clauses(
        self,
        *,
        order_by: str,
        order_dir: str,
        sort_column: Any,
        nulls_last: bool,
        search_term: str | None,
        id_column: Any = Rom.id,
    ) -> list[Any]:
        relevance_leads = self._search_relevance_leads(order_by, search_term)
        # Relevance has no direction, so its ties always run A to Z.
        descending = order_dir == "desc" and not relevance_leads
        if nulls_last:
            nulls_last_clause, order_clause = _nulls_last_ordering(
                sort_column, descending
            )
        else:
            nulls_last_clause = None
            order_clause = sort_column.desc() if descending else sort_column.asc()

        # Ties are common on every sort key here and the gallery pages by
        # offset, so without a unique final key a rom can repeat in one window
        # and vanish from the next. The id follows the sort direction because a
        # mixed-direction pair forces a filesort.
        tiebreaker = id_column.desc() if descending else id_column.asc()

        sort_clauses: list[Any] = [order_clause]
        phrases = self._build_search_phrases(search_term) if search_term else []
        relevance = [_search_relevance(phrases).desc()] if phrases else []
        # Phrase relevance breaks an explicit sort's ties. With no sort, the rank
        # (which reads provider metadata) and relevance lead, and name breaks ties.
        if order_by:
            sort_clauses.extend(relevance)
        elif relevance_leads and search_term:
            sort_clauses[:0] = [
                _search_rank(_search_terms(search_term)).desc(),
                *relevance,
            ]

        return [
            clause
            for clause in (nulls_last_clause, *sort_clauses, tiebreaker)
            if clause is not None
        ]

    def get_roms_query(
        self,
        *,
        order_by: str = "",
        order_dir: str = "asc",
        search_term: str | None = None,
        user_id: int | None = None,
    ) -> tuple[RomSelect, _GallerySortKey]:
        query = self._join_rom_user(select(Rom), user_id)
        order_dir = order_dir.lower()

        sort_key = _resolve_gallery_sort_key(order_by, user_id)
        if sort_key.source == "rom_metadata":
            query = query.outerjoin(RomMetadata, RomMetadata.rom_id == Rom.id)

        order_clauses = self._gallery_order_clauses(
            order_by=order_by,
            order_dir=order_dir,
            sort_column=_zero_unset_folded(sort_key.column),
            nulls_last=sort_key.nullable,
            search_term=search_term,
        )

        return query.order_by(*order_clauses), sort_key

    def get_page_rows_query(
        self,
        page_ids: Sequence[int],
        *,
        visibility: RomVisibilityFilter,
        include_file_stats: bool = False,
    ) -> RomSelect:
        """The rows of one page, loaded by id with none of the filters re-run."""
        # The only access check on caller-supplied ids, and it also catches a
        # cached id index that predates a rule change.
        return (
            select(Rom)
            .where(Rom.id.in_(page_ids), *visibility.clauses())
            .options(
                *_rom_card_loaders(
                    files=False,
                    file_stats=include_file_stats,
                    siblings=False,
                    notes=False,
                )
            )
        )

    def _scoped_roms_query(
        self,
        *,
        session: Session,
        include_related: bool = True,
        **kwargs: Any,
    ) -> RomSelect:
        """The filtered, ordered query `get_roms_scalar` and `get_rom_ids` both run."""
        order_by = kwargs.get("order_by", "")
        order_dir = kwargs.get("order_dir", "asc")
        user_id = kwargs.get("user_id", None)

        query, sort_key = self.get_roms_query(
            order_by=order_by,
            order_dir=order_dir,
            search_term=kwargs.get("search_term", None),
            user_id=user_id,
        )

        return self.filter_roms(
            query=query,
            # Extra keys (ordering, loading flags) are not filters; ignored here.
            filters=RomFilterParams.model_validate(kwargs),
            sort_key=sort_key,
            order_by=order_by,
            order_dir=order_dir,
            user_id=user_id,
            released_days=kwargs.get("released_days", None),
            released_before_year=kwargs.get("released_before_year", None),
            # File loaders need the entity too, so they ride the same flag.
            include_files=include_related and kwargs.get("include_files", False),
            include_related=include_related,
            visibility=kwargs.get("visibility", UNRESTRICTED),
            session=session,
        )

    @begin_session
    def get_roms_scalar(
        self,
        *,
        session: Session = INJECTED_SESSION,
        **kwargs: Any,
    ) -> Sequence[Rom]:
        query = self._scoped_roms_query(session=session, **kwargs)
        return session.scalars(query).all()

    @begin_session
    def get_rom_ids(
        self,
        *,
        session: Session = INJECTED_SESSION,
        **kwargs: Any,
    ) -> list[int]:
        """Every matching rom id, in query order."""
        query = self._scoped_roms_query(
            session=session, include_related=False, **kwargs
        )
        return list(session.scalars(query.with_only_columns(Rom.id)).all())

    @begin_session
    def get_hidden_rom_ids_among(
        self,
        rom_ids: Sequence[int],
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> set[int]:
        """Of `rom_ids`, the subset `visibility` hides from the caller."""
        candidates = set(rom_ids)
        # A hide row outlives its ROM, so direct hides match by id with no lookup.
        hidden = candidates & visibility.hidden_rom_ids
        rest = candidates - hidden
        row_hidden = visibility.row_hidden_clause()
        if rest and row_hidden is not None:
            hidden.update(
                session.scalars(
                    select(Rom.id).where(Rom.id.in_(rest), row_hidden)
                ).all()
            )
        return hidden

    @begin_session
    def get_rom_id_index(
        self,
        query: RomSelect,
        *,
        cache_key: str | None = None,
        session: Session = INJECTED_SESSION,
    ) -> list[int]:
        """Return every matching rom id in query order.

        The list backs the gallery's virtual scroll, so it spans the whole
        result set (not a page). Building it can run the sibling-dedup window
        over the full set, so a keyed list is memoised under the same versioned
        cache as the other gallery sidecars.
        """
        redis_key: str | None = None
        version: str | None = None
        if cache_key:
            version = _filter_values_cache_version()
            redis_key = _rom_id_index_redis_key(cache_key, version)
            cached = sync_cache.lrange(redis_key, 0, -1)
            if cached:
                return [int(rom_id) for rom_id in cached]

        ids = list(session.scalars(query.with_only_columns(Rom.id)).all())

        if redis_key is not None and version is not None:
            _store_versioned_id_list(redis_key, version, ids)
        return ids

    @staticmethod
    def get_cached_rom_id_page(
        cache_key: str, offset: int, limit: int
    ) -> tuple[list[int], int] | None:
        """One window of a cached id list and the list's length, without building it.

        Returns:
            None on a miss; only the full index readers write the list.
        """
        redis_key = _rom_id_index_redis_key(cache_key, _filter_values_cache_version())
        with sync_cache.pipeline(transaction=False) as pipe:
            pipe.lrange(redis_key, offset, offset + limit - 1)
            pipe.llen(redis_key)
            window, length = pipe.execute()
        if not length:
            return None
        return [int(rom_id) for rom_id in window], int(length)

    @begin_session
    def get_rom_count(
        self,
        query: RomSelect,
        *,
        session: Session = INJECTED_SESSION,
    ) -> int:
        """Count matching roms without materialising their ids.

        For callers that need a page and its total but not the full
        ordered id list, so the database can serve the page from the
        sort index instead of scanning the whole library.
        """
        return (
            session.scalar(
                select(func.count()).select_from(query.order_by(None).subquery())
            )
            or 0
        )

    @begin_session
    def get_random_rom_id(
        self,
        query: RomSelect,
        *,
        session: Session = INJECTED_SESSION,
    ) -> int | None:
        """Pick one rom id at random, uniformly, from a filtered query.

        Two mechanisms, both uniform. First a batch of random primary keys is
        offered to the query: every id in the table is equally likely to be
        offered, so any hit is an unbiased pick, and the whole batch costs one
        index lookup per candidate no matter how large the library is.

        A batch misses when the query matches too little of the id space (a
        scoped gallery, an id range left full of gaps by deletions). It then
        falls back to counting the set and taking the row at a random position
        in it. That reads no rows, only index entries, since the statement
        selects nothing but the id.
        """
        id_query = query.order_by(None).with_only_columns(Rom.id)

        # Bounds come from the table rather than the filtered set: they only
        # need to cover it, and MIN/MAX over an untouched primary key are two
        # index seeks, where the same pair over a joined and filtered set is a
        # scan of it.
        lowest, highest = session.execute(
            select(func.min(Rom.id), func.max(Rom.id))
        ).one()
        if lowest is None or highest is None:
            return None

        span = highest - lowest + 1
        candidates = {
            lowest + secrets.randbelow(span) for _ in range(RANDOM_ID_SAMPLE_SIZE)
        }
        hits = session.scalars(id_query.where(Rom.id.in_(candidates))).all()
        if hits:
            return secrets.choice(hits)

        total = self.get_rom_count(query=query, session=session)
        if total == 0:
            return None
        return session.scalar(id_query.limit(1).offset(secrets.randbelow(total)))

    @begin_session
    def get_roms_by_fs_name(
        self,
        platform_id: int,
        fs_names: Iterable[str],
        session: Session = INJECTED_SESSION,
    ) -> dict[str, Rom]:
        """Retrieve a dictionary of roms keyed by their full path (fs_path/fs_name).

        Filters by file name for an indexed lookup, but keys the result on the
        full path so identically-named files in different folders (custom
        library structures) remain distinct.

        Eager-loads only `platform` (used downstream by the scan loop via
        `rom.platform_slug` / `rom.platform.fs_slug`). This deliberately
        avoids `with_details`, whose full relationship eager-load is
        wasted work for the scan-skip decision on large platforms. Files are
        left unloaded so a batch never holds every file row of its roms at once.
        """
        roms = (
            session.scalars(
                select(Rom)
                .options(selectinload(Rom.platform))
                .where(
                    and_(
                        Rom.platform_id == platform_id,
                        Rom.fs_name.in_(fs_names),
                    )
                )
            )
            .unique()
            .all()
        )

        return {rom.full_path: rom for rom in roms}

    @begin_session
    def get_roms_by_fs_names_no_ext(
        self,
        fs_names_no_ext: Iterable[str],
        session: Session = INJECTED_SESSION,
    ) -> list[Rom]:
        """ROMs on any platform with one of these extensionless file names, in any case."""
        names = list(dict.fromkeys(fs_names_no_ext))
        roms: list[Rom] = []
        for i in range(0, len(names), 1000):
            batch = names[i : i + 1000]
            # MariaDB's collation already ignores case; PostgreSQL reads the
            # lowercased index instead.
            matches_name = DialectCase(
                postgresql=func.lower(Rom.fs_name_no_ext).in_(
                    {name.lower() for name in batch}
                ),
                mysql=Rom.fs_name_no_ext.in_(batch),
            )
            roms += session.scalars(
                select(Rom).options(selectinload(Rom.platform)).where(matches_name)
            ).all()

        # Id order keeps an ambiguous name resolving the same way on every sync.
        return sorted(roms, key=lambda rom: rom.id)

    @begin_session
    def get_roms_by_file_name_prefixes(
        self,
        prefixes: Iterable[str],
        session: Session = INJECTED_SESSION,
    ) -> list[tuple[str, Rom]]:
        """Each file whose name starts with one of `prefixes`, in any case, with its ROM.

        Returns:
            (file name, owning ROM) pairs, in ROM id order.
        """
        unique = list(dict.fromkeys(prefixes))
        rows: list[tuple[str, Rom]] = []
        for batch in batched(unique, 100, strict=False):
            rows += session.execute(
                select(RomFile.file_name, Rom)
                .join(Rom, Rom.id == RomFile.rom_id)
                .options(selectinload(Rom.platform))
                .where(
                    or_(
                        *(
                            RomFile.file_name.istartswith(prefix, autoescape=True)
                            for prefix in batch
                        )
                    )
                )
            ).all()

        return sorted(rows, key=lambda row: (row[1].id, row[0]))

    @begin_session
    def update_rom(
        self,
        id: int,
        data: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> Rom:
        if "name_sort_key" in data and "name_sort_key_custom" not in data:
            # A key written without saying otherwise is the caller's own choice.
            data = {**data, "name_sort_key_custom": data["name_sort_key"] is not None}
        if "name" in data and "name_sort_key" not in data:
            # Re-derive the key from the new name unless it is a custom one.
            # Mirrors the `@validates` logic, which the bulk update() bypasses.
            if not session.get_one(Rom, id).name_sort_key_custom:
                data = {**data, "name_sort_key": compute_name_sort_key(data["name"])}

        if data.keys() & SEARCH_TITLE_COLUMNS:
            # The bulk update() skips the mapper event that keeps this in sync.
            stored = session.get_one(Rom, id)
            data = {
                **data,
                "search_titles": compute_search_titles(
                    data.get("name", stored.name),
                    {
                        column: data.get(column, getattr(stored, column))
                        for column, _ in ALTERNATIVE_NAME_SOURCES
                    },
                    fs_name=data.get("fs_name", stored.fs_name),
                ),
            }

        # The bulk update() skips the mapper events that keep these in sync.
        derived = [d for d in _DERIVED_ROM_COLUMNS if data.keys() & d[1]]
        missing = list(
            dict.fromkeys(c for _, cols, _ in derived for c in cols if c not in data)
        )
        stored_sources: dict[str, Any] = (
            session.execute(
                select(*(getattr(Rom, c) for c in missing)).where(Rom.id == id)
            )
            .one()
            ._asdict()
            if missing
            else {}
        )
        sources = {**stored_sources, **data}
        data = {
            **data,
            **{
                target: compute({c: sources[c] for c in cols})
                for target, cols, compute in derived
            },
        }

        if "fs_name" in data:
            parts = compute_file_name_parts(data["fs_name"])
            data = {
                **data,
                "fs_name_no_tags": parts.no_tags,
                "fs_name_no_ext": parts.no_ext,
                "fs_extension": parts.extension,
            }

        physical_key: FileKey | None = None
        if "fs_name" in data or "fs_path" in data:
            # The unique index reads the digest, so whichever half the caller
            # left out has to come from the stored row.
            stored = session.get_one(Rom, id)
            data = {
                **data,
                "full_path_hash": compute_full_path_hash(
                    data.get("fs_path", stored.fs_path),
                    data.get("fs_name", stored.fs_name),
                ),
            }
            if stored.never_has_file and data.get("fs_name") not in (
                None,
                stored.fs_name,
            ):
                physical_key = FileKey.of_physical(stored)

        session.execute(
            update(Rom)
            .where(Rom.id == id)
            .values(**data)
            .execution_options(synchronize_session="evaluate")
        )
        if data.keys() & IDENTITY_KEY_SOURCE_COLUMNS:
            sibling_groups.regroup(session, [id])
        rom = session.scalars(select(Rom).filter_by(id=id)).one()
        if physical_key is not None:
            renamed = FileKey.of_physical(rom)
            move_channels(session, id, {physical_key: [renamed]})
            link_channels_to_keys(session, id, rom.platform_id, [renamed])
        return rom

    @begin_session
    def convert_rom_to_folder(
        self,
        id: int,
        folder: str,
        file_path: str,
        session: Session = INJECTED_SESSION,
    ) -> None:
        parts = compute_file_name_parts(folder)
        stored = session.scalars(select(Rom).filter_by(id=id)).one()
        session.execute(
            update(Rom)
            .where(Rom.id == id)
            .values(
                fs_name=folder,
                fs_name_no_tags=parts.no_tags,
                fs_name_no_ext=parts.no_ext,
                fs_extension=parts.extension,
                full_path_hash=compute_full_path_hash(stored.fs_path, folder),
                search_titles=compute_search_titles(
                    stored.name, alternative_name_metadata(stored), fs_name=folder
                ),
            )
        )
        session.execute(
            update(RomFile).where(RomFile.rom_id == id).values(file_path=file_path)
        )

    @begin_session
    def delete_rom(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        # Read the siblings first, since deleting the ROM cascades to its group row.
        former_siblings = sibling_groups.group_members(session, [id]) - {id}
        session.execute(
            delete(Rom)
            .where(Rom.id == id)
            .execution_options(synchronize_session="evaluate")
        )
        if former_siblings:
            sibling_groups.regroup(session, former_siblings)
        session.info[FILTER_VALUES_BUMP_KEY] = True

    @begin_session
    def get_missing_rom_ids(
        self,
        platform_id: int,
        session: Session = INJECTED_SESSION,
    ) -> set[int]:
        """Return the ids of a platform's ROMs currently flagged missing."""
        return set(
            session.scalars(
                select(Rom.id).where(
                    and_(
                        Rom.platform_id == platform_id,
                        Rom.missing_from_fs.is_(True),
                    )
                )
            ).all()
        )

    @begin_session
    def bulk_mark_present(
        self,
        platform_id: int,
        rom_ids: list[int],
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Bulk set missing_from_fs=False for a list of ROM IDs.

        Only rows that actually flip are written, so a re-scan of an
        unchanged platform issues no updates and leaves `updated_at`
        untouched, keeping it a usable incremental signal.
        """
        if not rom_ids:
            return

        for i in range(0, len(rom_ids), 1000):
            chunk = rom_ids[i : i + 1000]
            session.execute(
                update(Rom)
                .where(
                    and_(
                        Rom.platform_id == platform_id,
                        Rom.id.in_(chunk),
                        Rom.missing_from_fs.is_(True),
                    )
                )
                .values(missing_from_fs=False)
                .execution_options(synchronize_session="evaluate")
            )

    @begin_session
    def get_sort_keys_after_id(
        self,
        after_id: int,
        limit: int,
        session: Session = INJECTED_SESSION,
    ) -> list[tuple[int, str | None, str | None, bool]]:
        """A page of `(id, name, name_sort_key, name_sort_key_custom)` after `after_id`."""
        rows = session.execute(
            select(Rom.id, Rom.name, Rom.name_sort_key, Rom.name_sort_key_custom)
            .where(Rom.id > after_id)
            .order_by(Rom.id)
            .limit(limit)
        ).all()
        return [(rom_id, name, key, custom) for rom_id, name, key, custom in rows]

    @begin_session
    def replace_derived_sort_keys(
        self,
        replacements: Mapping[int, tuple[str | None, str]],
        session: Session = INJECTED_SESSION,
    ) -> int:
        """Re-derive sort keys, each only while its name is the one it was derived from.

        Args:
            replacements: ROM id to its (name, new sort key).

        Returns:
            How many keys were replaced.
        """
        replaced = 0
        for rom_id, (name, new) in replacements.items():
            # Exact, so an accent-only rename still counts as a change of name.
            same_name = (
                Rom.name.is_(None) if name is None else exact_equals(Rom.name, name)
            )
            replaced += affected_rows(
                session.execute(
                    update(Rom)
                    .where(
                        Rom.id == rom_id, same_name, Rom.name_sort_key_custom.is_(False)
                    )
                    .values(name_sort_key=new)
                    .execution_options(synchronize_session=False)
                )
            )
        if replaced:
            session.info[FILTER_VALUES_BUMP_KEY] = True
        return replaced

    @begin_session
    def mark_missing_roms(
        self,
        platform_id: int,
        fs_roms_to_keep: list[str],
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Rom]:
        """Sync `missing_from_fs` for a platform against the keep-list.

        The keep-list holds rom full paths (fs_path/fs_name) so that
        identically-named files in different folders are tracked
        independently under a custom library structure.

        Reads the rows once and writes only those whose state actually
        changes, so a re-scan of an unchanged platform issues no updates.
        """
        keep_set = set(fs_roms_to_keep)
        # Games without a file on disk must never be flagged missing.
        rows = session.execute(
            select(Rom.id, Rom.fs_path, Rom.fs_name, Rom.missing_from_fs).where(
                and_(
                    Rom.platform_id == platform_id,
                    not_(rom_without_file()),
                )
            )
        ).all()

        flips: dict[bool, list[int]] = {True: [], False: []}
        for rom_id, fs_path, fs_name, was_missing in rows:
            is_missing = f"{fs_path}/{fs_name}" not in keep_set
            if is_missing != was_missing:
                flips[is_missing].append(rom_id)

        for desired, ids in flips.items():
            for i in range(0, len(ids), 1000):
                session.execute(
                    update(Rom)
                    .where(Rom.id.in_(ids[i : i + 1000]))
                    .values(missing_from_fs=desired)
                    .execution_options(synchronize_session="evaluate")
                )

        return (
            session.scalars(
                # The returned instances are detached, so `fs_path` is loaded up
                # front for callers reading `rom.full_path`.
                select(Rom)
                .options(load_only(Rom.id, Rom.fs_name, Rom.fs_path))
                .where(
                    and_(
                        Rom.platform_id == platform_id,
                        Rom.missing_from_fs.is_(True),
                        not_(rom_without_file()),
                    )
                )
                .order_by(Rom.fs_name.asc())
            )
            .unique()
            .all()
        )

    @begin_session
    def add_rom_user(
        self,
        rom_id: int,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> RomUser:
        """Insert a RomUser, or return the one a concurrent writer inserted first."""
        rom_user = RomUser(rom_id=rom_id, user_id=user_id)
        try:
            with session.begin_nested():
                session.add(rom_user)
                session.flush()
        except IntegrityError:
            existing = self.get_rom_user(rom_id, user_id, session=session)
            if existing is None:
                raise
            return existing
        # A fresh row's zero defaults replace NULL sort keys, which moves
        # this user's RomUser-sorted order.
        _queue_user_cache_bumps(session, user_id, sort_keys=True)
        return rom_user

    @begin_session
    def get_rom_user(
        self,
        rom_id: int,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> RomUser | None:
        return session.scalar(
            select(RomUser).filter_by(rom_id=rom_id, user_id=user_id).limit(1)
        )

    @begin_session
    def set_rom_user_statuses(
        self,
        user_id: int,
        statuses: Mapping[int, RomUserStatus],
        *,
        session: Session = INJECTED_SESSION,
    ) -> int:
        """Set one user's status on many ROMs, creating missing rows and sparing user-owned statuses.

        Returns:
            How many rows had their status changed.
        """
        rom_ids_by_status: dict[RomUserStatus, list[int]] = {}
        for rom_id, status in statuses.items():
            rom_ids_by_status.setdefault(status, []).append(rom_id)

        postgresql = is_postgresql(session.get_bind())
        updated = 0
        for status, rom_ids in rom_ids_by_status.items():
            for chunk in batched(rom_ids, _ROM_USER_WRITE_BATCH_SIZE, strict=False):
                # Skipping duplicates in the INSERT takes no prior read, whose MariaDB
                # snapshot would hide (and then refuse) a row another writer commits.
                rows = [{"rom_id": rom_id, "user_id": user_id} for rom_id in chunk]
                insert_missing: Insert
                if postgresql:
                    insert_missing = (
                        sa_pg.insert(RomUser)
                        .values(rows)
                        .on_conflict_do_nothing(index_elements=["rom_id", "user_id"])
                    )
                else:
                    insert_missing = (
                        sa_mysql.insert(RomUser).values(rows).prefix_with("IGNORE")
                    )
                session.execute(insert_missing)

                # The guard is in the WHERE clause, so a status the user sets
                # while this runs is never overwritten.
                set_status = (
                    update(RomUser)
                    .where(
                        RomUser.user_id == user_id,
                        RomUser.rom_id.in_(chunk),
                        or_(
                            RomUser.status.is_(None),
                            RomUser.status.not_in(
                                (status, *_USER_OWNED_ROM_USER_STATUSES)
                            ),
                        ),
                    )
                    .values(status=status)
                    .execution_options(synchronize_session=False)
                )
                updated += affected_rows(session.execute(set_status))

        # A freshly inserted row has no status, so the UPDATE counts it too.
        if updated:
            _queue_user_cache_bumps(session, user_id, sort_keys=True, feed=True)
        return updated

    @begin_session
    def update_rom_user(
        self,
        id: int,
        data: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> RomUser | None:
        session.execute(
            update(RomUser)
            .where(RomUser.id == id)
            .values(**data)
            .execution_options(synchronize_session="evaluate")
        )

        rom_user = session.scalars(select(RomUser).filter_by(id=id)).one_or_none()
        if not rom_user:
            return None

        # Other RomUser columns can back a sort (hidden bumps the global version,
        # pinned_media sorts nothing); main-sibling picks move grouped sets.
        _queue_user_cache_bumps(
            session,
            rom_user.user_id,
            sort_keys=bool(data.keys() - {"hidden", "pinned_media"}),
            siblings="is_main_sibling" in data,
            feed=bool(RECOMMENDATION_SEED_FIELDS & data.keys()),
        )

        if not data.get("is_main_sibling", False):
            return rom_user

        rom = self.get_rom(rom_user.rom_id)
        if not rom:
            return rom_user

        session.execute(
            update(RomUser)
            .where(
                and_(
                    RomUser.rom_id.in_(r.id for r in rom.sibling_roms),
                    RomUser.user_id == rom_user.user_id,
                )
            )
            .values(is_main_sibling=False)
        )

        return rom_user

    def _lock_rom_file_and_roms(
        self, rom_file_id: int, other_rom_ids: Iterable[int], session: Session
    ) -> set[int] | None:
        """Lock a file's owning rom and `other_rom_ids`, then the file row.

        Returns:
            Every rom id locked, or None if the file does not exist.

        Raises:
            RomFileOwnerChangedError: a concurrent move changed the owner first.
        """
        # All rom locks go in one sorted batch before the file lock, the order
        # folder conversion writes in, so no two writers can wait on each other.
        owner = session.scalar(select(RomFile.rom_id).where(RomFile.id == rom_file_id))
        if owner is None:
            return None
        locked = {owner, *other_rom_ids}
        self._lock_rom_rows(locked, session)
        confirmed = session.scalar(
            select(RomFile.rom_id).where(RomFile.id == rom_file_id).with_for_update()
        )
        if confirmed is None:
            return None
        if confirmed not in locked:
            raise RomFileOwnerChangedError(rom_file_id)
        return locked

    def _lock_rom_rows(self, rom_ids: Iterable[int], session: Session) -> None:
        """Serialise writers of these roms' files so each size total counts the others'."""
        # Taken before the file write, whose foreign key check would otherwise
        # share-lock the row first; in id order so two moves cannot deadlock.
        for rom_id in sorted(set(rom_ids)):
            session.execute(
                select(Rom.id).where(Rom.id == rom_id).with_for_update(key_share=True)
            )

    def _recompute_fs_size_bytes(self, rom_id: int, session: Session) -> None:
        """Re-derive the size the gallery sorts on from the rom's file rows."""
        # Summed inside the UPDATE, which MariaDB reads with locks rather than
        # from the transaction snapshot; the caller holds `_lock_rom_rows`.
        total = (
            select(func.coalesce(func.sum(RomFile.file_size_bytes), 0))
            .where(RomFile.rom_id == rom_id)
            .scalar_subquery()
        )
        session.execute(
            update(Rom)
            .where(Rom.id == rom_id)
            .values(fs_size_bytes=total)
            .execution_options(synchronize_session="fetch")
        )
        session.info[FILTER_VALUES_BUMP_KEY] = True

    @begin_session
    def add_rom_file(
        self,
        rom_file: RomFile,
        session: Session = INJECTED_SESSION,
    ) -> RomFile:
        rom_ids = (
            self._lock_rom_file_and_roms(rom_file.id, [rom_file.rom_id], session)
            if rom_file.id is not None
            else None
        )
        if rom_ids is None:
            rom_ids = {rom_file.rom_id}
            self._lock_rom_rows(rom_ids, session)
        merged = session.merge(rom_file)
        session.flush()
        for rom_id in sorted(rom_ids):
            self._recompute_fs_size_bytes(rom_id, session)
        return merged

    def _apply_scanned_rom_file(
        self,
        row: RomFile,
        scanned: RomFile,
        rom_id: int,
    ) -> str | None:
        """Copy a scanned file onto its row, with its track metadata.

        Returns the cover path this update orphaned, if any.
        """
        # Ids rom-converto or sigil didn't read this pass are reusable only when
        # they still describe the same content.
        same_content = _same_content(row, scanned)
        keep_when_unset: frozenset[str] = frozenset()
        if same_content:
            keep_when_unset |= frozenset(SIGIL_FILE_COLUMNS)
            if scanned.converto_read_at is None:
                keep_when_unset |= {"title_id", "title_version", "converto_read_at"}
        _copy_scanned_columns(
            scanned,
            row,
            ROM_FILE_SCANNED_COLUMNS,
            RomFile,
            keep_when_unset=keep_when_unset,
        )

        if row.missing_from_fs:
            row.missing_from_fs = False

        scanned_meta = scanned.track_meta
        if scanned_meta is None:
            orphaned = row.track_meta.cover_path if row.track_meta else None
            row.track_meta = None
            return orphaned

        meta = row.track_meta
        if meta is None:
            meta = TrackMeta(rom_id=rom_id)
            row.track_meta = meta

        meta.rom_id = rom_id
        # The scanner only flags whether a cover exists
        _copy_scanned_columns(
            scanned_meta,
            meta,
            TRACK_META_SCANNED_COLUMNS,
            TrackMeta,
            keep_when_unset=frozenset({"cover_path"}),
        )

        return None

    @begin_session
    def sync_rom_files(
        self,
        rom_id: int,
        scanned_files: Sequence[RomFile],
        session: Session = INJECTED_SESSION,
    ) -> SyncedRomFiles:
        """Reconcile a ROM's file rows against a fresh scan, preserving row ids.

        Rows are matched by path first, then by content hash, so a file renamed
        or moved inside the ROM keeps its id, its `created_at` and its track
        metadata instead of being deleted and re-inserted. Rows left unmatched
        are deleted, and only columns that actually changed are written, so
        re-scanning an unchanged ROM issues no updates.

        Returns the persisted rows in scan order, plus the soundtrack covers
        left behind by dropped track metadata for the caller to unlink.
        """
        existing = (
            session.scalars(
                select(RomFile)
                .options(selectinload(RomFile.track_meta))
                .filter_by(rom_id=rom_id)
            )
            .unique()
            .all()
        )

        unmatched = {row.id: row for row in existing}
        by_path = {(row.file_path, row.file_name): row for row in existing}

        pairs: list[tuple[RomFile, RomFile | None]] = []
        unpaired_indexes: list[int] = []

        for scanned in scanned_files:
            row = by_path.get((scanned.file_path, scanned.file_name))
            if row is None and scanned.id is not None and scanned.id in unmatched:
                # A reused row renamed in place is still that row.
                row = unmatched[scanned.id]
            if row is not None and row.id in unmatched:
                del unmatched[row.id]
                pairs.append((scanned, row))
            else:
                unpaired_indexes.append(len(pairs))
                pairs.append((scanned, None))

        if unpaired_indexes and unmatched:
            # Identical copies map to the same content key, so keep only keys
            # that identify a single row rather than pairing them arbitrarily.
            by_content: dict[tuple[str, str, str], RomFile | None] = {}
            for row in unmatched.values():
                key = _rom_file_content_key(row)
                if key is not None:
                    by_content[key] = None if key in by_content else row

            for index in unpaired_indexes:
                scanned, _ = pairs[index]
                key = _rom_file_content_key(scanned)
                if key is None:
                    continue
                row = by_content.get(key)
                if row is None:
                    continue
                del unmatched[row.id]
                by_content[key] = None
                pairs[index] = (scanned, row)

        saved: list[RomFile] = []
        orphaned_cover_paths: list[str] = []
        for scanned, row in pairs:
            if row is None:
                row = RomFile(rom_id=rom_id)
                session.add(row)
            orphaned = self._apply_scanned_rom_file(row, scanned, rom_id)
            if orphaned:
                orphaned_cover_paths.append(orphaned)
            saved.append(row)

        if unmatched:
            # Deleting a row cascades its track metadata, so its cover would
            # otherwise be left on disk with nothing pointing at it.
            orphaned_cover_paths.extend(
                row.track_meta.cover_path
                for row in unmatched.values()
                if row.track_meta and row.track_meta.cover_path
            )
            session.execute(
                delete(RomFile)
                .where(RomFile.id.in_(list(unmatched)))
                .execution_options(synchronize_session="evaluate")
            )

        session.flush()
        platform_id = session.scalar(select(Rom.platform_id).where(Rom.id == rom_id))
        if platform_id is not None:
            link_channels_to_keys(
                session, rom_id, platform_id, [FileKey.of_file(f) for f in saved]
            )
        return SyncedRomFiles(files=saved, orphaned_cover_paths=orphaned_cover_paths)

    @begin_session
    def get_rom_file_by_id(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> RomFile | None:
        return session.scalar(
            select(RomFile)
            .options(
                selectinload(RomFile.track_meta),
                selectinload(RomFile.doc_meta),
                # `is_top_level` reads `rom.full_path`, and callers validate the
                # row as a schema after this session has closed.
                joinedload(RomFile.rom).load_only(Rom.fs_path, Rom.fs_name),
            )
            .filter_by(id=id)
            .limit(1)
        )

    @begin_session
    def get_rom_files_by_ids(
        self,
        ids: Sequence[int],
        session: Session = INJECTED_SESSION,
    ) -> Sequence[RomFile]:
        if not ids:
            return []
        return (
            session.scalars(
                select(RomFile)
                .options(
                    selectinload(RomFile.track_meta),
                    joinedload(RomFile.rom).load_only(*ROM_VISIBILITY_COLUMNS),
                )
                .where(RomFile.id.in_(ids))
            )
            .unique()
            .all()
        )

    @begin_session
    def get_rom_file_by_path(
        self,
        rom_id: int,
        file_path: str,
        file_name: str,
        session: Session = INJECTED_SESSION,
    ) -> RomFile | None:
        return session.scalar(
            select(RomFile)
            .options(selectinload(RomFile.track_meta), selectinload(RomFile.doc_meta))
            .filter_by(rom_id=rom_id, file_path=file_path, file_name=file_name)
            .limit(1)
        )

    @begin_session
    def get_rom_files_by_category(
        self,
        rom_id: int,
        category: RomFileCategory,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[RomFile]:
        """Return the ROM's files for a single category, ordered by file_name."""
        return (
            session.scalars(
                select(RomFile)
                .options(
                    selectinload(RomFile.track_meta), selectinload(RomFile.doc_meta)
                )
                .filter_by(rom_id=rom_id, category=category)
                .order_by(RomFile.file_name.asc())
            )
            .unique()
            .all()
        )

    @begin_session
    def present_rom_file_paths(
        self,
        rom_id: int,
        session: Session = INJECTED_SESSION,
    ) -> list[RomFile]:
        """A ROM's files on disk, loading only their paths and the rom's."""
        return list(
            session.scalars(
                select(RomFile)
                .filter_by(rom_id=rom_id, missing_from_fs=False)
                .options(
                    load_only(RomFile.file_path, RomFile.file_name),
                    joinedload(RomFile.rom).load_only(Rom.fs_path, Rom.fs_name),
                )
            )
            .unique()
            .all()
        )

    @begin_session
    def rom_files_for_rom_id(
        self,
        rom_id: int,
        session: Session = INJECTED_SESSION,
    ) -> list[RomFile]:
        """Fetch a ROM's files on demand, with the `RomFile.rom` backref loaded."""
        # Read in pages by id, because one fetch buffers every raw row beside its
        # ORM object and doubles peak memory for a folder of thousands of files.
        files: list[RomFile] = []
        last_id = 0
        while True:
            page = (
                session.scalars(
                    select(RomFile)
                    .filter(RomFile.rom_id == rom_id, RomFile.id > last_id)
                    .order_by(RomFile.id)
                    .limit(_ROM_FILES_PAGE_SIZE)
                    .options(
                        joinedload(RomFile.rom).load_only(Rom.fs_path, Rom.fs_name),
                        selectinload(RomFile.track_meta),
                    )
                )
                .unique()
                .all()
            )
            files.extend(page)
            if len(page) < _ROM_FILES_PAGE_SIZE:
                return files
            last_id = page[-1].id

    @begin_session
    def update_rom_file(
        self,
        id: int,
        data: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> RomFile | None:
        rom_ids: set[int] = set()
        if data.keys() & {"file_size_bytes", "rom_id"}:
            new_owner = [data["rom_id"]] if "rom_id" in data else []
            rom_ids = self._lock_rom_file_and_roms(id, new_owner, session) or set()

        session.execute(
            update(RomFile)
            .where(RomFile.id == id)
            .values(**data)
            .execution_options(synchronize_session="evaluate")
        )

        for rom_id in sorted(rom_ids):
            self._recompute_fs_size_bytes(rom_id, session)
        return session.scalars(select(RomFile).filter_by(id=id)).one_or_none()

    @begin_session
    def upsert_track_meta(
        self,
        rom_file_id: int,
        rom_id: int,
        values: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> TrackMeta:
        existing = session.get(TrackMeta, rom_file_id)
        if existing:
            for key, val in values.items():
                setattr(existing, key, val)
            session.flush()
            return existing

        track = TrackMeta(rom_file_id=rom_file_id, rom_id=rom_id, **values)
        session.add(track)
        session.flush()
        return track

    # ------------------------------------------------------- document metadata

    @begin_session
    def upsert_doc_meta(
        self,
        rom_file_id: int,
        values: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> RomFileDocMeta:
        """Create or update the provenance sidecar for a document file."""
        existing = session.get(RomFileDocMeta, rom_file_id)
        if existing:
            for key, val in values.items():
                setattr(existing, key, val)
            session.flush()
            return existing

        doc = RomFileDocMeta(rom_file_id=rom_file_id, **values)
        session.add(doc)
        session.flush()
        return doc

    # ------------------------------------------------ document reading progress

    @begin_session
    def get_rom_file_user(
        self,
        rom_file_id: int,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> RomFileUser | None:
        return session.scalar(
            select(RomFileUser)
            .filter_by(rom_file_id=rom_file_id, user_id=user_id)
            .limit(1)
        )

    @begin_session
    def upsert_rom_file_user(
        self,
        rom_file_id: int,
        user_id: int,
        values: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> RomFileUser:
        """Create or update a user's reading progress for a document file."""
        select_state = (
            select(RomFileUser)
            .filter_by(rom_file_id=rom_file_id, user_id=user_id)
            .limit(1)
        )
        existing = session.scalar(select_state)

        if existing is None:
            try:
                with session.begin_nested():
                    state = RomFileUser(
                        rom_file_id=rom_file_id, user_id=user_id, **values
                    )
                    session.add(state)
                    session.flush()
            except IntegrityError:
                # A concurrent save (e.g. a second tab) won the insert; update it.
                existing = session.scalar(select_state)
                if existing is None:
                    raise
            else:
                return state

        for key, val in values.items():
            setattr(existing, key, val)
        session.flush()
        return existing

    # ----------------------------------------------------------------- music

    def _music_where(
        self,
        *,
        visibility: RomVisibilityFilter,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        game_genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        rom_id: int | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        exclude_field: str | None = None,
    ) -> list[Any]:
        clauses: list[Any] = visibility.clauses()
        if rom_id is not None:
            clauses.append(Rom.id == rom_id)
        if search:
            clauses.append(_track_text_match(search))
        if artist and exclude_field != "artist":
            clauses.append(func.lower(TrackMeta.artist) == artist.lower())
        if album and exclude_field != "album":
            clauses.append(func.lower(TrackMeta.album) == album.lower())
        if genre and exclude_field != "genre":
            clauses.append(func.lower(TrackMeta.genre) == genre.lower())
        if platform_ids:
            clauses.append(Rom.platform_id.in_(platform_ids))
        if game_genre and exclude_field != "game_genre":
            clauses.append(json_array_contains_value(RomMetadata.genres, game_genre))
        if year is not None and exclude_field != "year":
            clauses.append(TrackMeta.year == year)
        if min_year is not None and exclude_field != "year":
            clauses.append(TrackMeta.year >= min_year)
        if max_year is not None and exclude_field != "year":
            clauses.append(TrackMeta.year <= max_year)
        if min_duration is not None:
            clauses.append(TrackMeta.duration_seconds >= min_duration)
        if max_duration is not None:
            clauses.append(TrackMeta.duration_seconds <= max_duration)
        return clauses

    @begin_session
    def get_music_tracks(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        game_genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        rom_id: int | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "title",
        order_dir: str = "asc",
        limit: int = 50,
        offset: int = 0,
        is_favorite_user_id: int | None = None,
        only_favorites: bool = False,
        playlist_id: int | None = None,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        if only_favorites and is_favorite_user_id is None:
            return [], 0
        where = self._music_where(
            visibility=visibility,
            search=search,
            artist=artist,
            album=album,
            genre=genre,
            game_genre=game_genre,
            platform_ids=platform_ids,
            rom_id=rom_id,
            year=year,
            min_year=min_year,
            max_year=max_year,
            min_duration=min_duration,
            max_duration=max_duration,
        )
        is_favorite_col = (
            MusicFavoriteTrack.user_id.is_not(None)
            if is_favorite_user_id is not None
            else false()
        )
        base = (
            select(
                TrackMeta.rom_file_id,
                TrackMeta.rom_id,
                TrackMeta.title,
                TrackMeta.artist,
                TrackMeta.album,
                TrackMeta.genre,
                TrackMeta.year,
                TrackMeta.track,
                TrackMeta.disc,
                TrackMeta.duration_seconds,
                TrackMeta.has_embedded_cover,
                TrackMeta.cover_path,
                RomFile.file_name.label("file_name"),
                is_favorite_col.label("is_favorite"),
                Rom.name.label("game_name"),
                Rom.path_cover_l.label("path_cover_l"),
                RomMetadata.genres.label("game_genres"),
                RomFile.created_at.label("added_at"),
                Platform.id.label("platform_id"),
                Platform.slug.label("platform_slug"),
                Platform.name.label("platform_name"),
            )
            .select_from(TrackMeta)
            .join(RomFile, TrackMeta.rom_file_id == RomFile.id)
            .join(Rom, TrackMeta.rom_id == Rom.id)
            .outerjoin(RomMetadata, RomMetadata.rom_id == Rom.id)
            .join(Platform, Rom.platform_id == Platform.id)
        )
        if is_favorite_user_id is not None:
            favorite_on = and_(
                MusicFavoriteTrack.user_id == is_favorite_user_id,
                MusicFavoriteTrack.rom_file_id == TrackMeta.rom_file_id,
            )
            base = (
                base.join(MusicFavoriteTrack, favorite_on)
                if only_favorites
                else base.outerjoin(MusicFavoriteTrack, favorite_on)
            )
        if playlist_id is not None:
            base = base.join(
                MusicPlaylistTrack,
                and_(
                    MusicPlaylistTrack.playlist_id == playlist_id,
                    MusicPlaylistTrack.rom_file_id == TrackMeta.rom_file_id,
                ),
            )
        base = base.where(*where)
        # Count over a single-column projection: the full select carries a JSON
        # genres blob that would otherwise be materialized just to be counted.
        count_subquery = base.with_only_columns(TrackMeta.rom_file_id).subquery()
        total = session.scalar(select(func.count()).select_from(count_subquery)) or 0
        order_map: dict[str, SQLColumnExpression[Any]] = {
            # Untagged tracks, chiptunes among them, are shown by file name.
            "title": func.coalesce(TrackMeta.title, RomFile.file_name),
            "artist": TrackMeta.artist,
            "album": TrackMeta.album,
            "year": TrackMeta.year,
            "duration": TrackMeta.duration_seconds,
            "platform": Platform.name,
            "added": RomFile.created_at,
        }
        if playlist_id is not None:
            order_map["position"] = MusicPlaylistTrack.position
        col = order_map.get(order_by, order_map["title"])
        rows = session.execute(
            base.order_by(nulls_last(col, order_dir == "desc"), TrackMeta.rom_file_id)
            .limit(limit)
            .offset(offset)
        ).all()
        return rows, total

    @begin_session
    def get_music_facet(
        self,
        *,
        field: str,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "count",
        order_dir: str = "desc",
        limit: int = 50,
        offset: int = 0,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        facet_columns = {
            "artists": (TrackMeta.artist, "artist"),
            "albums": (TrackMeta.album, "album"),
            "genres": (TrackMeta.genre, "genre"),
            "years": (TrackMeta.year, "year"),
        }
        col, own = facet_columns[field]
        where = self._music_where(
            visibility=visibility,
            artist=artist,
            album=album,
            genre=genre,
            platform_ids=platform_ids,
            year=year,
            min_duration=min_duration,
            max_duration=max_duration,
            exclude_field=own,
        )
        where.append(col.is_not(None))
        if field != "years":
            where.append(func.length(func.trim(col)) > 0)
        if search:
            target = cast(col, String) if field == "years" else col
            where.append(target.icontains(search, autoescape=True))
        count_col = func.count().label("count")
        base = (
            select(col.label("value"), count_col)
            .select_from(TrackMeta)
            .join(RomFile, TrackMeta.rom_file_id == RomFile.id)
            .join(Rom, TrackMeta.rom_id == Rom.id)
            .join(Platform, Rom.platform_id == Platform.id)
            .where(*where)
            .group_by(col)
        )
        total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
        primary: UnaryExpression[Any]
        if order_by == "value":
            primary = col.asc() if order_dir != "desc" else col.desc()
        else:
            primary = count_col.asc() if order_dir == "asc" else count_col.desc()
        rows = session.execute(
            base.order_by(primary, col.asc()).limit(limit).offset(offset)
        ).all()
        return rows, total

    def _music_facet_joins[S: Select[*tuple[Any, ...]]](self, statement: S) -> S:
        return (
            statement.select_from(TrackMeta)
            .join(RomFile, TrackMeta.rom_file_id == RomFile.id)
            .join(Rom, TrackMeta.rom_id == Rom.id)
            .outerjoin(RomMetadata, RomMetadata.rom_id == Rom.id)
            .join(Platform, Rom.platform_id == Platform.id)
        )

    @begin_session
    def get_music_stats(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        session: Session = INJECTED_SESSION,
    ) -> tuple[int, float]:
        """Total track count and total duration, for the jukebox home cards.

        A count and a SUM beat shipping the catalog to the client just to
        derive two numbers from it.
        """
        where = self._music_where(
            visibility=visibility,
        )
        row = session.execute(
            self._music_facet_joins(
                select(
                    func.count().label("total"),
                    func.coalesce(func.sum(TrackMeta.duration_seconds), 0.0).label(
                        "duration"
                    ),
                )
            ).where(*where)
        ).one()
        return int(row.total or 0), float(row.duration or 0.0)

    @begin_session
    def get_music_game_genre_facet(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "count",
        order_dir: str = "desc",
        limit: int = 50,
        offset: int = 0,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        """Distinct *game* genres over the tracked roms, with track counts.

        `RomMetadata.genres` is a JSON array, so it can't be grouped in SQL the
        way the scalar tag facets are. Counting per rom first keeps the rows
        proportional to games rather than tracks, then the arrays are folded in
        Python -- the same shape `_collect_filter_values` uses for ROM filters.
        """
        where = self._music_where(
            visibility=visibility,
            artist=artist,
            album=album,
            genre=genre,
            platform_ids=platform_ids,
            year=year,
            min_year=min_year,
            max_year=max_year,
            min_duration=min_duration,
            max_duration=max_duration,
        )
        per_rom = self._music_facet_joins(
            select(Rom.id.label("rom_id"), func.count().label("total"))
        ).where(*where)
        counts_by_rom = {
            row.rom_id: row.total
            for row in session.execute(per_rom.group_by(Rom.id)).all()
        }
        if not counts_by_rom:
            return [], 0

        totals: Counter[str] = Counter()
        genre_rows = session.execute(
            select(RomMetadata.rom_id, RomMetadata.genres).where(
                RomMetadata.rom_id.in_(counts_by_rom.keys())
            )
        ).all()
        needle = search.lower() if search else None
        for rom_id, genres in genre_rows:
            for value in genres or []:
                name = (value or "").strip()
                if not name:
                    continue
                if needle and needle not in name.lower():
                    continue
                totals[name] += counts_by_rom[rom_id]

        items = list(totals.items())
        if order_by == "value":
            items.sort(key=lambda kv: kv[0].lower(), reverse=order_dir == "desc")
        else:
            items.sort(key=lambda kv: (-kv[1], kv[0].lower()))
            if order_dir == "asc":
                items.reverse()
        rows = [
            SimpleNamespace(value=name, count=count)
            for name, count in items[offset : offset + limit]
        ]
        return rows, len(items)

    @begin_session
    def get_music_platform_facet(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        game_genre: str | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "value",
        order_dir: str = "asc",
        limit: int = 50,
        offset: int = 0,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        """Platforms that have soundtrack tracks, with per-platform counts."""
        where = self._music_where(
            visibility=visibility,
            artist=artist,
            album=album,
            genre=genre,
            game_genre=game_genre,
            year=year,
            min_year=min_year,
            max_year=max_year,
            min_duration=min_duration,
            max_duration=max_duration,
        )
        if search:
            where.append(Platform.name.icontains(search, autoescape=True))
        count_col = func.count().label("count")
        base = self._music_facet_joins(
            select(
                Platform.id.label("id"),
                Platform.slug.label("slug"),
                Platform.name.label("name"),
                count_col,
            )
        ).where(*where)
        base = base.group_by(Platform.id, Platform.slug, Platform.name)
        total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
        primary: UnaryExpression[Any]
        if order_by == "count":
            primary = count_col.asc() if order_dir == "asc" else count_col.desc()
        else:
            primary = (
                Platform.name.desc() if order_dir == "desc" else Platform.name.asc()
            )
        rows = session.execute(
            base.order_by(primary, Platform.name.asc()).limit(limit).offset(offset)
        ).all()
        return rows, total

    @begin_session
    def get_music_game_facet(
        self,
        *,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        search: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        game_genre: str | None = None,
        platform_ids: Sequence[int] | None = None,
        year: int | None = None,
        min_year: int | None = None,
        max_year: int | None = None,
        min_duration: float | None = None,
        max_duration: float | None = None,
        order_by: str = "value",
        order_dir: str = "asc",
        limit: int = 50,
        offset: int = 0,
        session: Session = INJECTED_SESSION,
    ) -> tuple[Sequence[Any], int]:
        """Games that have soundtrack tracks -- the jukebox's album list."""
        where = self._music_where(
            visibility=visibility,
            artist=artist,
            album=album,
            genre=genre,
            game_genre=game_genre,
            platform_ids=platform_ids,
            year=year,
            min_year=min_year,
            max_year=max_year,
            min_duration=min_duration,
            max_duration=max_duration,
        )
        if search:
            where.append(
                or_(
                    Rom.name.icontains(search, autoescape=True),
                    _track_text_match(search),
                )
            )
        count_col = func.count().label("count")
        base = self._music_facet_joins(
            select(
                Rom.id.label("rom_id"),
                Rom.name.label("name"),
                Rom.path_cover_l.label("path_cover_l"),
                Platform.id.label("platform_id"),
                Platform.slug.label("platform_slug"),
                Platform.name.label("platform_name"),
                count_col,
            )
        ).where(*where)
        base = base.group_by(
            Rom.id,
            Rom.name,
            Rom.path_cover_l,
            Platform.id,
            Platform.slug,
            Platform.name,
        )
        total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
        primary: UnaryExpression[Any]
        if order_by == "count":
            primary = count_col.asc() if order_dir == "asc" else count_col.desc()
        else:
            primary = Rom.name.desc() if order_dir == "desc" else Rom.name.asc()
        rows = session.execute(
            base.order_by(primary, Rom.name.asc()).limit(limit).offset(offset)
        ).all()
        return rows, total

    @begin_session
    def delete_rom_file(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        rom_ids = self._lock_rom_file_and_roms(id, [], session)
        if rom_ids is None:
            return
        session.execute(
            delete(RomFile)
            .where(RomFile.id == id)
            .execution_options(synchronize_session="evaluate")
        )
        for rom_id in sorted(rom_ids):
            self._recompute_fs_size_bytes(rom_id, session)

    # Note management methods
    def _rom_notes_query(
        self,
        rom_id: int,
        user_id: int,
        *,
        public_only: bool = False,
        search: str | None = "",
        tags: list[str] | None = None,
    ) -> Select[RomNote]:
        query = select(RomNote).filter(RomNote.rom_id == rom_id)

        if public_only:
            query = query.filter(RomNote.is_public)
        else:
            # Include user's own notes (private + public) and public notes from others
            query = query.filter(or_(RomNote.user_id == user_id, RomNote.is_public))

        if search:
            query = query.filter(
                or_(
                    RomNote.title.contains(search, autoescape=True),
                    RomNote.content.contains(search, autoescape=True),
                )
            )

        if tags:
            for tag in tags:
                query = query.filter(json_array_contains_value(RomNote.tags, tag))

        return query.order_by(RomNote.updated_at.desc())

    @begin_session
    def get_rom_notes(
        self,
        rom_id: int,
        user_id: int,
        public_only: bool = False,
        search: str | None = "",
        tags: list[str] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[RomNote]:
        return session.scalars(
            self._rom_notes_query(
                rom_id=rom_id,
                user_id=user_id,
                public_only=public_only,
                search=search,
                tags=tags,
            )
        ).all()

    @begin_session
    def get_rom_note_ids(
        self,
        rom_id: int,
        user_id: int,
        public_only: bool = False,
        search: str | None = "",
        tags: list[str] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> list[int]:
        """Ids only, so no `RomNote` is built and no eager rom or user join fires."""
        query = self._rom_notes_query(
            rom_id=rom_id,
            user_id=user_id,
            public_only=public_only,
            search=search,
            tags=tags,
        )
        return list(session.scalars(query.with_only_columns(RomNote.id)).all())

    @begin_session
    def create_rom_note(
        self,
        rom_id: int,
        user_id: int,
        title: str,
        content: str = "",
        is_public: bool = False,
        tags: list[str] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> dict[str, Any]:
        note = RomNote(
            rom_id=rom_id,
            user_id=user_id,
            title=title,
            content=content,
            is_public=is_public,
            tags=tags or [],
        )
        session.add(note)
        session.flush()  # To get the ID

        # Return dict to avoid detached instance issues
        return {
            "id": note.id,
            "title": note.title,
            "content": note.content,
            "is_public": note.is_public,
            "tags": note.tags,
            "created_at": note.created_at,
            "updated_at": note.updated_at,
            "rom_id": note.rom_id,
            "user_id": note.user_id,
        }

    @begin_session
    def update_rom_note(
        self,
        note_id: int,
        user_id: int,
        rom_id: int,
        session: Session = INJECTED_SESSION,
        **fields: Any,
    ) -> dict[str, Any] | None:
        note = session.scalar(
            select(RomNote)
            .filter(
                RomNote.id == note_id,
                RomNote.user_id == user_id,
                RomNote.rom_id == rom_id,
            )
            .limit(1)
        )

        if not note:
            return None

        for field, value in fields.items():
            if hasattr(note, field):
                setattr(note, field, value)

        session.flush()  # Ensure changes are committed

        # Return dict to avoid detached instance issues
        return {
            "id": note.id,
            "title": note.title,
            "content": note.content,
            "is_public": note.is_public,
            "tags": note.tags,
            "created_at": note.created_at,
            "updated_at": note.updated_at,
            "rom_id": note.rom_id,
            "user_id": note.user_id,
        }

    @begin_session
    def delete_rom_note(
        self,
        note_id: int,
        user_id: int,
        rom_id: int,
        session: Session = INJECTED_SESSION,
    ) -> bool:
        result = session.execute(
            delete(RomNote).where(
                and_(
                    RomNote.id == note_id,
                    RomNote.user_id == user_id,
                    RomNote.rom_id == rom_id,
                )
            )
        )
        return affected_rows(result) > 0

    @begin_session
    @with_details
    def get_rom_by_metadata_id(
        self,
        igdb_id: int | None = None,
        moby_id: int | None = None,
        ss_id: int | None = None,
        ra_id: int | None = None,
        launchbox_id: int | None = None,
        hasheous_id: int | None = None,
        tgdb_id: int | None = None,
        flashpoint_id: str | None = None,
        hltb_id: int | None = None,
        demozoo_id: int | None = None,
        pouet_id: int | None = None,
        csdb_id: int | None = None,
        steam_id: int | None = None,
        gog_id: int | None = None,
        *,
        visibility: RomVisibilityFilter,
        query: RomSelect = INJECTED_ROM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Rom | None:
        """
        Get a ROM by any metadata ID.

        Returns the first visible ROM that matches any of the provided metadata IDs.
        """
        # Build filters for non-nil IDs
        filters = [
            column == value
            for value, column in [
                (igdb_id, Rom.igdb_id),
                (moby_id, Rom.moby_id),
                (ss_id, Rom.ss_id),
                (ra_id, Rom.ra_id),
                (launchbox_id, Rom.launchbox_id),
                (hasheous_id, Rom.hasheous_id),
                (tgdb_id, Rom.tgdb_id),
                (flashpoint_id, Rom.flashpoint_id),
                (hltb_id, Rom.hltb_id),
                (demozoo_id, Rom.demozoo_id),
                (pouet_id, Rom.pouet_id),
                (csdb_id, Rom.csdb_id),
                (steam_id, Rom.steam_id),
                (gog_id, Rom.gog_id),
            ]
            if value is not None
        ]

        if not filters:
            return None

        # Return the first ROM matching any of the provided metadata IDs
        return session.scalar(
            query.filter(or_(*filters), *visibility.clauses()).limit(1)
        )

    @begin_session
    @with_details
    def get_rom_by_hash(
        self,
        crc_hash: str | None = None,
        md5_hash: str | None = None,
        sha1_hash: str | None = None,
        ra_hash: str | None = None,
        *,
        query: RomSelect = INJECTED_ROM_QUERY,
        session: Session = INJECTED_SESSION,
    ) -> Rom | None:
        """
        Get a ROM by calculated hash value.

        Returns the first ROM that matches any of the provided hash values.
        """
        # Build filters for non-nil IDs
        filters = [
            column == value
            for value, column in [
                (crc_hash, Rom.crc_hash),
                (md5_hash, Rom.md5_hash),
                (sha1_hash, Rom.sha1_hash),
                (ra_hash, Rom.ra_hash),
                (crc_hash, RomFile.crc_hash),
                (md5_hash, RomFile.md5_hash),
                (sha1_hash, RomFile.sha1_hash),
                (ra_hash, RomFile.ra_hash),
            ]
            if value is not None
        ]

        if not filters:
            return None

        # Return the first ROM matching any of the provided hash values
        return session.scalar(query.outerjoin(Rom.files).filter(or_(*filters)).limit(1))

    @begin_session
    def get_matching_missing_rom(
        self,
        platform_id: int,
        crc_hash: str | None = None,
        md5_hash: str | None = None,
        sha1_hash: str | None = None,
        title_id: str | None = None,
        fs_name: str | None = None,
        session: Session = INJECTED_SESSION,
    ) -> Rom | None:
        """Find the missing ROM on a platform that a scanned file matches by all
        three hashes, then title id, then exact filename.

        Returns:
            The single matching ROM, or None when there is no unambiguous one.
        """
        has_hashes = bool(crc_hash and md5_hash and sha1_hash)
        identities: list[tuple[ColumnElement[bool], ...]] = []
        if has_hashes:
            identities.append(
                (
                    Rom.crc_hash == crc_hash,
                    Rom.md5_hash == md5_hash,
                    Rom.sha1_hash == sha1_hash,
                )
            )
        if title_id:
            # Moving a file into a folder with extra files changes its hashes,
            # but not its title id.
            identities.append((Rom.title_id == title_id,))
        if fs_name:
            # The plain comparison can use the (platform_id, fs_name) index.
            by_name: list[ColumnElement[bool]] = [
                Rom.fs_name == fs_name,
                exact_equals(Rom.fs_name, fs_name),
            ]
            # The checks above found no entry with these values, so an entry that
            # stores any of them holds a different file.
            if has_hashes:
                by_name.append(
                    or_(
                        *(
                            func.coalesce(column, "") == ""
                            for column in (Rom.crc_hash, Rom.md5_hash, Rom.sha1_hash)
                        )
                    )
                )
            if title_id:
                by_name.append(func.coalesce(Rom.title_id, "") == "")
            identities.append(tuple(by_name))

        for identity in identities:
            matches = session.scalars(
                select(Rom)
                .where(
                    and_(
                        Rom.platform_id == platform_id,
                        Rom.missing_from_fs.is_(True),
                        # A physical or metadata-only game has no file to reassociate.
                        not_(rom_without_file()),
                        *identity,
                    )
                )
                .limit(2)
            ).all()
            if matches:
                # More than one match is ambiguous, and a weaker identity must
                # not break the tie.
                return matches[0] if len(matches) == 1 else None

        return None

    @begin_session
    def claim_missing_rom(
        self,
        rom_id: int,
        session: Session = INJECTED_SESSION,
    ) -> bool:
        """Clear a ROM's missing flag, unless another scan already cleared it.

        Returns:
            Whether this call cleared it, which makes the caller its only claimant.
        """
        return (
            affected_rows(
                session.execute(
                    update(Rom)
                    .where(Rom.id == rom_id, Rom.missing_from_fs.is_(True))
                    .values(missing_from_fs=False)
                    .execution_options(synchronize_session=False)
                )
            )
            == 1
        )

    def _collect_filter_values(
        self,
        session: Session,
        statement: Select[*tuple[Any, ...]],
    ) -> RomFiltersDict:
        # Each distinct JSON text is parsed once, however many ROMs share it.
        texts: list[set[str | None]] = [set() for _ in _FILTER_JSON_COLUMNS]
        player_counts: set[str] = set()
        platforms: set[int] = set()
        result = session.execute(
            statement, execution_options={"yield_per": _FILTER_VALUES_BATCH_SIZE}
        )
        for batch in result.partitions():
            *json_columns, player_count_column, platform_column = zip(
                *batch, strict=True
            )
            for column, column_texts in zip(json_columns, texts, strict=True):
                column_texts.update(column)
            player_counts.update(pc for pc in player_count_column if pc)
            platforms.update(platform_column)

        filters: dict[str, list[Any]] = {
            "player_counts": sorted(player_counts),
            "platforms": sorted(platforms),
        }
        for name, column_texts in zip(_FILTER_JSON_COLUMNS, texts, strict=True):
            items: set[str] = set()
            for text in column_texts:
                if text:
                    items.update(facet_names(json.loads(text)))
            filters[name] = sorted(items)
        return typing_cast(RomFiltersDict, filters)

    @begin_session
    def refresh_identity_key_statistics(
        self,
        *,
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Resample `rom_identity_keys` so the sibling join keeps its indexed plan.

        Migration 0127's sample lands on an empty table on a fresh install, and
        InnoDB's auto-recalc refreshes the stored row count without replanning.
        """
        session.execute(Analyze(RomIdentityKey.__tablename__))

    @begin_session
    def rebuild_sibling_groups(
        self,
        platform_ids: Iterable[int] | None = None,
        *,
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Recompute the sibling groups on `platform_ids`, or on every platform when None."""
        sibling_groups.rebuild(
            session, None if platform_ids is None else set(platform_ids)
        )

    @begin_session
    def regroup_siblings(
        self,
        rom_ids: Iterable[int],
        *,
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Recompute the sibling groups `rom_ids` belong to."""
        sibling_groups.regroup(session, set(rom_ids))

    @staticmethod
    def invalidate_filter_values_cache() -> None:
        old_version = str(int(sync_cache.incr(ROM_FILTERS_CACHE_VERSION_KEY)) - 1)
        old_keys_set = _filter_values_cache_keys_key(old_version)
        old_cache_keys = [
            key
            for raw_key in sync_cache.smembers(old_keys_set)
            if (key := _cache_value_to_str(raw_key)) is not None
        ]
        sync_cache.delete(*old_cache_keys, old_keys_set)

    @begin_session
    def with_filter_values(
        self,
        query: RomSelect,
        *,
        cache_key: str | None = None,
        session: Session = INJECTED_SESSION,
    ) -> RomFiltersDict:
        """
        Returns the list of filters given the current subset of ROMs in the query
        """
        redis_key: str | None = None
        version: str | None = None
        if cache_key:
            version = _filter_values_cache_version()
            redis_key = _filter_values_redis_key(cache_key, version)
            cached = sync_cache.get(redis_key)
            if cached is not None:
                filters: RomFiltersDict = json.loads(cached)
                return filters

        ids_subq = query.order_by(None).with_only_columns(Rom.id).scalar_subquery()

        statement = _FILTER_VALUES_SELECT.where(RomFacets.rom_id.in_(ids_subq))

        result = self._collect_filter_values(session, statement)
        if redis_key is not None and version is not None:
            _store_versioned_cache(redis_key, version, result)
        return result

    @begin_session
    def get_rom_filters(
        self,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> RomFiltersDict:
        """Every filter value across the ROMs `visibility` lets the caller see."""
        return self._collect_filter_values(
            session, _FILTER_VALUES_SELECT.where(*visibility.facets_clauses())
        )
