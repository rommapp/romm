from typing import Any

import pytest
from sqlalchemy.exc import InvalidRequestError
from tests.factories import make_platform, make_rom

from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database import db_collection_handler, db_rom_handler
from handler.database.rom_filters import RomFilterParams
from models.collection import (
    MAX_COLLECTION_COVERS,
    Collection,
    SmartCollection,
    VirtualCollection,
)
from models.platform import Platform
from models.rom import Rom
from models.user import User


def _add_rom(
    platform: Platform,
    index: int,
    manual_metadata: dict[str, Any],
    cover: str | None = None,
) -> Rom:
    return make_rom(
        platform,
        f"manual_rom_{index}",
        manual_metadata=manual_metadata,
        path_cover_s=cover or "",
        path_cover_l=cover or "",
    )


def _criteria(smart_collection: SmartCollection) -> RomFilterParams:
    """The stored criteria, narrowed: these rows are all well-formed."""
    criteria = RomFilterParams.from_stored_criteria(smart_collection.filter_criteria)
    assert criteria is not None
    return criteria


def _virtual_collection(type: str, name: str) -> VirtualCollection | None:
    return next(
        (
            c
            for c in db_collection_handler.get_virtual_collections(type=type)
            if c.name == name
        ),
        None,
    )


def test_get_virtual_collections_includes_manual_franchises(
    platform: Platform, admin_user: User
) -> None:
    # The virtual_collections view sources from the generated metadata columns,
    # so manually-set franchises (with no IGDB match) must generate a franchise
    # collection once shared by more than 2 ROMs.
    for index in range(3):
        _add_rom(platform, index, {"franchises": ["Grow"]})

    collections = db_collection_handler.get_virtual_collections(type="franchise")

    grow = next((c for c in collections if c.name == "Grow"), None)
    assert grow is not None
    assert grow.type == "franchise"
    assert len(grow.rom_ids) == 3


def test_get_virtual_collections_respects_min_rom_threshold(
    platform: Platform, admin_user: User
) -> None:
    # Fewer than 3 ROMs sharing a value must not surface as a collection.
    for index in range(2):
        _add_rom(platform, index, {"franchises": ["Sparse"]})

    collections = db_collection_handler.get_virtual_collections(type="franchise")

    assert all(c.name != "Sparse" for c in collections)


def test_virtual_collection_membership_follows_metadata_edits(
    platform: Platform, admin_user: User
) -> None:
    # Membership is maintained by triggers on roms, so editing metadata must
    # move the rom between collections with no rebuild step in between.
    roms = [_add_rom(platform, index, {"genres": ["Shmup"]}) for index in range(3)]

    assert _virtual_collection("genre", "Shmup") is not None

    for rom in roms:
        db_rom_handler.update_rom(rom.id, {"manual_metadata": {"genres": ["Puzzle"]}})

    assert _virtual_collection("genre", "Shmup") is None

    puzzle = _virtual_collection("genre", "Puzzle")
    assert puzzle is not None
    assert set(puzzle.rom_ids) == {rom.id for rom in roms}


def test_virtual_collection_membership_drops_deleted_roms(
    platform: Platform, admin_user: User
) -> None:
    roms = [_add_rom(platform, index, {"genres": ["Pinball"]}) for index in range(4)]

    db_rom_handler.delete_rom(roms[0].id)

    pinball = _virtual_collection("genre", "Pinball")
    assert pinball is not None
    assert set(pinball.rom_ids) == {rom.id for rom in roms[1:]}


def test_get_virtual_collection_by_id_returns_covers(
    platform: Platform, admin_user: User
) -> None:
    roms = [
        _add_rom(platform, index, {"genres": ["Racing"]}, cover=f"cover_{index}.png")
        for index in range(3)
    ]
    collection = _virtual_collection("genre", "Racing")
    assert collection is not None

    by_id = db_collection_handler.get_virtual_collection(collection.id)

    assert by_id is not None
    assert set(by_id.rom_ids) == {rom.id for rom in roms}
    assert sorted(by_id.path_covers_s) == [f"cover_{index}.png" for index in range(3)]


