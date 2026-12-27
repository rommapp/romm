"""The groups a gallery sort splits into, such as years for a date sort."""

from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from sqlalchemy import (
    BigInteger,
    Integer,
    String,
    case,
    cast,
    func,
    literal,
    literal_column,
    null,
)
from sqlalchemy.sql.elements import ColumnElement

from utils.database import MS_PER_DAY
from utils.sql_dialect import DialectCase

UNKNOWN_BUCKET = "Unknown"

_MB = 1024 * 1024
_GB = 1024 * _MB
_HOUR = 3600
# MariaDB's day number for 1970-01-01.
_EPOCH_DAY_NUMBER = 719_528


class _Bands(NamedTuple):
    # Edges are ascending exclusive upper bounds, and labels have one more entry.
    edges: tuple[int, ...]
    labels: tuple[str, ...]


_BANDS: dict[str, _Bands] = {
    "fs_size_bytes": _Bands(
        (10 * _MB, 100 * _MB, _GB, 4 * _GB),
        ("<10 MB", "10–100 MB", "100 MB–1 GB", "1–4 GB", "4 GB+"),
    ),
    # Ratings run to 100, so tens keep the jump bar short.
    "generated_average_rating": _Bands(
        tuple(range(10, 100, 10)),
        ("<10", *(f"{low}–{low + 10}" for low in range(10, 90, 10)), "90+"),
    ),
    "generated_hltb_main_story": _Bands(
        (5 * _HOUR, 10 * _HOUR, 20 * _HOUR, 40 * _HOUR),
        ("<5 h", "5–10 h", "10–20 h", "20–40 h", "40 h+"),
    ),
}
_TIMESTAMP_KEYS = frozenset({"created_at", "updated_at", "last_played"})
_EPOCH_MS_KEYS = frozenset({"generated_first_release_date"})
_VALUE_KEYS = frozenset({"rating", "difficulty"})
PLATFORM_KEY = "platform_id"

BUCKETED_SORT_KEYS: frozenset[str] = frozenset(
    {*_BANDS, *_TIMESTAMP_KEYS, *_EPOCH_MS_KEYS, *_VALUE_KEYS, PLATFORM_KEY}
)


class SortBucket(NamedTuple):
    # The expression never decreases along the sort, so each bucket is one run.
    expression: ColumnElement[Any]
    label: Callable[[Any], str]


def _pg_year(moment: ColumnElement[Any]) -> ColumnElement[int]:
    # `date_part` returns a float.
    return cast(func.date_part("year", moment), Integer)


def _sqlite_year(moment: ColumnElement[Any]) -> ColumnElement[int]:
    return cast(func.strftime("%Y", moment), Integer)


def splits_by_local_year(key: str) -> bool:
    """Whether a sort's groups depend on the caller's UTC offset."""
    return key in _TIMESTAMP_KEYS


def _local_year(timestamp: Any, utc_offset_minutes: int) -> ColumnElement[int]:
    # MariaDB returns the UTC time RomM wrote, while PostgreSQL uses the session
    # zone. A fixed shift keeps the years in sort order.
    offset = literal(utc_offset_minutes, Integer)
    return DialectCase(
        postgresql=_pg_year(
            func.timezone("UTC", timestamp)
            + literal_column("INTERVAL '1 minute'") * offset
        ),
        mysql=func.year(func.timestampadd(literal_column("MINUTE"), offset, timestamp)),
        sqlite=_sqlite_year(
            func.datetime(timestamp, literal(f"{utc_offset_minutes} minutes", String))
        ),
    )


def _epoch_ms_year(milliseconds: Any) -> ColumnElement[int]:
    # Counting days from year 0 keeps the dividend positive, so integer division
    # rounds a time before 1970 down to its own day.
    since_year_zero = milliseconds + literal_column(
        str(_EPOCH_DAY_NUMBER * MS_PER_DAY), BigInteger
    )
    per_day = literal_column(str(MS_PER_DAY), Integer)
    # Division binds tighter than `+`, so the sum is parenthesised.
    pg_days = since_year_zero.op("/", precedence=8)(per_day)
    maria_days = since_year_zero.op("DIV", precedence=8)(per_day)
    return DialectCase(
        postgresql=_pg_year(
            literal_column("DATE '1970-01-01'")
            + (cast(pg_days, Integer) - literal_column(str(_EPOCH_DAY_NUMBER)))
        ),
        mysql=func.year(func.from_days(maria_days)),
        sqlite=_sqlite_year(
            func.date(
                (pg_days - literal_column(str(_EPOCH_DAY_NUMBER)))
                * literal_column(str(MS_PER_DAY // 1000)),
                literal_column("'unixepoch'"),
            )
        ),
    )


def sort_bucket(
    key: str,
    column: Any,
    platform_names: Mapping[int, str],
    utc_offset_minutes: int = 0,
) -> SortBucket | None:
    """Return how to group a sort, or None when its values have no groups.

    Args:
        key: the sort column's attribute name.
        column: the expression the query orders by, with unset values as NULL.
        platform_names: display names by ID, read only for a platform sort.
        utc_offset_minutes: the caller's offset, which sets where a timestamp's
            year ends. Release dates stay in UTC.
    """

    def labelled(
        expression: ColumnElement[Any], label: Callable[[Any], str] = str
    ) -> SortBucket:
        return SortBucket(
            expression,
            lambda value: UNKNOWN_BUCKET if value is None else label(value),
        )

    if key == PLATFORM_KEY:
        return labelled(column, lambda value: platform_names.get(value, UNKNOWN_BUCKET))
    if bands := _BANDS.get(key):
        index = case(
            (column.is_(None), null()),
            *((column < edge, position) for position, edge in enumerate(bands.edges)),
            else_=len(bands.edges),
        )
        return labelled(index, lambda value: bands.labels[int(value)])
    if key in _TIMESTAMP_KEYS:
        return labelled(_local_year(column, utc_offset_minutes))
    if key in _EPOCH_MS_KEYS:
        return labelled(_epoch_ms_year(column))
    if key in _VALUE_KEYS:
        return labelled(column)
    return None
