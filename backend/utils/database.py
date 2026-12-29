import json
import math
import sys
from datetime import date
from decimal import Decimal
from typing import Any, Final, Sequence
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as sa_pg
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql import ColumnElement

from config import (
    DB_HOST,
    DB_NAME,
    DB_PASSWD,
    DB_PORT,
    DB_QUERY_JSON,
    DB_USER,
    ROMM_DB_DRIVER,
)
from logger.formatter import highlight as hl
from logger.logger import log

# These helpers only read `.engine`, which an Engine answers with itself.
type DatabaseBind = sa.Engine | sa.Connection


def get_db_url() -> sa.URL:
    """The database connection URL built from the environment, exiting when it is incomplete."""
    if ROMM_DB_DRIVER == "mariadb":
        driver = "mariadb+mariadbconnector"
    elif ROMM_DB_DRIVER == "mysql":
        driver = "mysql+pymysql"
    elif ROMM_DB_DRIVER == "postgresql":
        driver = "postgresql+psycopg"
    else:
        log.critical(f"{hl(ROMM_DB_DRIVER)} database not supported")
        sys.exit(3)

    if not DB_USER or not DB_PASSWD:
        log.critical("Missing database credentials, check your environment variables!")
        sys.exit(3)

    query: dict[str, str] = {}
    if DB_QUERY_JSON:
        try:
            query = json.loads(DB_QUERY_JSON)
        except ValueError as exc:
            log.critical(f"Invalid JSON in DB_QUERY_JSON: {exc}")
            sys.exit(3)

    return sa.URL.create(
        drivername=driver,
        username=DB_USER,
        password=DB_PASSWD,
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        query=query,
    )


# Single-column foreign keys that MariaDB/MySQL index implicitly but PostgreSQL
# does not, so 0124 creates them there only and no model declares them.
POSTGRESQL_FK_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("collections", "ix_collections_user_id", "user_id"),
    ("smart_collections", "ix_smart_collections_user_id", "user_id"),
    ("rom_notes", "ix_rom_notes_user_id", "user_id"),
    ("firmware", "ix_firmware_platform_id", "platform_id"),
    ("collections_roms", "ix_collections_roms_rom_id", "rom_id"),
    ("music_playlist_tracks", "ix_music_playlist_tracks_rom_file_id", "rom_file_id"),
    ("music_favorite_tracks", "ix_music_favorite_tracks_rom_file_id", "rom_file_id"),
    ("play_sessions", "ix_play_sessions_rom_id", "rom_id"),
    ("play_sessions", "ix_play_sessions_device_id", "device_id"),
    ("saves", "ix_saves_user_id", "user_id"),
    ("states", "ix_states_user_id", "user_id"),
    ("screenshots", "ix_screenshots_user_id", "user_id"),
    ("rom_file_user", "ix_rom_file_user_user_id", "user_id"),
    ("memory_cards", "ix_memory_cards_platform_id", "platform_id"),
    (
        "streaming_container_adoptions",
        "ix_streaming_container_adoptions_decided_by_user_id",
        "decided_by_user_id",
    ),
)

HLTB_MAIN_STORY_COLUMN = "generated_hltb_main_story"
SEARCH_TITLES_COLUMN = "search_titles"
MIN_AGE_COLUMN = "min_age"

# The nullable `roms` columns the gallery sorts on. MariaDB and MySQL have no
# NULLS LAST and cannot index the `IS NULL` term emulating it, so each column
# gets a materialized `_unset` flag the ascending sort leads with instead.
# Named here rather than in `utils.roms_columns`, which imports this module.
SORTABLE_NULLABLE_ROM_COLUMNS = (
    "generated_first_release_date",
    "generated_average_rating",
    HLTB_MAIN_STORY_COLUMN,
)


def rom_unset_flag_column(column: str) -> str:
    """The generated flag column recording whether `column` is unset."""
    return f"{column}_unset"


