"""A hidden ROM changes no answer a caller gets: not a filter, a lookup, a cached
collection or its covers."""

import json

import pytest
from fakeredis import FakeRedis
from rq import Queue
from tests.auth_helpers import hide, user_headers
from tests.factories import make_platform, make_rom

from handler import smart_collections
from handler.database import (
    db_collection_handler,
    db_rom_handler,
    db_user_handler,
)
from handler.smart_collections import refresh_smart_collections_of
from models.collection import MAX_COLLECTION_COVERS, SmartCollection
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom
from models.user import User


def _smart_collection(
    owner: User, criteria: dict[str, object], *, is_public: bool = False
) -> SmartCollection:
    collection = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Smart",
            description="",
            user_id=owner.id,
            is_public=is_public,
            filter_criteria=criteria,
        )
    )
    refreshed = db_collection_handler.refresh_smart_collection(collection.id)
    assert refreshed is not None
    return refreshed


def _stored(collection_id: int) -> SmartCollection:
    collection = db_collection_handler.get_smart_collection(collection_id)
    assert collection is not None
    return collection


def _listed_ids(client, user: User, **params: object) -> set[int]:
    response = client.get("/api/roms", headers=user_headers(user), params=params)
    assert response.status_code == 200
    return {item["id"] for item in response.json()["items"]}


class TestSmartCollectionMembership:
    def test_creating_one_that_matches_only_a_hidden_rom_stores_nothing(
        self, client, viewer_user: User, platform: Platform, mocker
    ):
        hidden = make_rom(platform, "Hidden Quest")
        hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)
        update = mocker.spy(db_collection_handler, "update_smart_collection")

        response = client.post(
            "/api/collections/smart",
            headers=user_headers(viewer_user),
            data={
                "name": "Guess",
                "filter_criteria": json.dumps({"search_term": "hidden quest"}),
            },
        )

        assert response.status_code == 200
        assert response.json()["rom_ids"] == []
        assert update.call_count == 0

    def test_a_rom_over_the_owners_age_limit_is_no_member(
        self, viewer_user: User, platform: Platform
    ):
        make_rom(platform, "Unrated Quest")
        db_user_handler.update_user(viewer_user.id, {"hide_unrated_roms": True})

        collection = _smart_collection(viewer_user, {"platform_ids": [platform.id]})

        assert collection.rom_ids == []

    def test_a_disabled_owners_collection_still_follows_their_visibility(
        self, viewer_user: User, platform: Platform
    ):
        hidden = make_rom(platform, "Hidden Quest")
        hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)
        db_user_handler.update_user(viewer_user.id, {"enabled": False})

        collection = _smart_collection(viewer_user, {"platform_ids": [platform.id]})

        assert collection.rom_ids == []

    def test_a_change_to_a_hidden_rom_leaves_the_owners_row_alone(
        self, viewer_user: User, platform: Platform, mocker
    ):
        make_rom(platform, "Shown Quest")
        hidden = make_rom(platform, "Hidden Quest")
        hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)
        _smart_collection(viewer_user, {"platform_ids": [platform.id]})
        update = mocker.spy(db_collection_handler, "update_smart_collection")

        db_rom_handler.update_rom(hidden.id, {"path_cover_s": "a.png"})
        db_collection_handler.refresh_smart_collections_for_roms([hidden.id])
        db_collection_handler.refresh_smart_collections()

        assert update.call_count == 0

    def test_a_visibility_change_refreshes_the_users_collections(
        self, client, admin_user: User, viewer_user: User, platform: Platform, mocker
    ):
        rom = make_rom(platform, "Quest")
        hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
        collection = _smart_collection(viewer_user, {"platform_ids": [platform.id]})
        assert collection.rom_ids == []
        queue = Queue("default", connection=FakeRedis(version=7))
        mocker.patch.object(smart_collections, "default_queue", queue)

        response = client.request(
            "DELETE",
            "/api/permissions/hidden",
            headers=user_headers(admin_user),
            json={"entity": "roms", "entity_id": rom.id, "user_id": viewer_user.id},
        )

        assert response.status_code == 204
        [job] = queue.jobs
        job.func(*job.args)
        assert _stored(collection.id).rom_ids == [rom.id]

    def test_refreshing_some_users_leaves_the_others_alone(
        self, viewer_user: User, editor_user: User, platform: Platform
    ):
        theirs = _smart_collection(viewer_user, {"platform_ids": [platform.id]})
        others = _smart_collection(editor_user, {"platform_ids": [platform.id]})
        rom = make_rom(platform, "Quest")

        refresh_smart_collections_of([viewer_user.id])

        assert _stored(theirs.id).rom_ids == [rom.id]
        assert _stored(others.id).rom_ids == []

    def test_covers_and_ids_match_a_library_without_the_hidden_roms(
        self, client, admin_user: User, viewer_user: User, platform: Platform
    ):
        roms = [
            make_rom(
                platform,
                f"Quest {index}",
                path_cover_s=f"roms/1/{index}/s.png",
                path_cover_l=f"roms/1/{index}/l.png",
            )
            for index in range(MAX_COLLECTION_COVERS + 2)
        ]
        collection = _smart_collection(
            admin_user, {"platform_ids": [platform.id]}, is_public=True
        )
        for rom in roms[:2]:
            hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

        body = client.get(
            f"/api/collections/smart/{collection.id}",
            headers=user_headers(viewer_user),
        ).json()

        assert set(body["rom_ids"]) == {rom.id for rom in roms[2:]}
        for key, size in (("path_covers_small", "s"), ("path_covers_large", "l")):
            assert [url.rsplit("?")[0].split("resources/")[1] for url in body[key]] == [
                f"roms/1/{index}/{size}.png" for index in range(2, len(roms))
            ]

    def test_covers_come_from_past_the_leading_members(
        self, client, mocker, admin_user: User, viewer_user: User, platform: Platform
    ):
        mocker.patch(
            "handler.database.collections_handler.SMART_COLLECTION_COVERS_BATCH_SIZE", 1
        )
        mocker.patch("handler.database.collections_handler.ROM_COVERS_BATCH_SIZE", 2)
        make_rom(platform, "A bare")
        hidden = make_rom(platform, "B hidden", path_cover_s="hidden.png")
        for name in ("C bare", "D bare"):
            make_rom(platform, name)
        make_rom(platform, "E covered", path_cover_s="e.png")
        make_rom(platform, "F covered", path_cover_s="f.png")
        collection = _smart_collection(
            admin_user, {"platform_ids": [platform.id]}, is_public=True
        )
        hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)

        body = client.get(
            f"/api/collections/smart/{collection.id}",
            headers=user_headers(viewer_user),
        ).json()

        assert [
            url.split("?")[0].rsplit("/", 1)[1] for url in body["path_covers_small"]
        ] == ["e.png", "f.png"]
        assert body["path_covers_large"] == []

    def test_cover_urls_look_alike_whether_or_not_a_member_is_hidden(
        self, client, admin_user: User, viewer_user: User, platform: Platform
    ):
        shown = make_rom(platform, "Quest", path_cover_s="s.png", path_cover_l="l.png")
        member = make_rom(platform, "Quest Two")
        unrelated = make_rom(make_platform("gba"), "Elsewhere")
        collection = _smart_collection(
            admin_user, {"platform_ids": [platform.id]}, is_public=True
        )

        def covers() -> list[str]:
            body = client.get(
                f"/api/collections/smart/{collection.id}",
                headers=user_headers(viewer_user),
            ).json()
            assert shown.id in body["rom_ids"]
            return [*body["path_covers_small"], *body["path_covers_large"]]

        hide(PermEntity.ROMS, unrelated.id, user_id=viewer_user.id)
        without_hidden_member = covers()
        hide(PermEntity.ROMS, member.id, user_id=viewer_user.id)

        assert covers() == without_hidden_member


