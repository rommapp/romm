"""The groups a gallery sort splits into, such as years for a date sort."""

from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from sqlalchemy import BigInteger, Integer, case, cast, func, literal_column, null
from sqlalchemy.sql.elements import ColumnElement

from utils.sql_dialect import DialectCase

UNKNOWN_BUCKET = "Unknown"

_MB = 1024 * 1024
_GB = 1024 * _MB
_HOUR = 3600
_MS_PER_DAY = 86_400_000
# MariaDB's day number for 1970-01-01.
_EPOCH_DAY_NUMBER = 719_528


class _Bands(NamedTuple):
    # Ascending upper bounds, with one more label than edges.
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
        ("<10", *(f"{low}–{low + 9}" for low in range(10, 90, 10)), "90+"),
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
    {*_BANDS, *_TIMESTAMP_KEYS, *_EPOCH_MS_KEYS, *_VALUE_KEYS}
) | {PLATFORM_KEY}


class SortBucket(NamedTuple):
    # Never decreases along the sort, so each bucket is one contiguous run.
    expression: ColumnElement[Any]
    label: Callable[[Any], str]


def _pg_year(moment: ColumnElement[Any]) -> ColumnElement[int]:
    # `date_part` returns a float.
    return cast(func.date_part("year", moment), Integer)


def _utc_year(timestamp: Any) -> ColumnElement[int]:
    # PostgreSQL reads a timestamptz in the session's zone, MariaDB stores UTC.
    return DialectCase(
        postgresql=_pg_year(func.timezone("UTC", timestamp)),
        mysql=func.year(timestamp),
    )


def _epoch_ms_year(milliseconds: Any) -> ColumnElement[int]:
    # Counting days from year 0 keeps the dividend positive, so integer division
    # rounds a time before 1970 down to its own day.
    since_year_zero = milliseconds + literal_column(
        str(_EPOCH_DAY_NUMBER * _MS_PER_DAY), BigInteger
    )
    per_day = literal_column(str(_MS_PER_DAY), Integer)
    # The precedence of division, so the sum is parenthesised.
    pg_days = since_year_zero.op("/", precedence=8)(per_day)
    maria_days = since_year_zero.op("DIV", precedence=8)(per_day)
    return DialectCase(
        postgresql=_pg_year(
            literal_column("DATE '1970-01-01'")
            + (cast(pg_days, Integer) - literal_column(str(_EPOCH_DAY_NUMBER)))
        ),
        mysql=func.year(func.from_days(maria_days)),
    )


def sort_bucket(
    key: str, column: Any, platform_names: Mapping[int, str]
) -> SortBucket | None:
    """Return how to group a sort, or None when its values have no groups.

    Args:
        key: the sort column's attribute name.
        column: the expression the query orders by, with unset values as NULL.
        platform_names: display names by ID, read only for a platform sort.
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
        return labelled(_utc_year(column))
    if key in _EPOCH_MS_KEYS:
        return labelled(_epoch_ms_year(column))
    if key in _VALUE_KEYS:
        return labelled(column)
    return None