def rom_sort_index_name(column: str) -> str:
    """The composite index the ascending gallery sort on `column` walks."""
    return f"idx_roms_{column}_sort"


def rom_desc_index_name(column: str) -> str:
    """The PostgreSQL-only index the descending gallery sort on `column` walks."""
    return f"idx_roms_{column}_desc"


# The gallery search's indexes on `roms_search.titles`: FULLTEXT on MySQL and
# MariaDB, where a MATCH must list the index's columns exactly, and pg_trgm GIN
# on PostgreSQL.
ROMS_SEARCH_TITLES_FULLTEXT_INDEX = "idx_roms_search_titles_fulltext"
ROMS_SEARCH_TRGM_INDEX = "idx_roms_search_trgm"

# A narrow copy of what a searched gallery reads off each matched `roms` row,
# keyed by id, so the join from `roms_search` doesn't read the wide row.
ROMS_SEARCH_COVER_INDEX = "idx_roms_search_cover"
ROMS_SEARCH_COVER_COLUMNS = ("id", "name_sort_key", "platform_id", MIN_AGE_COLUMN)

# The search indexes on `roms` itself that 0146 built and 0169 moved to `roms_search`.
ROMS_SEARCH_FULLTEXT_INDEX = "idx_roms_search_fulltext"
ROMS_SEARCH_FULLTEXT_COLUMNS = ("name", "fs_name", SEARCH_TITLES_COLUMN)
ROMS_SEARCH_TITLES_TRGM_INDEX = "idx_roms_search_titles_trgm"

# PostgreSQL-only, for RetroArch Cloud Sync's case-insensitive ROM lookup.
ROMS_FS_NAME_NO_EXT_LOWER_INDEX = "idx_roms_fs_name_no_ext_lower"

# Indexes that exist in some databases but cannot be declared on a model.
AUTOGENERATE_EXEMPT_INDEX_NAMES = (
    frozenset(
        # Search indexes built per dialect: FULLTEXT and the join cover on
        # MySQL/MariaDB, pg_trgm GIN on PostgreSQL. No portable declaration exists.
        {
            ROMS_SEARCH_TITLES_FULLTEXT_INDEX,
            ROMS_SEARCH_TRGM_INDEX,
            ROMS_SEARCH_COVER_INDEX,
            "idx_roms_name_trgm",
            "idx_roms_fs_name_trgm",
        }
    )
    | frozenset(name for _, name, _ in POSTGRESQL_FK_INDEXES)
    # `DESC NULLS LAST` is the only spelling that matches what the descending
    # gallery sort asks for, and no other engine parses it.
    | frozenset(rom_desc_index_name(c) for c in SORTABLE_NULLABLE_ROM_COLUMNS)
    # An expression index, which MariaDB has no use for: its collation ignores case.
    | {ROMS_FS_NAME_NO_EXT_LOWER_INDEX}
)


def CustomJSON(**kwargs: Any) -> sa.JSON:
    """Custom SQLAlchemy JSON type that uses JSONB on PostgreSQL."""
    return sa.JSON(**kwargs).with_variant(sa_pg.JSONB(**kwargs), "postgresql")


# Byte for byte and NO PAD, so case, accents and trailing spaces all count.
MARIADB_EXACT_COLLATION = "utf8mb4_nopad_bin"
MYSQL_EXACT_COLLATION = "utf8mb4_0900_bin"


class ExactString(sa.types.TypeDecorator[str]):
    """A VARCHAR that MariaDB and MySQL compare exactly, as PostgreSQL and Python do."""

    impl = sa.String
    cache_ok = True

    def load_dialect_impl(self, dialect: sa.Dialect) -> sa.types.TypeEngine[Any]:
        return dialect.type_descriptor(
            sa.String(self.length, collation=_exact_collation(dialect))
        )


