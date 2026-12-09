import pytest

from utils.facets import facet_names


@pytest.mark.parametrize(
    ("column", "names"),
    [
        (["RPG", " Action "], ["RPG", "Action"]),
        ([{"id": 1, "name": "RPG"}, {"name": " Action "}], ["RPG", "Action"]),
        (["RPG", None, 42, {"id": 1}, {"name": None}, {"name": "  "}], ["RPG"]),
        ("RPG", ["RPG"]),
        ("  ", []),
        (None, []),
        (42, []),
        ({"id": 1, "name": "RPG"}, []),
    ],
)
def test_facet_names(
    column: (
        dict[str, int | str]
        | int
        | list[dict[str, None] | dict[str, int] | dict[str, str] | int | str | None]
        | list[dict[str, int | str] | dict[str, str]]
        | list[str]
        | str
        | None
    ),
    names: list[str],
) -> None:
    assert facet_names(column) == names
