"""JSON-compatible module with sane defaults.

Inspiration taken from `python-engineio`.
https://github.com/miguelgrinberg/python-engineio/blob/main/src/engineio/json.py
"""

import datetime
import decimal
import json
import math
import uuid
from json import *  # noqa: F401, F403
from json import dumps as __original_dumps
from typing import Any, NoReturn


class DefaultJSONEncoder(json.JSONEncoder):
    """Custom JSON encoder that supports encoding additional types."""

    def default(self, o: Any) -> Any:
        if isinstance(o, (datetime.date, datetime.datetime, datetime.time)):
            return o.isoformat()
        if isinstance(o, (decimal.Decimal, uuid.UUID)):
            return str(o)
        return super().default(o)


def dumps(*args: Any, **kwargs: Any) -> str:  # type: ignore[no-redef]
    kwargs.setdefault("cls", DefaultJSONEncoder)
    return __original_dumps(*args, **kwargs)


def _refuse_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not valid JSON")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is out of range")
    return value


# MariaDB refuses a JSON column value nested 32 levels deep.
_MAX_DEPTH = 30


def _depth_exceeds(value: Any, limit: int) -> bool:
    level = [value]
    for _ in range(limit + 1):
        level = [
            child
            for parent in level
            if isinstance(parent, dict | list)
            for child in (parent.values() if isinstance(parent, dict) else parent)
        ]
        if not level:
            return False
    return True


def loads_strict(raw: str | bytes) -> Any:
    """Parse JSON a client sent, accepting only what a JSON column can store.

    Raises:
        ValueError: the text isn't JSON, nests too deep, or holds NaN, an infinity
            or a number too large to parse.
    """
    try:
        value = json.loads(
            raw, parse_constant=_refuse_constant, parse_float=_finite_float
        )
    except RecursionError as exc:
        raise ValueError("the JSON is nested too deep") from exc
    if _depth_exceeds(value, _MAX_DEPTH):
        raise ValueError("the JSON is nested too deep")
    return value