def test_virtual_collection_covers_are_capped(
    platform: Platform, admin_user: User
) -> None:
    for index in range(MAX_COLLECTION_COVERS + 3):
        _add_rom(platform, index, {"genres": ["Rhythm"]}, cover=f"cover_{index}.png")

    collection = _virtual_collection("genre", "Rhythm")

    assert collection is not None
    assert len(collection.path_covers_s) == MAX_COLLECTION_COVERS
    assert len(collection.path_covers_l) == MAX_COLLECTION_COVERS


def test_filter_roms_by_virtual_collection(
    platform: Platform, admin_user: User
) -> None:
    in_collection = [
        _add_rom(platform, index, {"genres": ["Metroidvania"]}) for index in range(3)
    ]
    _add_rom(platform, 99, {"genres": ["Sports"]})

    collection = _virtual_collection("genre", "Metroidvania")
    assert collection is not None

    roms = db_rom_handler.get_roms_scalar(virtual_collection_id=collection.id)

    assert {rom.id for rom in roms} == {rom.id for rom in in_collection}


def test_filter_roms_by_collection(platform: Platform, admin_user: User) -> None:
    in_collection = [_add_rom(platform, index, {}) for index in range(3)]
    outside = _add_rom(platform, 99, {})

    collection = db_collection_handler.add_collection(
        Collection(name="Shelf", description="", user_id=admin_user.id),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        collection.id, [rom.id for rom in in_collection], visibility=UNRESTRICTED
    )

    roms = db_rom_handler.get_roms_scalar(
        collection_id=collection.id, user_id=admin_user.id
    )

    assert {rom.id for rom in roms} == {rom.id for rom in in_collection}
    assert outside.id not in {rom.id for rom in roms}


def test_filter_roms_by_another_users_private_collection_returns_nothing(
    platform: Platform, admin_user: User, editor_user: User
) -> None:
    rom = _add_rom(platform, 0, {})
    collection = db_collection_handler.add_collection(
        Collection(name="Shelf", description="", user_id=admin_user.id),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        collection.id, [rom.id], visibility=UNRESTRICTED
    )

    assert db_rom_handler.get_roms_scalar(collection_id=collection.id) == []
    assert (
        db_rom_handler.get_roms_scalar(
            collection_id=collection.id, user_id=editor_user.id
        )
        == []
    )


def test_filter_roms_by_unknown_collection_returns_nothing(
    platform: Platform, admin_user: User
) -> None:
    # A stale bookmark must not fall through to the whole library.
    _add_rom(platform, 0, {})

    roms = db_rom_handler.get_roms_scalar(collection_id=123456)

    assert list(roms) == []


def test_filter_roms_by_favorite_follows_the_users_own_collection(
    platform: Platform, admin_user: User, editor_user: User
) -> None:
    admin_pick = _add_rom(platform, 0, {})
    editor_pick = _add_rom(platform, 1, {})

    for user, rom in ((admin_user, admin_pick), (editor_user, editor_pick)):
        favorites = db_collection_handler.add_collection(
            Collection(
                name=f"Favorites {user.id}",
                description="",
                user_id=user.id,
                is_favorite=True,
            ),
            visibility=UNRESTRICTED,
        )
        db_collection_handler.add_roms_to_collection(
            favorites.id, [rom.id], visibility=UNRESTRICTED
        )

    admin_roms = db_rom_handler.get_roms_scalar(favorite=True, user_id=admin_user.id)
    editor_roms = db_rom_handler.get_roms_scalar(favorite=True, user_id=editor_user.id)

    assert {rom.id for rom in admin_roms} == {admin_pick.id}
    assert {rom.id for rom in editor_roms} == {editor_pick.id}


