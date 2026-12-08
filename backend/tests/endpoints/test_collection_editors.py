from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from sqlalchemy import update
from tests.audit_events import recorded_events
from tests.factories import make_device_token

from endpoints.collections import COLLECTION_EDITORS_MAX, COLLECTION_UPDATED_EVENT
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_collection_handler, db_user_handler
from handler.database.base_handler import sync_session
from handler.filesystem import fs_resource_handler
from handler.socket_handler import socket_handler
from models.collection import Collection, SmartCollection
from models.permission import HiddenEntity, PermEntity
from models.rom import Rom
from models.user import KIOSK_USER_ID, User

# Most tests make the plain `viewer_user` the collection editor and use the
# Editor-group `editor_user` as the outsider, so a pass shows the grant at work.


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _hide_rom(rom_id: int, user_id: int) -> None:
    with sync_session.begin() as session:
        session.add(
            HiddenEntity(entity=PermEntity.ROMS, entity_id=rom_id, user_id=user_id)
        )


@pytest.fixture
def emit(mocker: MockerFixture) -> AsyncMock:
    mock = AsyncMock()
    mocker.patch.object(socket_handler, "emit_to_user", mock)
    return mock


@pytest.fixture
def game_night(admin_user: User) -> Collection:
    return db_collection_handler.add_collection(
        Collection(name="Game Night", description="", user_id=admin_user.id),
        visibility=UNRESTRICTED,
    )


@pytest.fixture
def with_editor(game_night: Collection, viewer_user: User) -> Collection:
    """Game Night with one editor."""
    return db_collection_handler.set_collection_editors(
        game_night.id, [viewer_user.id], visibility=UNRESTRICTED
    )


def _emitted(emit: AsyncMock) -> dict[int, dict[str, Any]]:
    """The collection:updated payload pushed to each user."""
    return {
        call.args[0]: call.args[2]
        for call in emit.await_args_list
        if call.args[1] == COLLECTION_UPDATED_EVENT
    }


