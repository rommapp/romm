from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from sqlalchemy import update
from tests.audit_events import recorded_events
from tests.factories import make_device_token

from endpoints.collections import COLLECTION_EDITORS_MAX, COLLECTION_UPDATED_EVENT
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_collection_handler, db_user_handler
from handler.database.base_handler import sync_session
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