def test_filter_roms_by_non_favorite_without_a_collection(
    platform: Platform, admin_user: User
) -> None:
    roms = [_add_rom(platform, index, {}) for index in range(2)]

    not_favorites = db_rom_handler.get_roms_scalar(
        favorite=False, user_id=admin_user.id
    )

    assert {rom.id for rom in not_favorites} == {rom.id for rom in roms}


def test_stored_criteria_normalizes_legacy_selected_status_lists(
    admin_user: User,
) -> None:
    smart_collection = SmartCollection(
        name="Finished games",
        description="",
        user_id=admin_user.id,
        filter_criteria={"selected_status": ["finished", "completed_100"]},
    )

    criteria = _criteria(smart_collection)

    assert criteria.statuses == ["finished", "completed_100"]


def test_stored_criteria_wraps_legacy_scalar_values(admin_user: User) -> None:
    smart_collection = SmartCollection(
        name="Legacy shooter",
        description="",
        user_id=admin_user.id,
        filter_criteria={"selected_genre": "Shooter", "platform_id": 7},
    )

    criteria = _criteria(smart_collection)

    assert criteria.genres == ["Shooter"]
    assert criteria.platform_ids == [7]


def test_stored_criteria_passes_metadata_providers(admin_user: User) -> None:
    smart_collection = SmartCollection(
        name="IGDB and Moby matches",
        description="",
        user_id=admin_user.id,
        filter_criteria={
            "metadata_providers": ["igdb", "moby"],
            "metadata_providers_logic": "all",
        },
    )

    criteria = _criteria(smart_collection)

    assert criteria.metadata_providers == ["igdb", "moby"]
    assert criteria.metadata_providers_logic == "all"


def test_stored_criteria_passes_asset_and_soundtrack_filters(
    admin_user: User,
) -> None:
    smart_collection = SmartCollection(
        name="Games with saves and music",
        description="",
        user_id=admin_user.id,
        filter_criteria={
            "has_saves": True,
            "has_states": True,
            "has_soundtrack": True,
        },
    )

    criteria = _criteria(smart_collection)

    assert criteria.has_saves is True
    assert criteria.has_states is True
    assert criteria.has_soundtrack is True


def test_stored_criteria_passes_negative_boolean_filters(
    admin_user: User,
) -> None:
    smart_collection = SmartCollection(
        name="Unmatched games",
        description="",
        user_id=admin_user.id,
        filter_criteria={"matched": False},
    )

    criteria = _criteria(smart_collection)

    assert criteria.matched is False


def test_stored_criteria_passes_player_counts(admin_user: User) -> None:
    smart_collection = SmartCollection(
        name="Multiplayer games",
        description="",
        user_id=admin_user.id,
        filter_criteria={
            "player_counts": ["2", "4"],
            "player_counts_logic": "any",
        },
    )

    criteria = _criteria(smart_collection)

    assert criteria.player_counts == ["2", "4"]
    assert criteria.player_counts_logic == "any"


def test_stored_criteria_passes_tags(admin_user: User) -> None:
    smart_collection = SmartCollection(
        name="Prototypes and betas",
        description="",
        user_id=admin_user.id,
        filter_criteria={
            "tags": ["Proto", "Beta"],
            "tags_logic": "any",
        },
    )

    criteria = _criteria(smart_collection)

    assert criteria.tags == ["Proto", "Beta"]
    assert criteria.tags_logic == "any"


def test_stored_criteria_drops_nested_smart_collection_id(
    admin_user: User,
) -> None:
    # The v2 dialog stores the route it was created from, so a smart collection
    # built while viewing another one carries its id. Membership never nests.
    smart_collection = SmartCollection(
        name="Nested",
        description="",
        user_id=admin_user.id,
        filter_criteria={"smart_collection_id": 42, "matched": True},
    )

    criteria = _criteria(smart_collection)

    assert criteria.smart_collection_id is None
    assert criteria.matched is True


