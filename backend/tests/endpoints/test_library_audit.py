from unittest.mock import patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.audit_events import recorded_events
from tests.auth_helpers import bearer

from config.config_manager import config_manager as cm
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_collection_handler,
    db_rom_handler,
)
from handler.filesystem import fs_firmware_handler, fs_resource_handler
from models.collection import Collection
from models.firmware import Firmware
from models.platform import Platform
from models.rom import Rom
from models.user import User


def _collection(user: User, *, favorite: bool = False) -> Collection:
    return db_collection_handler.add_collection(
        Collection(
            name="Favorites" if favorite else "Shelf",
            description="",
            is_public=False,
            is_favorite=favorite,
            user_id=user.id,
        ),
        visibility=UNRESTRICTED,
    )


class TestRomUpdate:
    def test_an_edit_records_what_changed(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers=bearer(access_token),
            data={"name": "Metroid"},
        )

        assert response.status_code == status.HTTP_200_OK
        [event] = recorded_events()
        assert event.action == "rom.edit"
        assert event.target_name == "Metroid"
        assert event.data["changed"] == ["name", "locks"]
        assert event.data["name"] == {"from": "test_rom", "to": "Metroid"}

    def test_a_new_provider_id_is_a_manual_match(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        client.put(
            f"/api/roms/{rom.id}",
            headers=bearer(access_token),
            data={"sgdb_id": "4242"},
        )

        [event] = recorded_events()
        assert event.action == "rom.match"
        assert event.data["providers"] == {"sgdb_id": 4242}

    def test_saving_without_changes_records_nothing(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        client.put(
            f"/api/roms/{rom.id}",
            headers=bearer(access_token),
            data={"name": "test_rom"},
        )

        assert recorded_events() == []

    def test_an_unmatch_records_the_ids_it_dropped(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        db_rom_handler.update_rom(rom.id, {"sgdb_id": 4242})

        client.put(
            f"/api/roms/{rom.id}",
            params={"unmatch_metadata": True},
            headers=bearer(access_token),
        )

        [event] = recorded_events()
        assert event.action == "rom.unmatch"
        assert event.data["providers"] == {"sgdb_id": 4242}


def test_a_deleted_rom_keeps_its_name(client: TestClient, access_token: str, rom: Rom):
    response = client.post(
        "/api/roms/delete",
        headers=bearer(access_token),
        json={"roms": [rom.id]},
    )

    assert response.status_code == status.HTTP_200_OK
    [event] = recorded_events()
    assert event.action == "rom.delete"
    assert (event.target_id, event.target_name) == (str(rom.id), "test_rom")
    assert event.data["deleted_from_fs"] is False


def test_a_rom_whose_resources_stay_behind_is_still_deleted(
    client: TestClient, access_token: str, rom: Rom, mocker
):
    mocker.patch.object(
        fs_resource_handler, "remove_directory", side_effect=PermissionError("busy")
    )

    response = client.post(
        "/api/roms/delete",
        headers=bearer(access_token),
        json={"roms": [rom.id]},
    )

    assert response.json()["failed_ids"] == [rom.id]
    [event] = recorded_events()
    assert event.action == "rom.delete"


def test_a_firmware_file_left_on_disk_is_not_deleted_from_it(
    client: TestClient, access_token: str, firmware: Firmware, mocker
):
    mocker.patch.object(
        fs_firmware_handler, "remove_file", side_effect=PermissionError("read-only")
    )

    client.post(
        "/api/firmware/delete",
        headers=bearer(access_token),
        json={"firmware": [firmware.id], "delete_from_fs": [firmware.id]},
    )

    [event] = recorded_events()
    assert event.action == "firmware.delete"
    assert event.data["deleted_from_fs"] is False


def test_a_platform_rename_is_an_edit(
    client: TestClient, access_token: str, platform: Platform
):
    client.put(
        f"/api/platforms/{platform.id}",
        headers=bearer(access_token),
        json={"custom_name": "Famicom"},
    )

    [event] = recorded_events()
    assert event.action == "platform.edit"
    assert event.target_name == "Famicom"
    assert event.data["changed"] == ["custom_name"]


def test_a_config_change_names_its_setting(client: TestClient, access_token: str):
    with patch.object(cm, "add_exclusion"):
        client.post(
            "/api/config/exclude",
            headers=bearer(access_token),
            json={
                "exclusion_type": "EXCLUDED_SINGLE_FILES",
                "exclusion_value": "README.txt",
            },
        )

    [event] = recorded_events()
    assert event.action == "config.update"
    assert event.data == {
        "setting": "exclusion",
        "op": "add",
        "type": "EXCLUDED_SINGLE_FILES",
        "value": "README.txt",
    }


class TestRomLocks:
    def test_a_platform_lock_records_its_fields_and_count(
        self, client: TestClient, access_token: str, platform: Platform, rom: Rom
    ):
        client.post(
            "/api/roms/locks",
            headers=bearer(access_token),
            json={
                "platform_id": platform.id,
                "fields": ["url_screenshots", "name"],
                "locked": True,
            },
        )

        [event] = recorded_events()
        assert event.action == "rom.lock"
        assert event.target_type == "platform"
        assert event.target_id == str(platform.id)
        assert event.data == {
            "count": 1,
            "locked": True,
            "fields": ["name", "url_screenshots"],
        }

    def test_an_unlock_that_covers_no_rom_records_nothing(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        client.post(
            "/api/roms/locks",
            headers=bearer(access_token),
            json={"rom_ids": [rom.id + 1000], "fields": ["name"], "locked": False},
        )

        assert recorded_events() == []


class TestCollections:
    def test_creating_one_is_recorded(self, client: TestClient, access_token: str):
        client.post(
            "/api/collections",
            data={"name": "Shelf"},
            headers=bearer(access_token),
        )

        [event] = recorded_events()
        assert event.action == "collection.create"
        assert event.target_name == "Shelf"

    def test_adding_roms_counts_them(
        self, client: TestClient, access_token: str, admin_user: User, rom: Rom
    ):
        collection = _collection(admin_user)

        client.post(
            f"/api/collections/{collection.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=bearer(access_token),
        )

        [event] = recorded_events()
        assert event.action == "collection.add_roms"
        assert event.data == {"count": 1, "rom_ids": [rom.id]}

    @pytest.mark.parametrize("method", ["post", "delete"])
    def test_games_that_change_nothing_are_not_recorded(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        rom: Rom,
        method: str,
    ):
        collection = _collection(admin_user)
        if method == "post":
            db_collection_handler.add_roms_to_collection(
                collection.id, [rom.id], visibility=UNRESTRICTED
            )

        client.request(
            method.upper(),
            f"/api/collections/{collection.id}/roms",
            json={"rom_ids": [rom.id] if method == "post" else [999999]},
            headers=bearer(access_token),
        )

        assert recorded_events() == []

    @pytest.mark.parametrize("method", ["post", "delete"])
    def test_a_favourite_toggle_is_not(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        rom: Rom,
        method: str,
    ):
        favorites = _collection(admin_user, favorite=True)

        client.request(
            method.upper(),
            f"/api/collections/{favorites.id}/roms",
            json={"rom_ids": [rom.id]},
            headers=bearer(access_token),
        )

        assert recorded_events() == []