class TestEditorManagement:
    def test_owner_sets_editors(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        viewer_user: User,
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["editors"] == [
            {"user_id": viewer_user.id, "username": viewer_user.username}
        ]

    def test_owner_can_clear_editors(
        self, client: TestClient, access_token: str, with_editor: Collection
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": []},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["editors"] == []

    def test_owner_is_never_listed_as_editor(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        admin_user: User,
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [admin_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["editors"] == []

    def test_editor_cannot_change_editors(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        editor_user: User,
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [editor_user.id]},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.editor_ids == [
            with_editor.editor_ids[0]
        ]

    def test_stranger_cannot_change_editors(
        self,
        client: TestClient,
        editor_access_token: str,
        game_night: Collection,
        editor_user: User,
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [editor_user.id]},
            headers=_auth(editor_access_token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_unknown_user_is_refused(
        self, client: TestClient, access_token: str, game_night: Collection
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [987654]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json()["detail"] == "Some users can't be editors"
        refreshed = db_collection_handler.get_collection(
            game_night.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.editor_ids == []

    def test_kiosk_guest_is_refused(
        self, client: TestClient, access_token: str, game_night: Collection
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [KIOSK_USER_ID]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json()["detail"] == "Some users can't be editors"

    def test_disabled_user_is_refused(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        viewer_user: User,
    ):
        db_user_handler.update_user(viewer_user.id, {"enabled": False})

        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json()["detail"] == "Some users can't be editors"

    def test_disabled_editor_can_stay_or_go(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
    ):
        db_user_handler.update_user(viewer_user.id, {"enabled": False})

        resent = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )
        removed = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": []},
            headers=_auth(access_token),
        )

        assert resent.status_code == status.HTTP_200_OK
        assert removed.status_code == status.HTTP_200_OK
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.editor_ids == []

    def test_editors_list_is_capped(
        self, client: TestClient, access_token: str, game_night: Collection
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": list(range(1000, 1000 + COLLECTION_EDITORS_MAX + 1))},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_favorites_cannot_have_editors(
        self, client: TestClient, access_token: str, admin_user: User, viewer_user: User
    ):
        favorites = db_collection_handler.add_collection(
            Collection(
                name="Favorites",
                description="",
                is_favorite=True,
                user_id=admin_user.id,
            ),
            visibility=UNRESTRICTED,
        )

        response = client.put(
            f"/api/collections/{favorites.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_unknown_collection_is_404(self, client: TestClient, access_token: str):
        response = client.put(
            "/api/collections/987654/editors",
            json={"user_ids": []},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_needs_collections_write_scope(
        self, client: TestClient, game_night: Collection, admin_user: User
    ):
        _, read_only = make_device_token(admin_user, None, scopes="collections.read")

        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": []},
            headers=_auth(read_only),
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_removed_editor_loses_their_scoped_smart_collection(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
        rom: Rom,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )
        scoped = db_collection_handler.add_smart_collection(
            SmartCollection(
                name="From Game Night",
                description="",
                user_id=viewer_user.id,
                filter_criteria={"collection_id": with_editor.id},
            )
        )
        refreshed = db_collection_handler.refresh_smart_collection(scoped.id)
        assert refreshed is not None and refreshed.rom_ids == [rom.id]

        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": []},
            headers=_auth(access_token),
        )
        assert response.status_code == status.HTTP_200_OK

        after = db_collection_handler.get_smart_collection(scoped.id)
        assert after is not None and after.rom_ids == []

    def test_deleting_an_editor_account_drops_the_grant(
        self, with_editor: Collection, viewer_user: User
    ):
        db_user_handler.delete_user(viewer_user.id)

        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.editor_ids == []

    def test_deleting_the_collection_drops_its_editors(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
    ):
        response = client.delete(
            f"/api/collections/{with_editor.id}", headers=_auth(access_token)
        )

        assert response.status_code == status.HTTP_200_OK
        assert db_collection_handler.get_edited_collection_ids(viewer_user.id) == set()

    def test_editors_change_is_audited(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        viewer_user: User,
    ):
        granted = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )
        revoked = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": []},
            headers=_auth(access_token),
        )

        assert granted.status_code == status.HTTP_200_OK
        assert revoked.status_code == status.HTTP_200_OK
        # recorded_events() is newest first.
        events = [e for e in recorded_events() if e.action == "collection.edit"]
        assert [e.target_id for e in events] == [str(game_night.id)] * 2
        assert [e.data for e in events] == [
            {
                "changed": ["editors"],
                "editors_added": [],
                "editors_removed": [viewer_user.id],
            },
            {
                "changed": ["editors"],
                "editors_added": [viewer_user.id],
                "editors_removed": [],
            },
        ]

    def test_unchanged_editors_are_not_audited(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert [e for e in recorded_events() if e.action == "collection.edit"] == []


class TestEditorWrites:
    def test_editor_adds_roms(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["rom_ids"] == [rom.id]

    def test_editor_removes_roms(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )

        response = client.request(
            "DELETE",
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["rom_ids"] == []

    def test_non_editor_cannot_add(
        self,
        client: TestClient,
        editor_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(editor_access_token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.rom_ids == []

    def test_non_editor_cannot_remove(
        self,
        client: TestClient,
        editor_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )

        response = client.request(
            "DELETE",
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(editor_access_token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_editor_cannot_remove_a_rom_hidden_from_them(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        viewer_user: User,
        rom: Rom,
        second_rom: Rom,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id, second_rom.id], visibility=UNRESTRICTED
        )
        _hide_rom(rom.id, viewer_user.id)

        response = client.request(
            "DELETE",
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id, second_rom.id]},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.rom_ids == [rom.id]

    def test_public_collection_is_not_editable_by_everyone(
        self,
        client: TestClient,
        editor_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        db_collection_handler.update_collection(
            with_editor.id, {"is_public": True}, visibility=UNRESTRICTED
        )

        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(editor_access_token),
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_newly_added_editor_can_add_straight_away(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        editor_user: User,
        editor_access_token: str,
        rom: Rom,
    ):
        # The token predates the grant, so it can't carry it. Before the grant the
        # private collection reads as missing.
        refused = client.post(
            f"/api/collections/{game_night.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(editor_access_token),
        )
        assert refused.status_code == status.HTTP_404_NOT_FOUND

        granted = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [editor_user.id]},
            headers=_auth(access_token),
        )
        assert granted.status_code == status.HTTP_200_OK

        response = client.post(
            f"/api/collections/{game_night.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(editor_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["rom_ids"] == [rom.id]

    def test_removed_editor_is_refused_straight_away(
        self,
        client: TestClient,
        access_token: str,
        viewer_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        removed = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": []},
            headers=_auth(access_token),
        )
        assert removed.status_code == status.HTTP_200_OK

        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_editor_renames_and_keeps_ownership(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        admin_user: User,
        rom: Rom,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )

        response = client.put(
            f"/api/collections/{with_editor.id}",
            data={"name": "Friday Games", "rom_ids": f"[{rom.id}]"},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["name"] == "Friday Games"
        assert body["user_id"] == admin_user.id
        assert body["rom_ids"] == [rom.id]

    def test_editor_cannot_share(
        self, client: TestClient, viewer_access_token: str, with_editor: Collection
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}",
            params={"is_public": True},
            data={"rom_ids": "[]"},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.is_public is False

    def test_editor_may_resend_current_visibility(
        self, client: TestClient, viewer_access_token: str, with_editor: Collection
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}",
            params={"is_public": False},
            data={"rom_ids": "[]", "name": "Renamed"},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["name"] == "Renamed"

    def test_editor_cannot_use_visibility_route(
        self, client: TestClient, viewer_access_token: str, with_editor: Collection
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}/visibility",
            json={"is_public": True},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_editor_cannot_delete(
        self, client: TestClient, viewer_access_token: str, with_editor: Collection
    ):
        response = client.delete(
            f"/api/collections/{with_editor.id}", headers=_auth(viewer_access_token)
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert (
            db_collection_handler.get_collection(
                with_editor.id, visibility=UNRESTRICTED
            )
            is not None
        )

    def test_rename_clash_is_checked_against_the_owner(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        admin_user: User,
    ):
        db_collection_handler.add_collection(
            Collection(name="Taken", description="", user_id=admin_user.id),
            visibility=UNRESTRICTED,
        )

        response = client.put(
            f"/api/collections/{with_editor.id}",
            data={"name": "Taken", "rom_ids": "[]"},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_409_CONFLICT


class TestEditorReads:
    def test_editor_sees_private_collection(
        self, client: TestClient, viewer_access_token: str, with_editor: Collection
    ):
        response = client.get(
            f"/api/collections/{with_editor.id}", headers=_auth(viewer_access_token)
        )

        assert response.status_code == status.HTTP_200_OK

    def test_editor_lists_private_collection(
        self, client: TestClient, viewer_access_token: str, with_editor: Collection
    ):
        listed = client.get("/api/collections", headers=_auth(viewer_access_token))
        ids = client.get(
            "/api/collections/identifiers", headers=_auth(viewer_access_token)
        )

        assert with_editor.id in [c["id"] for c in listed.json()]
        assert with_editor.id in ids.json()

    def test_non_editor_still_cannot_see_private_collection(
        self, client: TestClient, editor_access_token: str, with_editor: Collection
    ):
        response = client.get(
            f"/api/collections/{with_editor.id}", headers=_auth(editor_access_token)
        )
        ids = client.get(
            "/api/collections/identifiers", headers=_auth(editor_access_token)
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert with_editor.id not in ids.json()

    def test_editor_filters_roms_by_private_collection(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )

        response = client.get(
            f"/api/roms?collection_id={with_editor.id}",
            headers=_auth(viewer_access_token),
        )

        assert [item["id"] for item in response.json()["items"]] == [rom.id]


class TestCollectionUpdatedEvent:
    def test_add_pushes_to_owner_and_editors(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        admin_user: User,
        viewer_user: User,
        rom: Rom,
        emit: AsyncMock,
    ):
        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        payload = {
            "collection_id": with_editor.id,
            "rom_ids_added": [rom.id],
            "rom_ids_removed": [],
        }
        assert _emitted(emit) == {admin_user.id: payload, viewer_user.id: payload}

    def test_remove_pushes_to_owner_and_editors(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        admin_user: User,
        viewer_user: User,
        rom: Rom,
        emit: AsyncMock,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )

        response = client.request(
            "DELETE",
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        payload = {
            "collection_id": with_editor.id,
            "rom_ids_added": [],
            "rom_ids_removed": [rom.id],
        }
        assert _emitted(emit) == {admin_user.id: payload, viewer_user.id: payload}

    def test_update_pushes_the_membership_diff(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        admin_user: User,
        viewer_user: User,
        rom: Rom,
        second_rom: Rom,
        emit: AsyncMock,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )

        response = client.put(
            f"/api/collections/{with_editor.id}",
            data={"rom_ids": f"[{second_rom.id}]"},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        payload = {
            "collection_id": with_editor.id,
            "rom_ids_added": [second_rom.id],
            "rom_ids_removed": [rom.id],
        }
        assert _emitted(emit) == {admin_user.id: payload, viewer_user.id: payload}

    def test_rename_pushes_with_no_rom_changes(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
        emit: AsyncMock,
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}",
            data={"name": "Renamed", "rom_ids": "[]"},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert _emitted(emit)[viewer_user.id] == {
            "collection_id": with_editor.id,
            "rom_ids_added": [],
            "rom_ids_removed": [],
        }

    def test_no_change_pushes_nothing(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        rom: Rom,
        emit: AsyncMock,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )

        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert _emitted(emit) == {}

    def test_refused_write_pushes_nothing(
        self,
        client: TestClient,
        editor_access_token: str,
        with_editor: Collection,
        rom: Rom,
        emit: AsyncMock,
    ):
        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(editor_access_token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert _emitted(emit) == {}

    def test_newly_added_editor_hears_the_next_add(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        viewer_user: User,
        rom: Rom,
        emit: AsyncMock,
    ):
        granted = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )
        assert granted.status_code == status.HTTP_200_OK
        emit.reset_mock()

        response = client.post(
            f"/api/collections/{game_night.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert _emitted(emit)[viewer_user.id]["rom_ids_added"] == [rom.id]

    def test_editor_change_tells_removed_editors(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        admin_user: User,
        viewer_user: User,
        editor_user: User,
        emit: AsyncMock,
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [editor_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        empty = {
            "collection_id": with_editor.id,
            "rom_ids_added": [],
            "rom_ids_removed": [],
        }
        assert _emitted(emit) == {
            admin_user.id: empty,
            viewer_user.id: empty,
            editor_user.id: empty,
        }

    def test_unchanged_editors_push_nothing(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
        emit: AsyncMock,
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert _emitted(emit) == {}

    def test_visibility_change_pushes_to_owner_and_editors(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        admin_user: User,
        viewer_user: User,
        emit: AsyncMock,
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}/visibility",
            json={"is_public": not with_editor.is_public},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        empty = {
            "collection_id": with_editor.id,
            "rom_ids_added": [],
            "rom_ids_removed": [],
        }
        assert _emitted(emit) == {admin_user.id: empty, viewer_user.id: empty}

    def test_unchanged_visibility_pushes_nothing(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        emit: AsyncMock,
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}/visibility",
            json={"is_public": with_editor.is_public},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert _emitted(emit) == {}

    def test_delete_pushes_to_owner_and_editors(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        admin_user: User,
        viewer_user: User,
        emit: AsyncMock,
    ):
        response = client.delete(
            f"/api/collections/{with_editor.id}", headers=_auth(access_token)
        )

        assert response.status_code == status.HTTP_200_OK
        payload = {
            "collection_id": with_editor.id,
            "rom_ids_added": [],
            "rom_ids_removed": [],
        }
        assert _emitted(emit) == {admin_user.id: payload, viewer_user.id: payload}

    def test_hidden_rom_ids_are_left_out_per_recipient(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        admin_user: User,
        viewer_user: User,
        rom: Rom,
        second_rom: Rom,
        emit: AsyncMock,
    ):
        _hide_rom(rom.id, viewer_user.id)

        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id, second_rom.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        sent = _emitted(emit)
        assert sent[admin_user.id]["rom_ids_added"] == sorted([rom.id, second_rom.id])
        assert sent[viewer_user.id]["rom_ids_added"] == [second_rom.id]

    def test_visibility_lookup_failure_sends_no_ids(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
        rom: Rom,
        emit: AsyncMock,
        mocker: MockerFixture,
    ):
        mocker.patch(
            "endpoints.collections.resolve_permissions", side_effect=RuntimeError
        )

        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert _emitted(emit)[viewer_user.id]["rom_ids_added"] == []


class TestClientTokens:
    def test_editor_client_token_adds_roms(
        self,
        client: TestClient,
        with_editor: Collection,
        viewer_user: User,
        rom: Rom,
    ):
        # A client token, as romm-comm holds, needs no extra scope.
        _, raw_token = make_device_token(
            viewer_user, None, scopes="collections.read collections.write"
        )

        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(raw_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["rom_ids"] == [rom.id]


_LONG_AGO = datetime(2020, 1, 1, tzinfo=timezone.utc)


def _backdate(collection_id: int) -> None:
    """Set the collection's updated_at far in the past (MariaDB keeps seconds)."""
    with sync_session.begin() as session:
        session.execute(
            update(Collection)
            .where(Collection.id == collection_id)
            .values(updated_at=_LONG_AGO)
        )


def _synced_ids(client: TestClient, token: str, after: datetime) -> list[int]:
    response = client.get(
        "/api/collections",
        params={"updated_after": after.isoformat()},
        headers=_auth(token),
    )
    assert response.status_code == status.HTTP_200_OK
    return [c["id"] for c in response.json()]


class TestEditorsSync:
    def test_new_editor_syncs_collection_with_updated_after(
        self,
        client: TestClient,
        access_token: str,
        viewer_access_token: str,
        game_night: Collection,
        viewer_user: User,
    ):
        _backdate(game_night.id)
        cutoff = _LONG_AGO + timedelta(days=1)
        assert game_night.id not in _synced_ids(client, access_token, cutoff)

        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert game_night.id in _synced_ids(client, viewer_access_token, cutoff)

    def test_removing_an_editor_bumps_updated_at_for_the_owner(
        self,
        client: TestClient,
        access_token: str,
        viewer_access_token: str,
        with_editor: Collection,
    ):
        _backdate(with_editor.id)
        cutoff = _LONG_AGO + timedelta(days=1)

        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": []},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert with_editor.id in _synced_ids(client, access_token, cutoff)
        # A removed editor's sync no longer sees the private collection;
        # they learn of the removal from the socket event.
        assert with_editor.id not in _synced_ids(client, viewer_access_token, cutoff)

    def test_unchanged_editors_leave_updated_at_alone(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
    ):
        _backdate(with_editor.id)
        cutoff = _LONG_AGO + timedelta(days=1)

        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert with_editor.id not in _synced_ids(client, access_token, cutoff)


def _version(collection_id: int) -> int:
    collection = db_collection_handler.get_collection(
        collection_id, visibility=UNRESTRICTED
    )
    assert collection is not None
    return collection.version


def _rom_ids(collection_id: int) -> list[int]:
    collection = db_collection_handler.get_collection(
        collection_id, visibility=UNRESTRICTED
    )
    assert collection is not None
    return collection.rom_ids


def _set_version(collection_id: int, version: int) -> None:
    with sync_session.begin() as session:
        session.execute(
            update(Collection)
            .where(Collection.id == collection_id)
            .values(version=version)
        )


@pytest.fixture
def cover_writes(mocker: MockerFixture) -> list[AsyncMock]:
    """Every filesystem cover write the update route could make, mocked."""
    return [
        mocker.patch.object(fs_resource_handler, name, AsyncMock(return_value=value))
        for name, value in (
            ("remove_cover", {"path_cover_s": "", "path_cover_l": ""}),
            ("store_artwork", ("l.png", "s.png")),
            ("get_cover", ("s.png", "l.png")),
        )
    ]


class TestOptionalRomIds:
    def test_update_without_rom_ids_keeps_the_roms(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        rom: Rom,
        second_rom: Rom,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id], visibility=UNRESTRICTED
        )

        response = client.put(
            f"/api/collections/{with_editor.id}",
            data={"name": "Friday Games"},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["name"] == "Friday Games"
        assert response.json()["rom_ids"] == [rom.id]

    def test_rom_added_after_load_survives_and_is_not_credited(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        admin_user: User,
        viewer_user: User,
        rom: Rom,
        emit: AsyncMock,
        mocker: MockerFixture,
    ):
        # Another editor adds a ROM between this save's read and its write.
        get_collection = db_collection_handler.get_collection

        def read_then_add(*args: Any, **kwargs: Any) -> Collection | None:
            collection = get_collection(*args, **kwargs)
            db_collection_handler.add_roms_to_collection(
                with_editor.id, [rom.id], visibility=UNRESTRICTED
            )
            return collection

        mocker.patch.object(
            db_collection_handler, "get_collection", side_effect=read_then_add
        )

        response = client.put(
            f"/api/collections/{with_editor.id}",
            data={"name": "Renamed"},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["rom_ids"] == [rom.id]
        payload = {
            "collection_id": with_editor.id,
            "rom_ids_added": [],
            "rom_ids_removed": [],
        }
        assert _emitted(emit) == {admin_user.id: payload, viewer_user.id: payload}
        events = [e for e in recorded_events() if e.action == "collection.edit"]
        assert events[0].data == {"changed": ["name"], "added": 0, "removed": 0}

    def test_invalid_rom_ids_are_still_refused(
        self, client: TestClient, access_token: str, game_night: Collection
    ):
        response = client.put(
            f"/api/collections/{game_night.id}",
            data={"rom_ids": "not json"},
            headers=_auth(access_token),
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


class TestCollectionVersion:
    def test_new_collection_starts_at_version_one(
        self, client: TestClient, access_token: str
    ):
        created = client.post(
            "/api/collections",
            data={"name": "Fresh"},
            headers=_auth(access_token),
        )

        assert created.status_code == status.HTTP_200_OK
        assert created.json()["version"] == 1
        assert created.headers["ETag"] == '"1"'

        fetched = client.get(
            f"/api/collections/{created.json()['id']}", headers=_auth(access_token)
        )
        assert fetched.json()["version"] == 1
        assert fetched.headers["ETag"] == '"1"'

    @pytest.mark.parametrize("if_match", ['"1"', 'W/"1"', "1", ' "1" '])
    def test_matching_if_match_bumps_the_version(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        if_match: str,
    ):
        response = client.put(
            f"/api/collections/{game_night.id}",
            data={"name": "Renamed"},
            headers={**_auth(access_token), "If-Match": if_match},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["version"] == 2
        assert response.headers["ETag"] == '"2"'
        assert _version(game_night.id) == 2

    @pytest.mark.parametrize("if_match", [None, "*", ""])
    def test_no_precondition_still_bumps_the_version(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        if_match: str | None,
    ):
        headers = _auth(access_token)
        if if_match is not None:
            headers["If-Match"] = if_match

        response = client.put(
            f"/api/collections/{game_night.id}",
            data={"name": "Renamed"},
            headers=headers,
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.headers["ETag"] == '"2"'
        assert _version(game_night.id) == 2

    @pytest.mark.parametrize(
        "if_match", ['"99"', '"0"', "-1", "abc", 'W/"x"', '"1", "2"']
    )
    @pytest.mark.parametrize(
        "query,files",
        [
            ({}, None),
            ({"remove_cover": True}, None),
            ({}, {"artwork": ("cover.png", b"img", "image/png")}),
        ],
    )
    def test_stale_or_malformed_if_match_changes_nothing(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        rom: Rom,
        emit: AsyncMock,
        cover_writes: list[AsyncMock],
        if_match: str,
        query: dict[str, Any],
        files: dict[str, Any] | None,
    ):
        response = client.put(
            f"/api/collections/{with_editor.id}",
            params=query,
            data={
                "name": "Renamed",
                "url_cover": "https://example.com/c.png",
                "rom_ids": f"[{rom.id}]",
            },
            files=files,
            headers={**_auth(access_token), "If-Match": if_match},
        )

        assert response.status_code == status.HTTP_412_PRECONDITION_FAILED
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None
        assert (refreshed.name, refreshed.rom_ids, refreshed.version) == (
            "Game Night",
            [],
            with_editor.version,
        )
        assert all(not write.called for write in cover_writes)
        assert [e for e in recorded_events() if e.action == "collection.edit"] == []
        assert _emitted(emit) == {}

    def test_editors_change_with_matching_if_match_bumps_the_version(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        viewer_user: User,
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers={**_auth(access_token), "If-Match": '"1"'},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.headers["ETag"] == '"2"'
        assert _version(game_night.id) == 2

    def test_unchanged_editors_keep_the_version(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
    ):
        version = _version(with_editor.id)

        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [viewer_user.id]},
            headers={**_auth(access_token), "If-Match": f'"{version}"'},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.headers["ETag"] == f'"{version}"'
        assert _version(with_editor.id) == version

    @pytest.mark.parametrize("change", [True, False])
    def test_stale_editors_change_is_refused(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
        emit: AsyncMock,
        change: bool,
    ):
        version = _version(with_editor.id)

        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [] if change else [viewer_user.id]},
            headers={**_auth(access_token), "If-Match": f'"{version + 1}"'},
        )

        assert response.status_code == status.HTTP_412_PRECONDITION_FAILED
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None
        assert (refreshed.editor_ids, refreshed.version) == ([viewer_user.id], version)
        assert _emitted(emit) == {}

    def test_visibility_change_with_matching_if_match_bumps_the_version(
        self, client: TestClient, access_token: str, game_night: Collection
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/visibility",
            json={"is_public": True},
            headers={**_auth(access_token), "If-Match": '"1"'},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["is_public"] is True
        assert response.headers["ETag"] == '"2"'

    def test_unchanged_visibility_keeps_the_version(
        self, client: TestClient, access_token: str, game_night: Collection
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/visibility",
            json={"is_public": False},
            headers={**_auth(access_token), "If-Match": '"1"'},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.headers["ETag"] == '"1"'
        assert _version(game_night.id) == 1

    @pytest.mark.parametrize("is_public", [True, False])
    def test_stale_visibility_change_is_refused(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        emit: AsyncMock,
        is_public: bool,
    ):
        response = client.put(
            f"/api/collections/{game_night.id}/visibility",
            json={"is_public": is_public},
            headers={**_auth(access_token), "If-Match": '"7"'},
        )

        assert response.status_code == status.HTTP_412_PRECONDITION_FAILED
        refreshed = db_collection_handler.get_collection(
            game_night.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None
        assert (refreshed.is_public, refreshed.version) == (False, 1)
        assert _emitted(emit) == {}

    def test_rom_adds_and_removes_keep_the_version(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        version = _version(with_editor.id)

        added = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )
        removed = client.request(
            "DELETE",
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )

        assert added.status_code == status.HTTP_200_OK
        assert removed.status_code == status.HTTP_200_OK
        assert _version(with_editor.id) == version

    def test_settings_save_after_a_live_add_keeps_the_rom(
        self,
        client: TestClient,
        access_token: str,
        viewer_access_token: str,
        with_editor: Collection,
        rom: Rom,
    ):
        loaded = client.get(
            f"/api/collections/{with_editor.id}", headers=_auth(access_token)
        )
        client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )

        response = client.put(
            f"/api/collections/{with_editor.id}",
            data={"description": "Bring snacks"},
            headers={**_auth(access_token), "If-Match": loaded.headers["ETag"]},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["rom_ids"] == [rom.id]
        assert response.json()["description"] == "Bring snacks"


def _bump_after_read(mocker: MockerFixture, collection_id: int) -> None:
    """Let another writer move the collection on right after the route reads it."""
    get_collection = db_collection_handler.get_collection

    def read_then_bump(*args: Any, **kwargs: Any) -> Collection | None:
        collection = get_collection(*args, **kwargs)
        if collection is not None:
            _set_version(collection_id, collection.version + 1)
        return collection

    mocker.patch.object(
        db_collection_handler, "get_collection", side_effect=read_then_bump
    )


class TestVersionCompareAndSwap:
    def test_update_raced_by_another_writer_is_refused(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        rom: Rom,
        emit: AsyncMock,
        mocker: MockerFixture,
    ):
        _bump_after_read(mocker, game_night.id)

        response = client.put(
            f"/api/collections/{game_night.id}",
            data={"name": "Renamed", "rom_ids": f"[{rom.id}]"},
            headers={**_auth(access_token), "If-Match": '"1"'},
        )

        assert response.status_code == status.HTTP_412_PRECONDITION_FAILED
        mocker.stopall()
        refreshed = db_collection_handler.get_collection(
            game_night.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None
        assert (refreshed.name, refreshed.rom_ids) == ("Game Night", [])
        assert _emitted(emit) == {}

    def test_editors_change_raced_by_another_writer_is_refused(
        self,
        client: TestClient,
        access_token: str,
        with_editor: Collection,
        viewer_user: User,
        editor_user: User,
        mocker: MockerFixture,
    ):
        version = _version(with_editor.id)
        _bump_after_read(mocker, with_editor.id)

        response = client.put(
            f"/api/collections/{with_editor.id}/editors",
            json={"user_ids": [editor_user.id]},
            headers={**_auth(access_token), "If-Match": f'"{version}"'},
        )

        assert response.status_code == status.HTTP_412_PRECONDITION_FAILED
        mocker.stopall()
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.editor_ids == [viewer_user.id]

    def test_visibility_change_raced_by_another_writer_is_refused(
        self,
        client: TestClient,
        access_token: str,
        game_night: Collection,
        mocker: MockerFixture,
    ):
        _bump_after_read(mocker, game_night.id)

        response = client.put(
            f"/api/collections/{game_night.id}/visibility",
            json={"is_public": True},
            headers={**_auth(access_token), "If-Match": '"1"'},
        )

        assert response.status_code == status.HTTP_412_PRECONDITION_FAILED
        mocker.stopall()
        refreshed = db_collection_handler.get_collection(
            game_night.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None and refreshed.is_public is False

    def test_handler_checks_the_version_before_touching_members(
        self, game_night: Collection, rom: Rom
    ):
        db_collection_handler.add_roms_to_collection(
            game_night.id, [rom.id], visibility=UNRESTRICTED
        )

        with pytest.raises(HTTPException) as refused:
            db_collection_handler.update_collection(
                game_night.id,
                {"name": "Renamed"},
                [],
                visibility=UNRESTRICTED,
                expected_version=5,
            )

        assert refused.value.status_code == status.HTTP_412_PRECONDITION_FAILED
        assert _rom_ids(game_night.id) == [rom.id]
        assert _version(game_night.id) == 1

    def test_handler_checks_the_version_before_touching_editors(
        self, with_editor: Collection, viewer_user: User
    ):
        version = _version(with_editor.id)

        with pytest.raises(HTTPException) as refused:
            db_collection_handler.set_collection_editors(
                with_editor.id,
                [],
                visibility=UNRESTRICTED,
                expected_version=version + 1,
            )

        assert refused.value.status_code == status.HTTP_412_PRECONDITION_FAILED
        refreshed = db_collection_handler.get_collection(
            with_editor.id, visibility=UNRESTRICTED
        )
        assert refreshed is not None
        assert (refreshed.editor_ids, refreshed.version) == ([viewer_user.id], version)


def _race_membership(
    mocker: MockerFixture, collection_id: int, *, add: list[int], remove: list[int]
) -> None:
    """Let another editor change the ROMs right after the route reads the collection."""
    get_collection = db_collection_handler.get_collection

    def read_then_change(*args: Any, **kwargs: Any) -> Collection | None:
        collection = get_collection(*args, **kwargs)
        db_collection_handler.add_roms_to_collection(
            collection_id, add, visibility=UNRESTRICTED
        )
        db_collection_handler.remove_roms_from_collection(
            collection_id, remove, visibility=UNRESTRICTED
        )
        return collection

    mocker.patch.object(
        db_collection_handler, "get_collection", side_effect=read_then_change
    )


class TestRomsDiffAttribution:
    def test_add_credits_only_the_requested_roms(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        admin_user: User,
        rom: Rom,
        second_rom: Rom,
        emit: AsyncMock,
        mocker: MockerFixture,
    ):
        _race_membership(mocker, with_editor.id, add=[second_rom.id], remove=[])

        response = client.post(
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert sorted(response.json()["rom_ids"]) == sorted([rom.id, second_rom.id])
        assert _emitted(emit)[admin_user.id]["rom_ids_added"] == [rom.id]
        events = [e for e in recorded_events() if e.action == "collection.add_roms"]
        assert events[0].data == {"count": 1, "rom_ids": [rom.id]}

    def test_remove_credits_only_the_requested_roms(
        self,
        client: TestClient,
        viewer_access_token: str,
        with_editor: Collection,
        admin_user: User,
        rom: Rom,
        second_rom: Rom,
        emit: AsyncMock,
        mocker: MockerFixture,
    ):
        db_collection_handler.add_roms_to_collection(
            with_editor.id, [rom.id, second_rom.id], visibility=UNRESTRICTED
        )
        _race_membership(mocker, with_editor.id, add=[], remove=[second_rom.id])

        response = client.request(
            "DELETE",
            f"/api/collections/{with_editor.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=_auth(viewer_access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["rom_ids"] == []
        assert _emitted(emit)[admin_user.id]["rom_ids_removed"] == [rom.id]
        events = [e for e in recorded_events() if e.action == "collection.remove_roms"]
        assert events[0].data == {"count": 1, "rom_ids": [rom.id]}