def _add_collection(
    owner: User, roms: list[Rom], name: str = "Shelf", is_public: bool = False
) -> Collection:
    collection = db_collection_handler.add_collection(
        Collection(name=name, description="", user_id=owner.id, is_public=is_public),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        collection.id, [rom.id for rom in roms], visibility=UNRESTRICTED
    )
    return collection


def _listed_collection(
    collection: Collection, visibility: RomVisibilityFilter = UNRESTRICTED
) -> Collection:
    return next(
        c
        for c in db_collection_handler.get_collections(
            visibility=visibility, user_id=None
        )
        if c.id == collection.id
    )


def _cover_names(urls: list[str]) -> list[str]:
    return [url.split("?")[0].rsplit("/", 1)[-1] for url in urls]


def test_the_collections_list_keeps_every_member_id_and_caps_the_covers(
    platform: Platform, admin_user: User
) -> None:
    roms = [
        _add_rom(platform, index, {}, cover=f"cover_{index}.png")
        for index in range(MAX_COLLECTION_COVERS + 3)
    ]

    listed = _listed_collection(_add_collection(admin_user, roms))

    assert set(listed.rom_ids) == {rom.id for rom in roms}
    assert listed.rom_count == len(roms)
    assert len(listed.path_covers_small) == MAX_COLLECTION_COVERS
    assert len(listed.path_covers_large) == MAX_COLLECTION_COVERS


def test_the_collections_list_covers_skip_members_without_one(
    platform: Platform, admin_user: User
) -> None:
    bare = [_add_rom(platform, index, {}) for index in range(3)]
    covered = [
        _add_rom(platform, 10 + index, {}, cover=f"cover_{index}.png")
        for index in range(2)
    ]

    listed = _listed_collection(_add_collection(admin_user, bare + covered))

    assert listed.rom_count == 5
    assert _cover_names(listed.path_covers_small) == ["cover_0.png", "cover_1.png"]


def test_the_collections_list_fills_each_cover_size_from_its_own_members(
    platform: Platform, admin_user: User
) -> None:
    large_only = [
        make_rom(
            platform,
            f"large_only_{index}",
            path_cover_s="",
            path_cover_l=f"large_{index}.png",
        )
        for index in range(MAX_COLLECTION_COVERS)
    ]
    both = [
        _add_rom(platform, 20 + index, {}, cover=f"both_{index}.png")
        for index in range(2)
    ]

    listed = _listed_collection(_add_collection(admin_user, large_only + both))

    assert _cover_names(listed.path_covers_small) == ["both_0.png", "both_1.png"]
    assert len(listed.path_covers_large) == MAX_COLLECTION_COVERS


def test_the_collections_list_takes_covers_only_from_visible_roms(
    platform: Platform, admin_user: User
) -> None:
    roms = [
        _add_rom(platform, index, {}, cover=f"cover_{index}.png") for index in range(3)
    ]
    visibility = RomVisibilityFilter(hidden_rom_ids=frozenset({roms[0].id}))

    listed = _listed_collection(
        _add_collection(admin_user, roms), visibility=visibility
    )

    assert _cover_names(listed.path_covers_small) == ["cover_1.png", "cover_2.png"]
    assert listed.rom_ids == [roms[1].id, roms[2].id]
    assert listed.rom_count == 2
    assert listed.hidden_rom_ids == [roms[0].id]


def test_the_collections_list_covers_skip_most_members_hidden(
    platform: Platform, admin_user: User
) -> None:
    roms = [
        _add_rom(platform, index, {}, cover=f"cover_{index}.png") for index in range(9)
    ]
    shown = [roms[2], roms[6]]
    visibility = RomVisibilityFilter(
        hidden_rom_ids=frozenset(rom.id for rom in roms if rom not in shown)
    )

    listed = _listed_collection(
        _add_collection(admin_user, roms), visibility=visibility
    )

    assert listed.rom_ids == [rom.id for rom in shown]
    assert _cover_names(listed.path_covers_small) == ["cover_2.png", "cover_6.png"]


