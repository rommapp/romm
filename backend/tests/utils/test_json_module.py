import pytest

from utils.json_module import loads_strict


def test_reads_plain_json():
    assert loads_strict('{"a": [1, 2.5, null, true, "NaN"]}') == {
        "a": [1, 2.5, None, True, "NaN"]
    }


def test_reads_nesting_a_json_column_can_hold():
    raw = "[" * 29 + "[1]" + "]" * 29
    assert loads_strict(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        "NaN",
        '{"a": -Infinity}',
        '{"a": 1e999}',
        "9" * 5000,
        "[" * 200_000,
        "[" * 32 + "1" + "]" * 32,
        b"\xff\xfe\xfd",
    ],
    ids=["cut", "nan", "infinity", "overflow", "digits", "nested", "deep", "not-utf8"],
)
def test_anything_a_json_column_cannot_hold_is_a_value_error(raw: str | bytes):
    with pytest.raises(ValueError):
        loads_strict(raw)