class ExactText(sa.types.TypeDecorator[str]):
    """A TEXT that MariaDB and MySQL compare byte for byte, for values folded already."""

    impl = sa.Text
    cache_ok = True

    def load_dialect_impl(self, dialect: sa.Dialect) -> sa.types.TypeEngine[Any]:
        return dialect.type_descriptor(sa.Text(collation=_exact_collation(dialect)))


def exact_collation(conn: DatabaseBind) -> str | None:
    """The collation `ExactString` needs on this server, None on PostgreSQL."""
    return _exact_collation(conn.engine.dialect)


def _exact_collation(dialect: sa.Dialect) -> str | None:
    if dialect.name == "postgresql":
        return None
    # The dialect is named `mysql` when the MySQL driver reaches a MariaDB server.
    if getattr(dialect, "is_mariadb", False):
        return MARIADB_EXACT_COLLATION
    return MYSQL_EXACT_COLLATION


def is_postgresql(conn: DatabaseBind) -> bool:
    return conn.engine.name == "postgresql"


def is_mysql(conn: DatabaseBind) -> bool:
    return conn.engine.name == "mysql"


def is_mariadb(conn: DatabaseBind) -> bool:
    return conn.engine.name == "mariadb"


def is_mysql_server(dialect: sa.Dialect) -> bool:
    """Whether the server is MySQL itself, not MariaDB reached through the mysql driver."""
    return dialect.name == "mysql" and not getattr(dialect, "is_mariadb", False)


# Queries use JSON_OVERLAPS (MariaDB 10.9, MySQL 8.0.17); 10.11 is the oldest
# MariaDB LTS still receiving fixes.
MIN_MARIADB_VERSION = (10, 11)
MIN_MYSQL_VERSION = (8, 0, 17)

# These are integers because the tuple (19, 1) would count as newer than (19,).
MIN_POSTGRESQL_MAJOR = 16
NEWEST_TESTED_POSTGRESQL_MAJOR = 19
# The version the example compose file uses for new installs.
DEFAULT_POSTGRESQL_MAJOR = 19


def _server_engine_name(dialect: sa.Dialect) -> str:
    """The display name of the connected server's engine."""
    if dialect.name == "postgresql":
        return "PostgreSQL"
    return "MySQL" if is_mysql_server(dialect) else "MariaDB"


def _server_version(dialect: sa.Dialect) -> tuple[int, ...]:
    """The server's version, or an empty tuple when it is unknown."""
    # SQLAlchemy reads the suffix in `8.0.45-0ubuntu0.24.04.1` as extra parts.
    return tuple(p for p in dialect.server_version_info or () if isinstance(p, int))[:3]


def describe_server(dialect: sa.Dialect) -> str:
    """The connected server's engine and version, such as `PostgreSQL 19.1`."""
    version = ".".join(map(str, _server_version(dialect))) or "(unknown version)"
    return f"{_server_engine_name(dialect)} {version}"


def unsupported_server_version(dialect: sa.Dialect) -> str | None:
    """Why the connected server is too old for RomM, or None when it is supported."""
    version = _server_version(dialect)
    if dialect.name not in ("mysql", "mariadb") or not version:
        return None

    minimum = MIN_MYSQL_VERSION if is_mysql_server(dialect) else MIN_MARIADB_VERSION
    if version >= minimum:
        return None

    engine = _server_engine_name(dialect)
    return (
        f"RomM needs {engine} {'.'.join(map(str, minimum))} or newer, but the "
        f"database server runs {'.'.join(map(str, version))}. Upgrade the server, "
        "then start RomM again. See https://docs.romm.app/latest/install/databases/"
    )


# Error 1419, which MariaDB and MySQL raise for every trigger statement while
# binary logging is on and the user lacks SUPER (issue #3932).
BINLOG_TRIGGER_DDL_ERRNO = 1419


def alembic_command_runs_revisions(command: str, *, pending: bool) -> bool:
    """Whether this alembic command reaches revision code, trigger DDL included.

    `command` is the `fn` name alembic hands its environment, not the CLI word.
    """
    return command == "downgrade" or (command == "upgrade" and pending)


