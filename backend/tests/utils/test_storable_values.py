from decimal import Decimal
from typing import Any

import pytest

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
    assert not is_storable(value)


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        "",
        "a\0b",
        "pok\u00e9mon \U0001f3ae \u30dd\u30b1\u30e2\u30f3",
        b"\x00\xff",
        1.5,
        Decimal("1.5"),
        2**64 - 1,
        -(2**63),
        {"list": [1, 2.5, "x", None], "id": 2**70},
    ],
)
def test_an_ordinary_value_is_storable(value: Any) -> None:
    assert is_storable(value)


def test_deep_nesting_is_walked() -> None:
    value: list[Any] = ["\ud800"]
    for _ in range(100_000):
        value = [value]

    assert not is_storable(value)