def test_the_collections_list_leaves_out_members_on_a_hidden_platform(
    platform: Platform, admin_user: User
) -> None:
    other = make_platform("other_platform")
    shown = _add_rom(platform, 0, {}, cover="shown.png")
    hidden = make_rom(other, "on_hidden", path_cover_s="hidden.png")
    visibility = RomVisibilityFilter(hidden_platform_ids=frozenset({other.id}))

    listed = _listed_collection(
        _add_collection(admin_user, [shown, hidden]), visibility=visibility
    )

    assert listed.rom_ids == [shown.id]
    assert listed.hidden_rom_ids == [hidden.id]
    assert _cover_names(listed.path_covers_small) == ["shown.png"]


def test_the_collections_list_fills_the_cover_cap_from_the_visible_roms(
    platform: Platform, admin_user: User
) -> None:
    roms = [
        _add_rom(platform, index, {}, cover=f"cover_{index}.png")
        for index in range(2 * MAX_COLLECTION_COVERS)
    ]
    hidden = roms[:MAX_COLLECTION_COVERS]
    visibility = RomVisibilityFilter(hidden_rom_ids=frozenset(rom.id for rom in hidden))

    listed = _listed_collection(
        _add_collection(admin_user, roms), visibility=visibility
    )

    assert _cover_names(listed.path_covers_small) == [
        f"cover_{index}.png"
        for index in range(MAX_COLLECTION_COVERS, 2 * MAX_COLLECTION_COVERS)
    ]


def test_the_collections_list_for_a_user_leaves_out_private_collections_of_others(
    platform: Platform, admin_user: User, editor_user: User
) -> None:
    rom = _add_rom(platform, 0, {}, cover="cover_0.png")
    mine = _add_collection(admin_user, [rom], name="Mine")
    public = _add_collection(editor_user, [rom], name="Public", is_public=True)
    private = _add_collection(editor_user, [rom], name="Private")

    ids = {
        c.id
        for c in db_collection_handler.get_collections(
            visibility=UNRESTRICTED, user_id=admin_user.id
        )
    }

    assert {mine.id, public.id} <= ids
    assert private.id not in ids


def test_a_loaded_collection_never_loads_the_member_rows(
    platform: Platform, admin_user: User
) -> None:
    collection = _add_collection(admin_user, [_add_rom(platform, 0, {}, cover="c.png")])
    single = db_collection_handler.get_collection(
        collection.id, visibility=UNRESTRICTED
    )

    for loaded in (_listed_collection(collection), single):
        assert loaded is not None
        with pytest.raises(InvalidRequestError):
            _ = loaded.roms


def test_a_single_collection_caps_its_covers_like_the_collections_list(
    platform: Platform, admin_user: User
) -> None:
    roms = [
        _add_rom(platform, index, {}, cover=f"cover_{index}.png") for index in range(8)
    ]
    collection = _add_collection(admin_user, roms)

    single = db_collection_handler.get_collection(
        collection.id, visibility=UNRESTRICTED
    )

    assert single is not None
    assert single.rom_count == len(roms)
    assert _cover_names(single.path_covers_small) == [
        f"cover_{index}.png" for index in range(MAX_COLLECTION_COVERS)
    ]
    assert single.path_covers_small == _listed_collection(collection).path_covers_small


def test_a_collection_mutation_returns_the_visible_members(
    platform: Platform, admin_user: User
) -> None:
    shown = _add_rom(platform, 0, {}, cover="shown.png")
    hidden = _add_rom(platform, 1, {}, cover="hidden.png")
    visibility = RomVisibilityFilter(hidden_rom_ids=frozenset({hidden.id}))
    collection = _add_collection(admin_user, [])

    updated = db_collection_handler.add_roms_to_collection(
        collection.id, [shown.id, hidden.id], visibility=visibility
    )

    assert updated.rom_ids == [shown.id]
    assert updated.hidden_rom_ids == [hidden.id]
    assert _cover_names(updated.path_covers_small) == ["shown.png"]