def _driver_errno(exc: BaseException) -> object:
    """The MariaDB/MySQL error number behind `exc`, if it carries one."""
    orig = getattr(exc, "orig", exc)
    errno = getattr(orig, "errno", None)
    if errno is None:
        args = getattr(orig, "args", ())
        errno = args[0] if args else None
    return errno


def is_binlog_trigger_privilege_error(exc: BaseException) -> bool:
    """Whether `exc` is the server refusing trigger DDL under binary logging."""
    return _driver_errno(exc) == BINLOG_TRIGGER_DDL_ERRNO


# MariaDB's max_statement_time and MySQL's MAX_EXECUTION_TIME interruptions.
STATEMENT_TIMEOUT_ERRNOS = frozenset({1969, 3024})
# PostgreSQL's query_canceled, which statement_timeout raises.
STATEMENT_TIMEOUT_SQLSTATE = "57014"


# Inserting a wider number crashes the MariaDB driver.
_INT_MIN: Final = -(2**63)
_INT_MAX: Final = 2**64 - 1


def is_storable(value: Any) -> bool:
    """Whether a driver can send a bound value, whatever JSON or list nests inside it."""
    if isinstance(value, int):
        return _INT_MIN <= value <= _INT_MAX

    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if not item.isascii():
                try:
                    item.encode()
                except UnicodeEncodeError:
                    return False
        elif isinstance(item, (float, Decimal)):
            if not math.isfinite(item):
                return False
        elif isinstance(item, dict):
            pending.extend(item)
            pending.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            pending.extend(item)
    return True


def is_statement_timeout(exc: BaseException) -> bool:
    """Whether `exc` is the server stopping a statement that ran past its time limit."""
    orig = getattr(exc, "orig", exc)
    if getattr(orig, "sqlstate", None) == STATEMENT_TIMEOUT_SQLSTATE:
        return True
    return _driver_errno(exc) in STATEMENT_TIMEOUT_ERRNOS


def probe_trigger_name() -> str:
    """A trigger name no schema can already hold, for the privilege probe.

    Trigger names are schema-wide, so a fixed one could name an operator's own
    trigger and the probe would really drop it.
    """
    return f"romm_trigger_ddl_probe_{uuid4().hex}"


def trigger_ddl_is_blocked(conn: sa.Connection) -> bool:
    """Whether the server refuses the trigger DDL the migrations need.

    Dropping a trigger that cannot exist is the cheapest statement that still
    goes through the privilege check, and the only error it can raise is the
    refusal itself. Rolls `conn` back on one.
    """
    if not (is_mysql(conn) or is_mariadb(conn)):
        return False

    try:
        conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {probe_trigger_name()}")
    except sa.exc.DBAPIError as exc:
        conn.rollback()
        return is_binlog_trigger_privilege_error(exc)

    return False


def column_names(conn: sa.Connection, table: str) -> set[str]:
    """The columns `table` currently carries, for guards over a set of them.

    One reflection answers the whole set; `has_column` per candidate costs one
    round-trip each.
    """
    return {column["name"] for column in sa.inspect(conn).get_columns(table)}


def has_column(conn: sa.Connection, table: str, column: str) -> bool:
    """Whether `table` already carries `column`, which `Inspector` cannot answer."""
    return column in column_names(conn, table)


def column_collation(conn: sa.Connection, table: str, column: str) -> str | None:
    """Return a column's stored collation, or None on PostgreSQL."""
    if is_postgresql(conn):
        return None
    return conn.execute(
        sa.text(
            "SELECT COLLATION_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table "
            "AND COLUMN_NAME = :column"
        ),
        {"table": table, "column": column},
    ).scalar()


