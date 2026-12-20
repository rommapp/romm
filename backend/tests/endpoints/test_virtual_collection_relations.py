"""IGDB parents and children on virtual collections, and who may see them."""

from typing import Any
from unittest.mock import patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.auth_helpers import hide, user_headers
from tests.factories import make_rom

from handler.database import db_igdb_collection_handler
from models.collection import VirtualCollection
from models.igdb_collection import IGDBCollection, IGDBCollectionRelation
from models.igdb_collection import IGDBCollectionRelationType as Kind
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom
from models.user import User

ZELDA, OCARINA, WARRIORS, TINGLE = 1, 2, 3, 4
NAMES = {
    ZELDA: "Zelda",
    OCARINA: "Ocarina",
    WARRIORS: "Hyrule Warriors",
    TINGLE: "Tingle",
}


def _id(name: str, type_: str = "collection") -> str:
    return VirtualCollection.make_id(name, type_)


def _roms(platform: Platform, name: str, count: int, **metadata: Any) -> list[Rom]:
    return [
        make_rom(
            platform,
            f"{name} {index}",
            igdb_metadata={"collections": [name], **metadata},
        )
        for index in range(count)
    ]


def _get(client: TestClient, user: User, name: str, type_: str = "collection"):
    return client.get(
        f"/api/collections/virtual/{_id(name, type_)}", headers=user_headers(user)
    )


def _related(body: dict[str, Any], side: str) -> list[tuple[str, str, int]]:
    return [(r["name"], r["relation_type"], r["rom_count"]) for r in body[side]]


@pytest.fixture
def series(platform: Platform) -> dict[str, list[Rom]]:
    """Zelda holds two subseries and a spin-off; Tingle is too small to be listed."""
    library = {
        "Zelda": _roms(platform, "Zelda", 3),
        "Ocarina": _roms(platform, "Ocarina", 3),
        "Hyrule Warriors": _roms(platform, "Hyrule Warriors", 4),
        "Tingle": _roms(platform, "Tingle", 2),
    }
    db_igdb_collection_handler.replace_relations(
        list(NAMES),
        [
            IGDBCollection(igdb_id=i, name=name, slug=name.lower(), url=None)
            for i, name in NAMES.items()
        ],
        [
            IGDBCollectionRelation(
                igdb_id=10,
                parent_id=ZELDA,
                child_id=WARRIORS,
                relation_type=Kind.SPIN_OFF_SERIES,
            ),
            IGDBCollectionRelation(
                igdb_id=11,
                parent_id=ZELDA,
                child_id=OCARINA,
                relation_type=Kind.SUBSERIES,
            ),
            IGDBCollectionRelation(
                igdb_id=12,
                parent_id=ZELDA,
                child_id=TINGLE,
                relation_type=Kind.SUBSERIES,
            ),
        ],
    )
    return library


class TestRelations:
    def test_a_parent_lists_its_children_subseries_first(
        self, client, admin_user, series
    ):
        body = _get(client, admin_user, "Zelda").json()

        assert _related(body, "children") == [
            ("Ocarina", "subseries", 3),
            ("Hyrule Warriors", "spin_off_series", 4),
        ]
        assert [c["id"] for c in body["children"]] == [
            _id("Ocarina"),
            _id("Hyrule Warriors"),
        ]
        assert body["parents"] == []

    def test_a_child_names_its_parent(self, client, admin_user, series):
        body = _get(client, admin_user, "Ocarina").json()

        assert _related(body, "parents") == [("Zelda", "subseries", 3)]
        assert body["children"] == []

    def test_a_related_name_igdb_gives_to_two_collections_is_left_out(
        self, client, admin_user, series
    ):
        db_igdb_collection_handler.replace_relations(
            [],
            [IGDBCollection(igdb_id=99, name="Ocarina", slug="ocarina-2", url=None)],
            [],
        )

        body = _get(client, admin_user, "Zelda").json()

        assert [c["name"] for c in body["children"]] == ["Hyrule Warriors"]

    def test_a_relation_spanning_two_chunks_is_listed_once(
        self, client, admin_user, series
    ):
        with patch("handler.database.igdb_collections_handler.ID_CHUNK_SIZE", 1):
            response = client.get(
                "/api/collections/virtual?type=collection",
                headers=user_headers(admin_user),
            )

        zelda = next(c for c in response.json() if c["name"] == "Zelda")
        assert [c["name"] for c in zelda["children"]] == [
            "Ocarina",
            "Hyrule Warriors",
        ]

    def test_a_collection_too_small_to_be_listed_is_left_out(
        self, client, admin_user, series
    ):
        children = _get(client, admin_user, "Zelda").json()["children"]

        assert "Tingle" not in [c["name"] for c in children]

    def test_a_collection_igdb_knows_nothing_of_has_no_relations(
        self, client, admin_user, platform, series
    ):
        _roms(platform, "Unrelated", 3)

        body = _get(client, admin_user, "Unrelated").json()

        assert body["parents"] == [] and body["children"] == []

    def test_only_collections_carry_relations(
        self, client, admin_user, platform, series
    ):
        _roms(platform, "Zelda Genre", 3, genres=["Zelda"])

        body = _get(client, admin_user, "Zelda", "genre").json()

        assert body["parents"] == [] and body["children"] == []

    def test_the_list_carries_them_too(self, client, admin_user, series):
        resp = client.get(
            "/api/collections/virtual",
            headers=user_headers(admin_user),
            params={"type": "collection"},
        )

        by_name = {c["name"]: c for c in resp.json()}
        assert [c["name"] for c in by_name["Zelda"]["children"]] == [
            "Ocarina",
            "Hyrule Warriors",
        ]
        assert [p["name"] for p in by_name["Ocarina"]["parents"]] == ["Zelda"]


class TestVisibility:
    def test_a_child_the_caller_cannot_see_is_left_out(
        self, client, viewer_user, series
    ):
        for rom in series["Ocarina"]:
            hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

        body = _get(client, viewer_user, "Zelda").json()

        assert [c["name"] for c in body["children"]] == ["Hyrule Warriors"]

    def test_a_partly_hidden_child_counts_only_what_is_visible(
        self, client, viewer_user, series
    ):
        hide(PermEntity.ROMS, series["Hyrule Warriors"][0].id, user_id=viewer_user.id)

        body = _get(client, viewer_user, "Zelda").json()

        assert _related(body, "children")[-1] == (
            "Hyrule Warriors",
            "spin_off_series",
            3,
        )

    def test_a_parent_the_caller_cannot_see_is_left_out(
        self, client, viewer_user, series
    ):
        for rom in series["Zelda"]:
            hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

        body = _get(client, viewer_user, "Ocarina").json()

        assert body["parents"] == []

    def test_a_hidden_collection_still_reads_as_missing(
        self, client, viewer_user, series
    ):
        for rom in series["Ocarina"]:
            hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

        assert (
            _get(client, viewer_user, "Ocarina").status_code
            == status.HTTP_404_NOT_FOUND
        )

    def test_the_admin_sees_what_the_viewer_does_not(
        self, client, admin_user, viewer_user, series
    ):
        for rom in series["Ocarina"]:
            hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

        children = _get(client, admin_user, "Zelda").json()["children"]

        assert [c["name"] for c in children] == ["Ocarina", "Hyrule Warriors"]