class TestDuplicateFilter:
    @pytest.fixture
    def twins(self, viewer_user: User, platform: Platform) -> tuple[Rom, Rom]:
        shown = make_rom(platform, "shown", igdb_id=777)
        hidden = make_rom(platform, "hidden", igdb_id=777)
        hide(PermEntity.ROMS, hidden.id, user_id=viewer_user.id)
        return shown, hidden

    def test_a_hidden_version_is_no_duplicate(
        self, client, admin_user: User, viewer_user: User, twins: tuple[Rom, Rom]
    ):
        shown, hidden = twins

        assert _listed_ids(client, viewer_user, duplicate=True) == set()
        assert _listed_ids(client, viewer_user, duplicate=False) == {shown.id}
        assert _listed_ids(client, admin_user, duplicate=True) == {shown.id, hidden.id}

    def test_a_visible_version_among_hidden_ones_is_a_duplicate(
        self, client, viewer_user: User, platform: Platform, twins: tuple[Rom, Rom]
    ):
        third = make_rom(platform, "third", igdb_id=777)

        assert _listed_ids(client, viewer_user, duplicate=True) == {
            twins[0].id,
            third.id,
        }

    def test_smart_collection_criteria_ignore_a_hidden_version(
        self, client, admin_user: User, viewer_user: User, twins: tuple[Rom, Rom]
    ):
        collection = _smart_collection(admin_user, {"duplicate": True}, is_public=True)

        assert (
            _listed_ids(client, viewer_user, smart_collection_id=collection.id) == set()
        )

    def test_grouped_smart_collection_criteria_fall_back_to_a_visible_version(
        self, client, admin_user: User, viewer_user: User, platform: Platform
    ):
        main = make_rom(platform, "Quest (USA)", igdb_id=778)
        other = make_rom(platform, "Quest (USA) (Beta)", igdb_id=778)
        collection = _smart_collection(
            admin_user, {"group_by_meta_id": True}, is_public=True
        )
        assert collection.rom_ids == [main.id]
        hide(PermEntity.ROMS, main.id, user_id=viewer_user.id)

        assert _listed_ids(client, viewer_user, smart_collection_id=collection.id) == {
            other.id
        }


def test_by_hash_finds_the_visible_copy_beside_a_hidden_one(
    client, viewer_user: User, platform: Platform
):
    sha1 = "b" * 40
    copies = [make_rom(platform, name, sha1_hash=sha1) for name in ("one", "two")]
    hide(PermEntity.ROMS, copies[0].id, user_id=viewer_user.id)

    response = client.get(
        "/api/roms/by-hash",
        headers=user_headers(viewer_user),
        params={"sha1_hash": sha1},
    )

    assert response.status_code == 200
    assert response.json()["id"] == copies[1].id
    hide(PermEntity.ROMS, copies[1].id, user_id=viewer_user.id)
    response = client.get(
        "/api/roms/by-hash",
        headers=user_headers(viewer_user),
        params={"sha1_hash": sha1},
    )
    assert response.status_code == 404