def devices_id_collation(conn: sa.Connection) -> str | None:
    """Return the collation a column referencing `devices.id` must share."""
    # Tables created under different server defaults can carry different collations,
    # since MariaDB 11.6+ defaults utf8mb4 to uca1400.
    return column_collation(conn, "devices", "id")


def full_path_digest_sql(conn: sa.Connection) -> str:
    """`models.rom.compute_full_path_hash` spelled in SQL, for 0126's backfill.

    `test_migrations` pins this to the Python function it mirrors.
    """
    # COALESCE because the Python side reads a NULL as "", while both dialects
    # would fold the whole concatenation to NULL and fail 0126's NOT NULL step.
    if is_postgresql(conn):
        return (
            "encode(sha256(convert_to(COALESCE(fs_path, '') || '/' || "
            "COALESCE(fs_name, ''), 'UTF8')), 'hex')"
        )
    return "SHA2(CONCAT(COALESCE(fs_path, ''), '/', COALESCE(fs_name, '')), 256)"


MS_PER_DAY = 86_400_000

# Tennis for Two (1958) predates the epoch, so the oldest ranges are negative.
EARLIEST_RELEASE_YEAR = 1958

# The range union has to be finite, so "any year" stops here.
LATEST_RELEASE_YEAR = 2100

_EPOCH = date(1970, 1, 1)


def day_of_year_ranges(
    month: int, day: int, *, before_year: int
) -> list[tuple[int, int]]:
    """Half-open epoch-millisecond ranges covering (month, day) in each earlier year.

    Ranges rather than `MONTH()/DAY()` on the value, because they are sargable
    and emit no SQL date function, so every dialect plans them the same way.

    Args:
        month: Calendar month, 1-12.
        day: Day of the month, 1-31.
        before_year: Exclusive upper bound on the years covered.

    Returns:
        Ascending (start, end) pairs, skipping years the date does not exist in,
        so an impossible date yields none at all.
    """
    ranges: list[tuple[int, int]] = []
    for year in range(EARLIEST_RELEASE_YEAR, before_year):
        try:
            start = (date(year, month, day) - _EPOCH).days * MS_PER_DAY
        except ValueError:
            continue
        ranges.append((start, start + MS_PER_DAY))

    return ranges


def year_range_ms(year: int) -> tuple[int, int]:
    """The half-open epoch-millisecond range covering `year` in UTC."""
    start = (date(year, 1, 1) - _EPOCH).days * MS_PER_DAY
    # Counts from Dec 31 plus one day, since `date` cannot hold Jan 1 of year 10000.
    end = ((date(year, 12, 31) - _EPOCH).days + 1) * MS_PER_DAY
    return start, end


def release_day_ranges(
    days: Sequence[tuple[int, int]], *, before_year: int | None = None
) -> list[tuple[int, int]]:
    """Epoch-millisecond ranges covering every day in `days`, in every year.

    Args:
        days: (month, day) pairs to match.
        before_year: Exclusive upper bound on the years covered, defaulting to
            `LATEST_RELEASE_YEAR`.

    Returns:
        (start, end) pairs, skipping years a date does not exist in.
    """
    bound = LATEST_RELEASE_YEAR if before_year is None else before_year

    return [
        day_range
        for month, day in days
        for day_range in day_of_year_ranges(month, day, before_year=bound)
    ]


def epoch_ms_in_ranges(
    column: sa.Column[Any] | Any, ranges: Sequence[tuple[int, int]]
) -> ColumnElement[Any]:
    """Match an epoch-millisecond column against any of the given half-open ranges."""
    if not ranges:
        return sa.false()

    return sa.or_(
        *[sa.and_(column >= start, column < end) for start, end in sorted(ranges)]
    )


def is_non_blank(column: InstrumentedAttribute[Any]) -> ColumnElement[bool]:
    """Whether `column` holds a value other than NULL or its type's blank (0 or "")."""
    blank: int | str = "" if isinstance(column.type, sa.String) else 0
    return sa.and_(column.isnot(None), column != blank)
