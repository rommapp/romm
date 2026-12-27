from decimal import Decimal
from typing import Any

import pytest
from tests.sql_dialects import MARIADB_DIALECT, POSTGRESQL_DIALECT

from utils.database import is_storable


@pytest.mark.parametrize(
    "value",
    [
        "\ud800",
        float("inf"),
        float("-inf"),
        float("nan"),
        Decimal("NaN"),
        2**64,
        -(2**63) - 1,
        ["ok", "\udfff"],
        {"nested": [{"deep": "\ud800"}]},
        {"\ud800": 1},
        {"nested": (float("nan"),)},
    ],
)
def test_a_value_no_driver_can_send_is_not_storable(value: Any) -> None:
    assert not is_storable(value, MARIADB_DIALECT)
    assert not is_storable(value, POSTGRESQL_DIALECT)


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        "",
        "pok\u00e9mon \U0001f3ae \u30dd\u30b1\u30e2\u30f3",
        b"\x00\xff",
        1.5,
        Decimal("1.5"),
        2**63 - 1,
        -(2**63),
        {"list": [1, 2.5, "x", None], "id": 2**70},
    ],
)
def test_an_ordinary_value_is_storable(value: Any) -> None:
    assert is_storable(value, MARIADB_DIALECT)
    assert is_storable(value, POSTGRESQL_DIALECT)


@pytest.mark.parametrize("value", ["a\0b", {"key": ["\0"]}, 2**63])
def test_postgresql_refuses_what_mariadb_takes(value: Any) -> None:
    assert is_storable(value, MARIADB_DIALECT)
    assert not is_storable(value, POSTGRESQL_DIALECT)


def test_deep_nesting_is_walked() -> None:
    value: list[Any] = ["\ud800"]
    for _ in range(100_000):
        value = [value]

    assert not is_storable(value, MARIADB_DIALECT)
