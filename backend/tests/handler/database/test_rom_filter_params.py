"""The filter vocabulary, and the predicate that decides what may be cached.

The gallery's sidecar caches are keyed on user/order/grouping but not on the
filters, so `/api/roms` only reads and writes them for an unnarrowed library.
`has_filters` is what draws that line: a filter it fails to count would let one
user's narrowed gallery be served to everyone under the shared key.
"""

from typing import Any

import pytest

from handler.database.rom_filters import (
    _SCOPE_FIELDS,
    _UNFILTERED_FIELDS,
    ROM_FILTER_SPECS,
    RomFilterParams,
)
from models.rom import RomFacets

# A value that counts as "selected", per field type.
SAMPLE_VALUES: dict[str, Any] = {
    "list[str] | None": ["any-value"],
    "list[int] | None": [1],
    "bool | None": True,
    "bool": True,
    "int | None": 1,
    "float | None": 1.5,
    "str | None": "any-value",
    "str": "all",
}


def _sample_for(annotation: Any) -> Any:
    key = str(annotation).replace("typing.", "").replace("Optional", "")
    for name, value in SAMPLE_VALUES.items():
        if key == name:
            return value
    raise AssertionError(f"no sample value for annotation {annotation!r}")


NARROWING_FIELDS = [
    name
    for name in RomFilterParams.model_fields
    if name not in _SCOPE_FIELDS and name not in _UNFILTERED_FIELDS
]


class TestHasFilters:
    def test_nothing_selected_is_not_filtered(self) -> None:
        assert RomFilterParams().has_filters() is False

    @pytest.mark.parametrize("field", NARROWING_FIELDS)
    def test_every_narrowing_field_is_counted(self, field: str) -> None:
        params = RomFilterParams(
            **{field: _sample_for(RomFilterParams.model_fields[field].annotation)}
        )

        assert params.has_filters() is True

    def test_a_false_flag_is_still_a_filter(self) -> None:
        # `matched=False` selects the unmatched roms; it is not "unset".
        assert RomFilterParams(matched=False).has_filters() is True

    def test_an_empty_list_is_not_a_filter(self) -> None:
        assert RomFilterParams(genres=[]).has_filters() is False

    def test_a_logic_operator_alone_is_not_a_filter(self) -> None:
        assert RomFilterParams(genres_logic="all").has_filters() is False
        assert RomFilterParams(platforms_logic="none").has_filters() is False

    def test_grouping_is_not_a_filter(self) -> None:
        # Grouping collapses matching rows; it does not change which ones match.
        assert RomFilterParams(group_by_meta_id=True).has_filters() is False

    def test_scope_does_not_count_as_a_filter(self) -> None:
        params = RomFilterParams(platform_ids=[1])

        assert params.has_scope() is True
        assert params.has_filters() is False


class TestScopeOnly:
    def test_it_keeps_the_scope_and_drops_the_filters(self) -> None:
        params = RomFilterParams(
            platform_ids=[1],
            search_term="mario",
            genres=["Shooter"],
            matched=True,
        )

        scoped = params.scope_only()

        assert scoped.platform_ids == [1]
        assert scoped.search_term == "mario"
        assert scoped.genres is None
        assert scoped.matched is None

    def test_it_keeps_platform_exclusion(self) -> None:
        params = RomFilterParams(platform_ids=[1], platforms_logic="none")

        assert params.scope_only().platforms_logic == "none"


class TestHasOnlyPlatformScope:
    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            (RomFilterParams(platform_ids=[1, 2]), True),
            (RomFilterParams(platform_ids=[1], genres=["Shooter"]), True),
            (RomFilterParams(), False),
            (RomFilterParams(platform_ids=[]), False),
            (RomFilterParams(platform_ids=[1], search_term="mario"), False),
            (RomFilterParams(platform_ids=[1], collection_id=3), False),
            (RomFilterParams(collection_id=3), False),
            (RomFilterParams(platform_ids=[1], platforms_logic="none"), False),
        ],
    )
    def test_only_platforms_count(
        self, params: RomFilterParams, expected: bool
    ) -> None:
        assert params.has_only_platform_scope() is expected


def _criteria(stored: dict[str, Any]) -> RomFilterParams:
    """The stored criteria, narrowed: these rows are all well-formed."""
    criteria = RomFilterParams.from_stored_criteria(stored)
    assert criteria is not None
    return criteria


class TestFromStoredCriteria:
    def test_it_reads_the_legacy_single_value_keys(self) -> None:
        criteria = _criteria({"selected_genre": "Shooter", "platform_id": 7})

        assert criteria.genres == ["Shooter"]
        assert criteria.platform_ids == [7]

    def test_current_keys_win_over_the_legacy_ones(self) -> None:
        criteria = _criteria({"genres": ["RPG"], "selected_genre": "Shooter"})

        assert criteria.genres == ["RPG"]

    def test_it_ignores_keys_that_are_not_filters(self) -> None:
        criteria = _criteria({"order_by": "name", "matched": True})

        assert criteria.matched is True

    def test_it_drops_a_nested_smart_collection(self) -> None:
        criteria = _criteria({"smart_collection_id": 42, "matched": True})

        assert criteria.smart_collection_id is None
        assert criteria.matched is True

    # `filter_criteria` is free-form JSON, so any of these can sit in a real
    # row. Raising would stop every later collection from refreshing, and
    # dropping the entry would drop the constraint with it.
    @pytest.mark.parametrize(
        "unusable",
        [
            {"collection_id": 0},
            {"hltb_main_story_min": -1},
            {"group_by_meta_id": None},
            {"platform_ids": ["not-an-id"]},
            # Partly usable: dropping it would turn "platform 3" into "any".
            {"platform_ids": [3, "gba"]},
            {"genres_logic": None},
            {"statuses": {"not": "a list"}},
            # Any other operator would silently act as "any".
            {"statuses_logic": "NONE"},
            {"genres_logic": "not"},
            {"game_modes_logic": "NONE"},
        ],
    )
    def test_an_unusable_value_is_rejected_rather_than_raised(
        self, unusable: dict[str, Any]
    ) -> None:
        assert (
            RomFilterParams.from_stored_criteria({"genres": ["RPG"], **unusable})
            is None
        )

    @pytest.mark.parametrize("not_an_object", [[1], "genres", 5, None])
    def test_criteria_that_are_not_an_object_are_rejected_rather_than_raised(
        self, not_an_object: object
    ) -> None:
        assert RomFilterParams.from_stored_criteria(not_an_object) is None


class TestRegistryColumns:
    def test_every_filter_matches_against_the_facets_mirror(self) -> None:
        """Filters must not read `roms` or the `roms_metadata` view over it.

        Both carry the raw provider-metadata blobs inline, so matching against
        them reads the whole wide table: on a 40k-game library that made the
        gallery's count and id-index queries 5-8x slower than the same
        predicates against the narrow mirror.
        """
        for spec in ROM_FILTER_SPECS:
            if spec.column is None:  # metadata_providers, matched on id columns
                continue

            assert (
                spec.column.class_ is RomFacets
            ), f"{spec.name} reads {spec.column.class_.__name__}"
