import os
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone, tzinfo
from io import BytesIO
from pathlib import Path
from typing import Self
from unittest import mock

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import update
from tests.auth_helpers import hide
from tests.factories import make_device_token, make_save, make_screenshot, make_state

from config import OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS
from handler.asset_store import reserve_version_name
from handler.auth.base_handler import oauth_handler
from handler.auth.constants import Scope
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_deleted_asset_handler,
    db_device_handler,
    db_device_save_sync_handler,
    db_save_handler,
    db_screenshot_handler,
    db_sync_session_handler,
)
from handler.database.base_handler import sync_session
from handler.sync.comparison import compare_save_state
from models.assets import (
    ASSET_LABEL_MAX_LENGTH,
    ASSET_LABELS_MAX,
    EMULATOR_MAX_LENGTH,
    Save,
    Screenshot,
)
from models.device import Device
from models.device_save_sync import DeviceSaveSync
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom
from models.user import User
from utils import uploads
from utils.datetime import to_utc
from utils.uploads import DATETIME_TAG_PATTERN, apply_datetime_tag
from utils.validation import MAX_ROM_IDS_PER_QUERY


@pytest.fixture
def device(admin_user: User) -> Device:
    return db_device_handler.add_device(
        Device(
            id="test-sync-device",
            user_id=admin_user.id,
            name="Sync Test Device",
        )
    )


@pytest.fixture
def token_without_device_scopes(admin_user: User) -> str:
    scopes = [
        s
        for s in admin_user.oauth_scopes
        if s not in (Scope.DEVICES_READ, Scope.DEVICES_WRITE)
    ]
    return oauth_handler.create_access_token(
        data={
            "sub": admin_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(scopes),
        },
        expires_delta=timedelta(seconds=OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS),
    )


class TestSaveSyncEndpoints:
    def test_get_saves_without_device_id(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        response = client.get(
            "/api/saves",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 1
        assert data[0]["id"] == save.id
        assert data[0]["device_syncs"] == []

    def test_get_saves_with_device_id_no_sync(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        response = client.get(
            f"/api/saves?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 1
        assert len(data[0]["device_syncs"]) == 1
        assert data[0]["device_syncs"][0]["device_id"] == device.id
        assert data[0]["device_syncs"][0]["is_untracked"] is False
        assert data[0]["device_syncs"][0]["is_current"] is False

    def test_get_saves_with_device_id_synced(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        db_device_save_sync_handler.upsert_sync(device_id=device.id, save_id=save.id)

        response = client.get(
            f"/api/saves?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data[0]["device_syncs"]) == 1
        assert data[0]["device_syncs"][0]["is_untracked"] is False
        assert data[0]["device_syncs"][0]["is_current"] is True

    def test_get_saves_lists_all_device_syncs(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        save: Save,
        device: Device,
    ) -> None:
        creator = db_device_handler.add_device(
            Device(id="creator-device", user_id=admin_user.id, name="Creator Device")
        )
        # Creator synced at save creation: stays current. Caller is stale.
        db_device_save_sync_handler.upsert_sync(
            device_id=creator.id, save_id=save.id, synced_at=save.updated_at
        )
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id,
            save_id=save.id,
            synced_at=save.updated_at - timedelta(days=1),
        )

        response = client.get(
            f"/api/saves?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        syncs = data[0]["device_syncs"]
        assert len(syncs) == 2

        # Caller's own entry is emitted first for old-client compatibility.
        assert syncs[0]["device_id"] == device.id
        assert syncs[0]["is_current"] is False

        by_id = {s["device_id"]: s for s in syncs}
        assert by_id[creator.id]["device_name"] == "Creator Device"
        assert by_id[creator.id]["is_current"] is True

    def test_get_saves_without_device_id_omits_device_syncs(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        save: Save,
        device: Device,
    ) -> None:
        creator = db_device_handler.add_device(
            Device(id="creator-device", user_id=admin_user.id, name="Creator Device")
        )
        db_device_save_sync_handler.upsert_sync(
            device_id=creator.id, save_id=save.id, synced_at=save.updated_at
        )
        db_device_save_sync_handler.upsert_sync(device_id=device.id, save_id=save.id)

        response = client.get(
            "/api/saves",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        # Device attribution is only returned to a device-scoped caller, so a
        # request without device_id omits device_syncs even when syncs exist.
        assert data[0]["device_syncs"] == []

    def test_get_single_save_lists_all_device_syncs(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        save: Save,
        device: Device,
    ) -> None:
        creator = db_device_handler.add_device(
            Device(id="creator-device", user_id=admin_user.id, name="Creator Device")
        )
        db_device_save_sync_handler.upsert_sync(
            device_id=creator.id, save_id=save.id, synced_at=save.updated_at
        )

        response = client.get(
            f"/api/saves/{save.id}?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        syncs = data["device_syncs"]
        # Caller (no sync row yet) plus the creator device.
        assert {s["device_id"] for s in syncs} == {device.id, creator.id}
        assert syncs[0]["device_id"] == device.id
        by_id = {s["device_id"]: s for s in syncs}
        assert by_id[creator.id]["is_current"] is True
        assert by_id[device.id]["is_current"] is False

    def test_device_syncs_surface_per_device_is_untracked(
        self,
        client: TestClient,
        access_token: str,
        admin_user: User,
        save: Save,
        device: Device,
    ) -> None:
        other = db_device_handler.add_device(
            Device(id="untracked-other", user_id=admin_user.id, name="Other")
        )
        db_device_save_sync_handler.upsert_sync(device_id=device.id, save_id=save.id)
        db_device_save_sync_handler.set_untracked(
            device_id=other.id, save_id=save.id, untracked=True
        )

        response = client.get(
            f"/api/saves/{save.id}?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        by_id = {s["device_id"]: s for s in response.json()["device_syncs"]}
        # Each device carries its own tracking flag.
        assert by_id[device.id]["is_untracked"] is False
        assert by_id[other.id]["is_untracked"] is True

    def test_get_single_save_with_device_id(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        response = client.get(
            f"/api/saves/{save.id}?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["id"] == save.id
        assert len(data["device_syncs"]) == 1
        assert data["device_syncs"][0]["is_untracked"] is False

    def test_track_save(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        db_device_save_sync_handler.set_untracked(
            device_id=device.id, save_id=save.id, untracked=True
        )

        response = client.post(
            f"/api/saves/{save.id}/track",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data["device_syncs"]) == 1
        assert data["device_syncs"][0]["is_untracked"] is False

    def test_untrack_save(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        response = client.post(
            f"/api/saves/{save.id}/untrack",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data["device_syncs"]) == 1
        assert data["device_syncs"][0]["is_untracked"] is True

    def test_track_save_not_found(
        self, client: TestClient, access_token: str, device: Device
    ) -> None:
        response = client.post(
            "/api/saves/99999/track",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_track_save_device_not_found(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        response = client.post(
            f"/api/saves/{save.id}/track",
            json={"device_id": "nonexistent-device"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_get_saves_with_invalid_device_id_returns_404(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        response = client.get(
            "/api/saves?device_id=nonexistent-device",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "nonexistent-device" in response.json()["detail"]

    def test_get_saves_with_device_id_no_saves(
        self, client: TestClient, access_token: str, device: Device
    ) -> None:
        """Test empty save_ids path in get_syncs_for_device_and_saves."""
        response = client.get(
            f"/api/saves?device_id={device.id}&rom_id=99999",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    def test_untrack_save_never_synced_creates_untracked_record(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        """Untracking a save that was never synced creates a new untracked record."""
        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync is None

        response = client.post(
            f"/api/saves/{save.id}/untrack",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data["device_syncs"]) == 1
        assert data["device_syncs"][0]["is_untracked"] is True

        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync is not None
        assert sync.is_untracked is True

    def test_track_save_never_synced_is_noop(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        """Tracking a save that was never synced doesn't create a DB record.

        The response still includes a synthetic sync entry (is_untracked=False)
        but no actual record is created in the database.
        """
        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync is None

        response = client.post(
            f"/api/saves/{save.id}/track",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data["device_syncs"]) == 1
        assert data["device_syncs"][0]["is_untracked"] is False

        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync is None

    def test_get_single_save_with_invalid_device_id_returns_404(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        response = client.get(
            f"/api/saves/{save.id}?device_id=nonexistent-device",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "nonexistent-device" in response.json()["detail"]


class TestSaveDeviceTokenBinding:
    @pytest.fixture
    def other_device(self, admin_user: User) -> Device:
        return db_device_handler.add_device(
            Device(id="other-save-dev", user_id=admin_user.id)
        )

    @pytest.fixture
    def bound_headers(self, admin_user: User, device: Device) -> dict[str, str]:
        _, raw_token = make_device_token(
            admin_user, device.id, scopes="assets.read devices.read devices.write"
        )
        return {"Authorization": f"Bearer {raw_token}"}

    def test_reads_saves_as_its_own_device(
        self,
        client: TestClient,
        bound_headers: dict[str, str],
        save: Save,
        device: Device,
    ) -> None:
        response = client.get(
            f"/api/saves?device_id={device.id}", headers=bound_headers
        )

        assert response.status_code == status.HTTP_200_OK

    def test_cannot_read_saves_as_another_device(
        self,
        client: TestClient,
        bound_headers: dict[str, str],
        save: Save,
        other_device: Device,
    ) -> None:
        response = client.get(
            f"/api/saves?device_id={other_device.id}", headers=bound_headers
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_cannot_untrack_for_another_device(
        self,
        client: TestClient,
        bound_headers: dict[str, str],
        save: Save,
        other_device: Device,
    ) -> None:
        response = client.post(
            f"/api/saves/{save.id}/untrack",
            json={"device_id": other_device.id},
            headers=bound_headers,
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert (
            db_device_save_sync_handler.get_sync(
                device_id=other_device.id, save_id=save.id
            )
            is None
        )

    @pytest.mark.parametrize("owner", ["own", "other"])
    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_counts_only_its_own_devices_session(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        admin_user: User,
        bound_headers: dict[str, str],
        save: Save,
        device: Device,
        other_device: Device,
        tmp_path: Path,
        owner: str,
    ) -> None:
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save file content")
        mock_validate_path.return_value = test_file
        session_device = device if owner == "own" else other_device
        sync_session = db_sync_session_handler.create_session(
            session_device.id, admin_user.id
        )

        response = client.get(
            f"/api/saves/{save.id}/content?session_id={sync_session.id}",
            headers=bound_headers,
        )

        assert response.status_code == status.HTTP_200_OK
        stored = db_sync_session_handler.get_session(sync_session.id, admin_user.id)
        assert stored is not None
        assert stored.operations_completed == (1 if owner == "own" else 0)


class TestSaveUploadWithSync:
    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_save_without_device_id(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        mock_save = Save(
            file_name="test.sav",
            file_name_no_tags="test",
            file_name_no_ext="test",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"test save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}",
            files={"saveFile": ("test.sav", file_content, "application/octet-stream")},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["device_syncs"] == []
        assert data["origin_device_id"] is None

    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_reupload_under_another_emulator_keeps_both_saves(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        """A same-named upload for another core is a separate save in that
        core's folder, so the first core's save is left untouched."""
        existing = make_save(
            rom,
            admin_user,
            "test.sav",
            file_path=f"{platform.slug}/saves/old_emu",
            file_size_bytes=100,
            content_hash="0" * 32,
            emulator="old_emu",
        )

        new_path = f"{platform.slug}/saves/new_emu"
        mock_scan.return_value = Save(
            file_name="test.sav",
            file_name_no_tags="test",
            file_name_no_ext="test",
            file_extension="sav",
            file_path=new_path,
            file_size_bytes=200,
            content_hash="f" * 32,
            rom_id=rom.id,
            user_id=admin_user.id,
        )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&emulator=new_emu",
            files={
                "saveFile": (
                    "test.sav",
                    BytesIO(b"new save data"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["id"] != existing.id
        assert response.json()["emulator"] == "new_emu"
        assert response.json()["file_path"] == new_path

        kept = db_save_handler.get_save(user_id=admin_user.id, id=existing.id)
        assert kept is not None
        assert kept.emulator == "old_emu"
        assert kept.file_path == f"{platform.slug}/saves/old_emu"
        assert kept.content_hash == "0" * 32
        mock_remove.assert_not_awaited()

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_save_with_device_id(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        mock_save = Save(
            file_name="test.sav",
            file_name_no_tags="test",
            file_name_no_ext="test",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"test save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={"saveFile": ("test.sav", file_content, "application/octet-stream")},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data["device_syncs"]) == 1
        assert data["device_syncs"][0]["device_id"] == device.id
        assert data["device_syncs"][0]["is_untracked"] is False
        # The creating device is recorded as the save's origin. Its name is
        # resolvable from device_syncs (or /api/devices), so it is not repeated.
        assert data["origin_device_id"] == device.id
        origin_sync = next(
            s for s in data["device_syncs"] if s["device_id"] == device.id
        )
        assert origin_sync["device_name"] == device.name

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_origin_device_persists_for_other_caller(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        mock_scan.return_value = Save(
            file_name="origin.sav",
            file_name_no_tags="origin",
            file_name_no_ext="origin",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
        )

        # Device A creates the save.
        created = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={"saveFile": ("origin.sav", BytesIO(b"data"), "application/octet")},
            headers={"Authorization": f"Bearer {access_token}"},
        ).json()
        save_id = created["id"]

        # Device B later syncs the current version (download path) and so is also
        # "current", but it did not create the save.
        other = db_device_handler.add_device(
            Device(id="downloader-device", user_id=admin_user.id, name="Downloader")
        )
        db_device_save_sync_handler.upsert_sync(
            device_id=other.id, save_id=save_id, synced_at=None
        )

        response = client.get(
            f"/api/saves/{save_id}?device_id={other.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        by_id = {s["device_id"]: s for s in data["device_syncs"]}
        # Both devices read as current, but origin still points at the creator.
        assert by_id[device.id]["is_current"] is True
        assert by_id[other.id]["is_current"] is True
        assert data["origin_device_id"] == device.id
        assert by_id[device.id]["device_name"] == device.name

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_origin_device_unchanged_on_update(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        def scanned() -> Save:
            return Save(
                file_name="origin.sav",
                file_name_no_tags="origin",
                file_name_no_ext="origin",
                file_extension="sav",
                file_path=f"{platform.slug}/saves",
                file_size_bytes=100,
                rom_id=rom.id,
                user_id=admin_user.id,
            )

        # Device A creates the save.
        mock_scan.return_value = scanned()
        created = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={"saveFile": ("origin.sav", BytesIO(b"v1"), "application/octet")},
            headers={"Authorization": f"Bearer {access_token}"},
        ).json()
        assert created["origin_device_id"] == device.id

        other = db_device_handler.add_device(
            Device(id="updater-device", user_id=admin_user.id, name="Updater")
        )

        # A second upload of the same save by another device updates content but
        # must not reassign origin away from the creator.
        mock_scan.return_value = scanned()
        updated = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={other.id}&overwrite=true",
            files={"saveFile": ("origin.sav", BytesIO(b"v2"), "application/octet")},
            headers={"Authorization": f"Bearer {access_token}"},
        ).json()
        assert updated["id"] == created["id"]
        assert updated["origin_device_id"] == device.id

        # And an update with no device at all leaves origin intact.
        mock_scan.return_value = scanned()
        no_device = client.post(
            f"/api/saves?rom_id={rom.id}&overwrite=true",
            files={"saveFile": ("origin.sav", BytesIO(b"v3"), "application/octet")},
            headers={"Authorization": f"Bearer {access_token}"},
        ).json()
        assert no_device["origin_device_id"] == device.id

    def test_upload_save_with_invalid_device_id_returns_404(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ) -> None:
        file_content = BytesIO(b"test save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id=nonexistent-device",
            files={"saveFile": ("test.sav", file_content, "application/octet-stream")},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "nonexistent-device" in response.json()["detail"]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_save_with_slot(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        mock_save = Save(
            file_name="slot1.sav",
            file_name_no_tags="slot1",
            file_name_no_ext="slot1",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="Slot 1",
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"test save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=Slot%201",
            files={"saveFile": ("slot1.sav", file_content, "application/octet-stream")},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["slot"] == "Slot 1"


class TestSaveConflictDetection:
    @pytest.fixture
    def device_b(self, admin_user: User) -> Device:
        return db_device_handler.add_device(
            Device(
                id="test-sync-device-b",
                user_id=admin_user.id,
                name="Device B",
            )
        )

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_first_upload_from_device_no_sync_exists(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        save: Save,
        device: Device,
    ) -> None:
        """Scenario 1: First upload from device (no sync record exists) should succeed."""
        mock_scan.return_value = save

        file_content = BytesIO(b"save data from device")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={
                "saveFile": (save.file_name, file_content, "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data["device_syncs"]) == 1
        assert data["device_syncs"][0]["device_id"] == device.id

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_sync_equals_updated_at_no_conflict(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        save: Save,
        device: Device,
    ) -> None:
        """Scenario 2: Device sync timestamp equals save.updated_at should succeed."""
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id, save_id=save.id, synced_at=save.updated_at
        )

        mock_scan.return_value = save

        file_content = BytesIO(b"updated save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={
                "saveFile": (save.file_name, file_content, "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_without_device_id_always_succeeds(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        save: Save,
    ) -> None:
        """Scenario 3: Upload without device_id bypasses conflict detection."""
        mock_scan.return_value = save

        file_content = BytesIO(b"updated from web ui")
        response = client.post(
            f"/api/saves?rom_id={rom.id}",
            files={
                "saveFile": (save.file_name, file_content, "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["device_syncs"] == []

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_new_save_with_device_id_succeeds(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        """Scenario 4: Creating a new save with device_id always succeeds."""
        new_save = Save(
            file_name="brand_new_save.sav",
            file_name_no_tags="brand_new_save",
            file_name_no_ext="brand_new_save",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
        )
        mock_scan.return_value = new_save

        file_content = BytesIO(b"brand new save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={
                "saveFile": (
                    "brand_new_save.sav",
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data["device_syncs"]) == 1

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_device_b_downloads_then_uploads_no_conflict(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        save: Save,
        device: Device,
        device_b: Device,
    ) -> None:
        """Scenario 5: Device A uploads, Device B downloads (syncs), Device B uploads.

        Device B should succeed because it has the latest sync timestamp.
        """

        db_device_save_sync_handler.upsert_sync(
            device_id=device.id, save_id=save.id, synced_at=save.updated_at
        )

        db_device_save_sync_handler.upsert_sync(
            device_id=device_b.id, save_id=save.id, synced_at=save.updated_at
        )

        mock_scan.return_value = save

        file_content = BytesIO(b"save from device b after download")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device_b.id}",
            files={
                "saveFile": (save.file_name, file_content, "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["device_syncs"][0]["device_id"] == device_b.id

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_device_b_uploads_without_download_conflict(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        archival_save: Save,
        device: Device,
        device_b: Device,
    ) -> None:
        """Scenario 6: Device A uploads, Device B uploads without downloading first.

        Device B has an old sync from before Device A's upload, so conflict.
        Slot-less uploads negotiate against the null-slot (archival) row.
        """
        from datetime import datetime, timedelta, timezone, tzinfo

        old_sync_time = datetime.now(timezone.utc) - timedelta(hours=2)
        db_device_save_sync_handler.upsert_sync(
            device_id=device_b.id, save_id=archival_save.id, synced_at=old_sync_time
        )

        db_device_save_sync_handler.upsert_sync(
            device_id=device.id,
            save_id=archival_save.id,
            synced_at=archival_save.updated_at,
        )

        mock_scan.return_value = archival_save

        file_content = BytesIO(b"stale save from device b")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device_b.id}",
            files={
                "saveFile": (
                    archival_save.file_name,
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_409_CONFLICT
        data = response.json()
        assert "since your last sync" in data["detail"]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_web_ui_uploads_then_device_with_old_sync_conflict(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        archival_save: Save,
        device: Device,
    ) -> None:
        """Scenario 7: Web UI uploads (no device_id), device with old sync uploads.

        Device A synced the save, then web UI uploaded a new version (without device_id).
        Device A tries to upload without re-downloading - should conflict.
        """
        from datetime import datetime, timedelta, timezone, tzinfo

        old_sync_time = datetime.now(timezone.utc) - timedelta(hours=1)
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id, save_id=archival_save.id, synced_at=old_sync_time
        )

        mock_scan.return_value = archival_save

        file_content = BytesIO(b"stale save from device after web update")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={
                "saveFile": (
                    archival_save.file_name,
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_409_CONFLICT
        data = response.json()
        assert "since your last sync" in data["detail"]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_conflict_bypassed_with_overwrite(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        save: Save,
        device: Device,
    ) -> None:
        """Verify overwrite=true bypasses conflict detection."""
        from datetime import datetime, timedelta, timezone, tzinfo

        old_sync_time = datetime.now(timezone.utc) - timedelta(hours=1)
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id, save_id=save.id, synced_at=old_sync_time
        )

        mock_scan.return_value = save

        file_content = BytesIO(b"forced overwrite")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}&overwrite=true",
            files={
                "saveFile": (save.file_name, file_content, "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_conflict_response_contains_details(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        archival_save: Save,
        device: Device,
    ) -> None:
        """Verify conflict response contains all necessary details for client handling."""
        from datetime import datetime, timedelta, timezone, tzinfo

        old_sync_time = datetime.now(timezone.utc) - timedelta(hours=1)
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id, save_id=archival_save.id, synced_at=old_sync_time
        )

        mock_scan.return_value = archival_save

        file_content = BytesIO(b"conflicting save")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={
                "saveFile": (
                    archival_save.file_name,
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_409_CONFLICT
        data = response.json()
        assert "since your last sync" in data["detail"]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_out_of_sync_response_with_slot(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        """Verify out_of_sync response when uploading with slot (non-destructive).

        Slot conflict detection checks if device has synced the latest save in the slot,
        not by exact filename (since datetime tags make each upload unique).
        """
        from datetime import datetime, timedelta, timezone, tzinfo

        db_slot_save = make_save(
            rom,
            admin_user,
            "existing_slot_save.sav",
            file_size_bytes=100,
            slot="TestSlot",
        )

        old_sync_time = datetime.now(timezone.utc) - timedelta(hours=1)
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id, save_id=db_slot_save.id, synced_at=old_sync_time
        )

        mock_scan.return_value = Save(
            file_name="new_upload.sav",
            file_name_no_tags="new_upload",
            file_name_no_ext="new_upload",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="TestSlot",
        )

        file_content = BytesIO(b"out of sync save")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}&slot=TestSlot",
            files={
                "saveFile": ("new_upload.sav", file_content, "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_409_CONFLICT
        data = response.json()
        assert "newer save since your last sync" in data["detail"]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_first_upload_to_slot_succeeds(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        """First upload to a slot (no existing saves) should succeed."""
        mock_scan.return_value = Save(
            file_name="first_in_slot.sav",
            file_name_no_tags="first_in_slot",
            file_name_no_ext="first_in_slot",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="BrandNewSlot",
        )

        file_content = BytesIO(b"first save in slot")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}&slot=BrandNewSlot",
            files={
                "saveFile": (
                    "first_in_slot.sav",
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["slot"] == "BrandNewSlot"

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_to_slot_with_current_sync_succeeds(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        """Upload to slot succeeds when device has synced the latest save."""

        db_slot_save = make_save(
            rom, admin_user, "synced_save.sav", file_size_bytes=100, slot="SyncedSlot"
        )

        db_device_save_sync_handler.upsert_sync(
            device_id=device.id,
            save_id=db_slot_save.id,
            synced_at=db_slot_save.updated_at,
        )

        mock_scan.return_value = Save(
            file_name="next_upload.sav",
            file_name_no_tags="next_upload",
            file_name_no_ext="next_upload",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="SyncedSlot",
        )

        file_content = BytesIO(b"next save in slot")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}&slot=SyncedSlot",
            files={
                "saveFile": (
                    "next_upload.sav",
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_out_of_sync_with_no_prior_device_sync(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        """Device that never synced any save in slot should get out_of_sync."""

        make_save(
            rom,
            admin_user,
            "never_synced.sav",
            file_size_bytes=100,
            slot="NeverSyncedSlot",
        )

        mock_scan.return_value = Save(
            file_name="upload_attempt.sav",
            file_name_no_tags="upload_attempt",
            file_name_no_ext="upload_attempt",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="NeverSyncedSlot",
        )

        file_content = BytesIO(b"upload without prior sync")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}&slot=NeverSyncedSlot",
            files={
                "saveFile": (
                    "upload_attempt.sav",
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_409_CONFLICT
        data = response.json()
        assert "newer save since your last sync" in data["detail"]


class TestDeviceScopeEnforcement:
    def test_get_saves_with_device_id_requires_scope(
        self,
        client: TestClient,
        token_without_device_scopes: str,
        save: Save,
        device: Device,
    ) -> None:
        response = client.get(
            f"/api/saves?device_id={device.id}",
            headers={"Authorization": f"Bearer {token_without_device_scopes}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_get_single_save_with_device_id_requires_scope(
        self,
        client: TestClient,
        token_without_device_scopes: str,
        save: Save,
        device: Device,
    ) -> None:
        response = client.get(
            f"/api/saves/{save.id}?device_id={device.id}",
            headers={"Authorization": f"Bearer {token_without_device_scopes}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_save_with_device_id_requires_scope(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        token_without_device_scopes: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        mock_save = Save(
            file_name="test.sav",
            file_name_no_tags="test",
            file_name_no_ext="test",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"test save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}",
            files={"saveFile": ("test.sav", file_content, "application/octet-stream")},
            headers={"Authorization": f"Bearer {token_without_device_scopes}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_track_save_requires_scope(
        self,
        client: TestClient,
        token_without_device_scopes: str,
        save: Save,
        device: Device,
    ) -> None:
        response = client.post(
            f"/api/saves/{save.id}/track",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {token_without_device_scopes}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_untrack_save_requires_scope(
        self,
        client: TestClient,
        token_without_device_scopes: str,
        save: Save,
        device: Device,
    ) -> None:
        response = client.post(
            f"/api/saves/{save.id}/untrack",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {token_without_device_scopes}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN


class TestSlotFiltering:
    @pytest.fixture
    def saves_with_slots(
        self, admin_user: User, rom: Rom, platform: Platform
    ) -> list[Save]:

        return [
            make_save(
                rom, admin_user, f"save_{i}.sav", file_size_bytes=100 + i, slot=slot
            )
            for i, slot in enumerate([None, "Slot 1", "Slot 1", "Slot 2"])
        ]

    def test_get_saves_without_slot_filter(
        self, client: TestClient, access_token: str, saves_with_slots: list[Save]
    ) -> None:
        response = client.get(
            "/api/saves",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) >= 4
        for item in data:
            assert "slot" in item
            assert "id" in item
            assert "rom_id" in item

    def test_get_saves_with_slot_filter(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        saves_with_slots: list[Save],
    ) -> None:
        response = client.get(
            f"/api/saves?rom_id={rom.id}&slot=Slot%201",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 2
        for item in data:
            assert item["slot"] == "Slot 1"

    def test_get_saves_with_nonexistent_slot(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        saves_with_slots: list[Save],
    ) -> None:
        response = client.get(
            f"/api/saves?rom_id={rom.id}&slot=NonexistentSlot",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data) == 0


class TestRomIdsScope:
    def test_scopes_results_to_listed_roms(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        save: Save,
        second_save: Save,
    ) -> None:
        response = client.get(
            f"/api/saves?rom_ids={rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert [item["id"] for item in response.json()] == [save.id]

    def test_accepts_repeated_ids(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        second_rom: Rom,
        save: Save,
        second_save: Save,
    ) -> None:
        response = client.get(
            f"/api/saves?rom_ids={rom.id}&rom_ids={second_rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert {item["id"] for item in response.json()} == {save.id, second_save.id}

    def test_tolerates_duplicates(
        self, client: TestClient, access_token: str, rom: Rom, save: Save
    ) -> None:
        response = client.get(
            f"/api/saves?rom_ids={rom.id}&rom_ids={rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert [item["id"] for item in response.json()] == [save.id]

    def test_omitted_returns_all_saves(
        self, client: TestClient, access_token: str, save: Save, second_save: Save
    ) -> None:
        response = client.get(
            "/api/saves",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert {item["id"] for item in response.json()} == {save.id, second_save.id}

    def test_combines_with_slot_filter(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        save: Save,
        archival_save: Save,
    ) -> None:
        response = client.get(
            f"/api/saves?rom_ids={rom.id}&slot=autosave",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert [item["id"] for item in response.json()] == [save.id]

    def test_narrows_to_the_intersection_with_rom_id(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        second_rom: Rom,
        save: Save,
        second_save: Save,
    ) -> None:
        response = client.get(
            f"/api/saves?rom_id={rom.id}&rom_ids={second_rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    def test_rejects_non_integer_ids(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.get(
            "/api/saves?rom_ids=1&rom_ids=abc",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_rejects_non_positive_ids(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.get(
            "/api/saves?rom_ids=1&rom_ids=0",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_rejects_scope_over_the_limit(
        self, client: TestClient, access_token: str
    ) -> None:
        rom_ids = "&".join(f"rom_ids={i}" for i in range(1, MAX_ROM_IDS_PER_QUERY + 2))

        response = client.get(
            f"/api/saves?{rom_ids}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


class TestDatetimeTagging:
    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_with_slot_applies_datetime_tag(
        self,
        mock_scan: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:

        mock_save = Save(
            file_name="test [2026-01-31_12-00-00].sav",
            file_name_no_tags="test",
            file_name_no_ext="test [2026-01-31_12-00-00]",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="main",
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"test save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=main",
            files={"saveFile": ("test.sav", file_content, "application/octet-stream")},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        mock_write.assert_called_once()
        call_args = mock_write.call_args
        written_filename = call_args[1].get("filename") or call_args[0][2]
        assert DATETIME_TAG_PATTERN.search(written_filename)

    @mock.patch("handler.asset_store.scan_screenshot", new_callable=mock.AsyncMock)
    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_with_slot_tags_screenshot_like_the_save(
        self,
        mock_scan: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        mock_scan_screenshot: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        from models.assets import Screenshot

        mock_scan.return_value = Save(
            file_name="test [2026-01-31_12-00-00].sav",
            file_name_no_tags="test",
            file_name_no_ext="test [2026-01-31_12-00-00]",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="main",
        )
        mock_scan_screenshot.return_value = Screenshot(
            file_name="test [2026-01-31_12-00-00].png",
            file_name_no_tags="test",
            file_name_no_ext="test [2026-01-31_12-00-00]",
            file_extension="png",
            file_path=f"{platform.slug}/screenshots",
            file_size_bytes=10,
            rom_id=rom.id,
            user_id=admin_user.id,
        )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=main",
            files={
                "saveFile": ("test.sav", BytesIO(b"save"), "application/octet-stream"),
                "screenshotFile": ("shot.png", BytesIO(b"png"), "image/png"),
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        written = [call.kwargs["filename"] for call in mock_write.call_args_list]
        assert len(written) == 2
        save_stem, _ = os.path.splitext(written[0])
        screenshot_stem, _ = os.path.splitext(written[1])
        assert save_stem == screenshot_stem
        assert DATETIME_TAG_PATTERN.search(save_stem)
        assert save_stem.endswith("]")

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_with_slot_rejects_a_screenshot_name_over_255_bytes(
        self,
        mock_scan: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        # The tagged save fills all 255 bytes; the screenshot takes its stem
        # but keeps its own longer extension.
        save_name = "a" * 229 + ".srm"
        mock_scan.return_value = Save(
            file_name=save_name,
            file_name_no_tags="a" * 229,
            file_name_no_ext="a" * 229,
            file_extension="srm",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="main",
        )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=main",
            files={
                "saveFile": (save_name, BytesIO(b"save"), "application/octet-stream"),
                "screenshotFile": ("shot.jpeg", BytesIO(b"jpg"), "image/jpeg"),
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "255 bytes" in response.json()["detail"]
        mock_write.assert_not_called()

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_without_slot_no_datetime_tag(
        self,
        mock_scan: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        mock_save = Save(
            file_name="test.sav",
            file_name_no_tags="test",
            file_name_no_ext="test",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"test save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}",
            files={"saveFile": ("test.sav", file_content, "application/octet-stream")},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        mock_write.assert_called_once()
        call_args = mock_write.call_args
        written_filename = call_args[1].get("filename") or call_args[0][2]
        assert written_filename == "test.sav"

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_with_existing_datetime_tag_replaces_it(
        self,
        mock_scan: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:

        mock_save = Save(
            file_name="test [2026-01-31_12-00-00].sav",
            file_name_no_tags="test",
            file_name_no_ext="test [2026-01-31_12-00-00]",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="main",
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"test save data")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=main",
            files={
                "saveFile": (
                    "test [2020-01-01_00-00-00].sav",
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        mock_write.assert_called_once()
        call_args = mock_write.call_args
        written_filename = call_args[1].get("filename") or call_args[0][2]
        datetime_matches = DATETIME_TAG_PATTERN.findall(written_filename)
        assert len(datetime_matches) == 1
        assert "2020-01-01" not in written_filename


class TestSlotValidation:
    def test_upload_rejects_slot_longer_than_column(
        self, client: TestClient, access_token: str, rom: Rom
    ) -> None:
        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot={'a' * 256}",
            files={
                "saveFile": ("test.sav", BytesIO(b"save"), "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def _seed_slot_saves(admin_user: User, rom: Rom, slot: str, count: int) -> list[Save]:
    """``count`` versions of ``slot``, one hour apart, oldest first."""
    from datetime import datetime, timedelta, timezone, tzinfo

    saves = []
    base_time = datetime.now(timezone.utc) - timedelta(hours=20)
    for i in range(count):
        created = make_save(
            rom, admin_user, f"{slot}_{i}.sav", file_size_bytes=100 + i, slot=slot
        )
        db_save_handler.update_save(
            created.id, {"updated_at": base_time + timedelta(hours=i)}
        )
        saves.append(created)
    return saves


def _slot_save(
    admin_user: User,
    rom: Rom,
    platform: Platform,
    stem: str,
    slot: str | None,
    size: int = 100,
) -> Save:
    return Save(
        file_name=f"{stem}.sav",
        file_name_no_tags=stem,
        file_name_no_ext=stem,
        file_extension="sav",
        file_path=f"{platform.slug}/saves",
        file_size_bytes=size,
        rom_id=rom.id,
        user_id=admin_user.id,
        slot=slot,
    )


class TestAutocleanup:
    @pytest.fixture
    def slot_saves(self, admin_user: User, rom: Rom) -> list[Save]:
        return _seed_slot_saves(admin_user, rom, "autosave", 15)

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_autocleanup_deletes_old_saves(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        slot_saves: list[Save],
    ) -> None:
        from handler.database import db_save_handler

        initial_saves = db_save_handler.get_saves(
            user_id=admin_user.id,
            rom_ids=[rom.id],
            slot="autosave",
            visibility=UNRESTRICTED,
        )
        assert len(initial_saves) == 15

        mock_save = Save(
            file_name="new_autosave.sav",
            file_name_no_tags="new_autosave",
            file_name_no_ext="new_autosave",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="autosave",
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"new save")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=autosave&autocleanup=true&autocleanup_limit=10",
            files={
                "saveFile": (
                    "new_autosave.sav",
                    file_content,
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert mock_remove.call_count == 6

    @mock.patch(
        "endpoints.saves.fs_asset_handler.compute_content_hash",
        new_callable=mock.AsyncMock,
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_autocleanup_records_versions_never_hashed(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        mock_hash: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        slot_saves: list[Save],
    ) -> None:
        mock_hash.side_effect = lambda path: f"hash of {path.rsplit('/', 1)[-1]}"
        mock_scan.return_value = _slot_save(
            admin_user, rom, platform, "new_autosave", "autosave"
        )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=autosave&autocleanup=true&autocleanup_limit=10",
            files={
                "saveFile": (
                    "new_autosave.sav",
                    BytesIO(b"new"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        [record] = db_deleted_asset_handler.get_deletions(
            user_id=admin_user.id, rom_ids=[rom.id]
        )
        # The six oldest of the fifteen seeded versions, oldest first.
        assert record.content_hashes == [
            f"hash of autosave_{index}.sav" for index in range(6)
        ]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.compute_content_hash",
        new_callable=mock.AsyncMock,
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_autocleanup_records_versions_pushed_past_the_limit_while_hashing(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        mock_hash: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        slot_saves: list[Save],
    ) -> None:
        raced: list[Save] = []

        def hash_while_another_upload_lands(path: str) -> str:
            if not raced:
                raced.append(
                    make_save(
                        rom,
                        admin_user,
                        "raced.sav",
                        file_size_bytes=100,
                        slot="autosave",
                        content_hash="raced",
                    )
                )
            return f"hash of {path.rsplit('/', 1)[-1]}"

        mock_hash.side_effect = hash_while_another_upload_lands
        mock_scan.return_value = _slot_save(
            admin_user, rom, platform, "new_autosave", "autosave"
        )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=autosave&autocleanup=true&autocleanup_limit=10",
            files={
                "saveFile": (
                    "new_autosave.sav",
                    BytesIO(b"new"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        [record] = db_deleted_asset_handler.get_deletions(
            user_id=admin_user.id, rom_ids=[rom.id]
        )
        # The race pushed a seventh version past the limit.
        assert record.content_hashes == [
            f"hash of autosave_{index}.sav" for index in range(7)
        ]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    @pytest.mark.parametrize("requested_limit", [0, -1])
    def test_autocleanup_limit_is_clamped_to_keep_one_save(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        slot_saves: list[Save],
        requested_limit: int,
    ) -> None:
        mock_scan.return_value = Save(
            file_name="new_autosave.sav",
            file_name_no_tags="new_autosave",
            file_name_no_ext="new_autosave",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="autosave",
        )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=autosave&autocleanup=true"
            f"&autocleanup_limit={requested_limit}",
            files={
                "saveFile": (
                    "new_autosave.sav",
                    BytesIO(b"new save"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        remaining = db_save_handler.get_saves(
            user_id=admin_user.id,
            rom_ids=[rom.id],
            slot="autosave",
            visibility=UNRESTRICTED,
        )
        assert len(remaining) == 1

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_autocleanup_disabled_by_default(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        slot_saves: list[Save],
    ) -> None:
        mock_save = Save(
            file_name="new_save.sav",
            file_name_no_tags="new_save",
            file_name_no_ext="new_save",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="autosave",
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"new save")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=autosave",
            files={
                "saveFile": ("new_save.sav", file_content, "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        mock_remove.assert_not_called()

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_autocleanup_without_slot_does_nothing(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        mock_save = Save(
            file_name="noslotsave.sav",
            file_name_no_tags="noslotsave",
            file_name_no_ext="noslotsave",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
        )
        mock_scan.return_value = mock_save

        file_content = BytesIO(b"no slot save")
        response = client.post(
            f"/api/saves?rom_id={rom.id}&autocleanup=true&autocleanup_limit=5",
            files={
                "saveFile": ("noslotsave.sav", file_content, "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        mock_remove.assert_not_called()


class TestSlotRetention:
    @pytest.fixture
    def named_slot_saves(self, admin_user: User, rom: Rom) -> list[Save]:
        return _seed_slot_saves(admin_user, rom, "main_quest", 5)

    def _upload(
        self, client: TestClient, access_token: str, rom: Rom, query: str = ""
    ) -> Response:
        return client.post(
            f"/api/saves?rom_id={rom.id}{query}",
            files={
                "saveFile": (
                    "main_quest_new.sav",
                    BytesIO(b"new save"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

    def _remaining(self, admin_user: User, rom: Rom, slot: str | None) -> list[str]:
        return [
            save.file_name_no_ext
            for save in db_save_handler.get_saves(
                user_id=admin_user.id,
                rom_ids=[rom.id],
                slot=slot,
                visibility=UNRESTRICTED,
            )
        ]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_named_slot_keeps_only_the_newest_versions(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        named_slot_saves: list[Save],
    ) -> None:
        mock_scan.return_value = _slot_save(
            admin_user, rom, platform, "main_quest_new", "main_quest"
        )

        with mock.patch("endpoints.saves.MAX_SAVES_PER_SLOT", 3):
            response = self._upload(client, access_token, rom, "&slot=main_quest")

        assert response.status_code == status.HTTP_200_OK
        remaining = self._remaining(admin_user, rom, "main_quest")
        assert len(remaining) == 3
        assert "main_quest_new" in remaining
        assert {"main_quest_0", "main_quest_1", "main_quest_2"}.isdisjoint(remaining)
        assert mock_remove.call_count == 3

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_pruning_leaves_other_emulators_and_formats_alone(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        named_slot_saves: list[Save],
    ) -> None:
        make_save(
            rom, admin_user, "main_quest.srm", emulator="mesen", slot="main_quest"
        )
        make_save(rom, admin_user, "main_quest.rtc", slot="main_quest")
        mock_scan.return_value = _slot_save(
            admin_user, rom, platform, "main_quest_new", "main_quest"
        )

        with mock.patch("endpoints.saves.MAX_SAVES_PER_SLOT", 1):
            response = self._upload(client, access_token, rom, "&slot=main_quest")

        assert response.status_code == status.HTTP_200_OK
        assert {
            save.file_name
            for save in db_save_handler.get_saves(
                user_id=admin_user.id,
                rom_ids=[rom.id],
                slot="main_quest",
                visibility=UNRESTRICTED,
            )
        } == {"main_quest.srm", "main_quest.rtc", "main_quest_new.sav"}

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_pruning_counts_a_dotted_name_by_its_stored_extension(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        admin_user: User,
    ) -> None:
        for second in (1, 2):
            make_save(
                rom,
                admin_user,
                f"quest.rev [2025-01-01_00-00-0{second}].srm",
                slot="side_quest",
            )
        mock_scan.side_effect = lambda file_name, **_: Save(
            file_name=file_name,
            file_path=f"{rom.platform.fs_slug}/saves",
            file_size_bytes=8,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="side_quest",
        )

        with mock.patch("endpoints.saves.MAX_SAVES_PER_SLOT", 1):
            response = client.post(
                f"/api/saves?rom_id={rom.id}&slot=side_quest",
                files={
                    "saveFile": (
                        "quest.rev.srm",
                        BytesIO(b"new save"),
                        "application/octet-stream",
                    )
                },
                headers={"Authorization": f"Bearer {access_token}"},
            )

        assert response.status_code == status.HTTP_200_OK
        assert [
            save.id
            for save in db_save_handler.get_saves(
                user_id=admin_user.id,
                rom_ids=[rom.id],
                slot="side_quest",
                visibility=UNRESTRICTED,
            )
        ] == [response.json()["id"]]

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_tighter_client_autocleanup_wins_over_server_cap(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        named_slot_saves: list[Save],
    ) -> None:
        mock_scan.return_value = _slot_save(
            admin_user, rom, platform, "main_quest_new", "main_quest"
        )

        with mock.patch("endpoints.saves.MAX_SAVES_PER_SLOT", 4):
            response = self._upload(
                client,
                access_token,
                rom,
                "&slot=main_quest&autocleanup=true&autocleanup_limit=2",
            )

        assert response.status_code == status.HTTP_200_OK
        assert len(self._remaining(admin_user, rom, "main_quest")) == 2

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_server_cap_bounds_a_looser_client_autocleanup(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        named_slot_saves: list[Save],
    ) -> None:
        mock_scan.return_value = _slot_save(
            admin_user, rom, platform, "main_quest_new", "main_quest"
        )

        with mock.patch("endpoints.saves.MAX_SAVES_PER_SLOT", 2):
            response = self._upload(
                client,
                access_token,
                rom,
                "&slot=main_quest&autocleanup=true&autocleanup_limit=10",
            )

        assert response.status_code == status.HTTP_200_OK
        assert len(self._remaining(admin_user, rom, "main_quest")) == 2

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_zero_cap_keeps_every_version(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        named_slot_saves: list[Save],
    ) -> None:
        mock_scan.return_value = _slot_save(
            admin_user, rom, platform, "main_quest_new", "main_quest"
        )

        with mock.patch("endpoints.saves.MAX_SAVES_PER_SLOT", 0):
            response = self._upload(client, access_token, rom, "&slot=main_quest")

        assert response.status_code == status.HTTP_200_OK
        assert len(self._remaining(admin_user, rom, "main_quest")) == 6
        mock_remove.assert_not_called()

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_duplicate_upload_still_prunes_the_slot(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        named_slot_saves: list[Save],
    ) -> None:
        newest = named_slot_saves[-1]
        db_save_handler.update_save(newest.id, {"content_hash": "deadbeef"})
        scanned = _slot_save(admin_user, rom, platform, "main_quest_new", "main_quest")
        scanned.content_hash = "deadbeef"
        mock_scan.return_value = scanned

        with mock.patch("endpoints.saves.MAX_SAVES_PER_SLOT", 3):
            response = self._upload(client, access_token, rom, "&slot=main_quest")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["id"] == newest.id
        remaining = self._remaining(admin_user, rom, "main_quest")
        assert len(remaining) == 3
        assert "main_quest_new" not in remaining

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_slotless_uploads_are_never_pruned(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        named_slot_saves: list[Save],
    ) -> None:
        mock_scan.return_value = _slot_save(
            admin_user, rom, platform, "main_quest_new", None
        )

        with mock.patch("endpoints.saves.MAX_SAVES_PER_SLOT", 1):
            response = self._upload(client, access_token, rom)

        assert response.status_code == status.HTTP_200_OK
        assert len(self._remaining(admin_user, rom, "main_quest")) == 5
        assert len(self._remaining(admin_user, rom, None)) == 6
        mock_remove.assert_not_called()


class TestAutocleanupScreenshots:
    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_autocleanup_removes_evicted_screenshots(
        self,
        mock_scan: mock.AsyncMock,
        mock_remove: mock.AsyncMock,
        mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        from handler.database import db_save_handler, db_screenshot_handler

        base_time = rom.created_at
        for i in range(3):
            save = make_save(
                rom,
                admin_user,
                f"autosave_{i}.sav",
                file_size_bytes=100,
                slot="autosave",
            )
            db_save_handler.update_save(
                save.id, {"updated_at": base_time + timedelta(hours=i)}
            )
            make_screenshot(rom, admin_user, f"autosave_{i}.png", file_size_bytes=10)

        mock_scan.return_value = Save(
            file_name="autosave_new.sav",
            file_name_no_tags="autosave_new",
            file_name_no_ext="autosave_new",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            rom_id=rom.id,
            user_id=admin_user.id,
            slot="autosave",
        )
        response = client.post(
            f"/api/saves?rom_id={rom.id}&slot=autosave&autocleanup=true&autocleanup_limit=2",
            files={
                "saveFile": (
                    "autosave_new.sav",
                    BytesIO(b"new"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        remaining = {
            save.file_name_no_ext
            for save in db_save_handler.get_saves(
                user_id=admin_user.id,
                rom_ids=[rom.id],
                slot="autosave",
                visibility=UNRESTRICTED,
            )
        }
        assert len(remaining) == 2
        evicted = [i for i in range(3) if f"autosave_{i}" not in remaining]
        assert len(evicted) >= 1
        # Every evicted save took its screenshot row and file with it.
        assert mock_remove.call_count == (4 - len(remaining)) + len(evicted)
        for i in range(3):
            screenshot = db_screenshot_handler.get_screenshot(
                rom_id=rom.id,
                user_id=admin_user.id,
                file_name=f"autosave_{i}.sav",
                file_name_no_ext=f"autosave_{i}",
            )
            assert (screenshot is None) == (i in evicted)


class TestSaveDeleteThumbnail:
    """Deleting a save takes its thumbnail only when nothing else shows it."""

    def _add_thumbnail(
        self, assets_dir: Path, rom: Rom, user: User, file_name: str
    ) -> tuple[Screenshot, Path]:
        thumbnail = make_screenshot(rom, user, file_name, file_size_bytes=3)
        path = assets_dir / thumbnail.file_path / thumbnail.file_name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"PNG")
        return thumbnail, path

    def _delete(self, client: TestClient, token: str, save_id: int) -> Response:
        return client.post(
            "/api/saves/delete",
            json={"saves": [save_id]},
            headers={"Authorization": f"Bearer {token}"},
        )

    def test_a_thumbnail_a_state_still_shows_stays(
        self,
        client: TestClient,
        access_token: str,
        _isolated_assets_dir: Path,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        save: Save,
    ) -> None:
        # Same stem as the save, so both resolve `test_save.png`.
        make_state(rom, admin_user, "test_save.state", file_size_bytes=1)
        thumbnail, path = self._add_thumbnail(
            _isolated_assets_dir, rom, admin_user, "test_save.png"
        )

        response = self._delete(client, access_token, save.id)

        assert response.status_code == status.HTTP_200_OK
        assert db_screenshot_handler.get_screenshot_by_id(thumbnail.id) is not None
        assert path.read_bytes() == b"PNG"

    def test_a_thumbnail_a_state_only_matches_by_name_goes(
        self,
        client: TestClient,
        access_token: str,
        _isolated_assets_dir: Path,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        save = make_save(rom, admin_user, "Game.01.srm", file_size_bytes=1)
        make_state(rom, admin_user, "Game.01.p2s", file_size_bytes=1)
        thumbnail, path = self._add_thumbnail(
            _isolated_assets_dir, rom, admin_user, "Game.01.png"
        )
        # The state matches the save's by stem, but its lookup prefers the one
        # named after its whole file name.
        shown, shown_path = self._add_thumbnail(
            _isolated_assets_dir, rom, admin_user, "Game.01.p2s.png"
        )

        response = self._delete(client, access_token, save.id)

        assert response.status_code == status.HTTP_200_OK
        assert db_screenshot_handler.get_screenshot_by_id(thumbnail.id) is None
        assert not path.exists()
        assert db_screenshot_handler.get_screenshot_by_id(shown.id) is not None
        assert shown_path.read_bytes() == b"PNG"


class TestUploadSizeLimit:
    def test_rejects_oversized_save_file(
        self, client: TestClient, access_token: str, rom: Rom
    ) -> None:
        with mock.patch.object(uploads, "MAX_ASSET_UPLOAD_SIZE_BYTES", 32):
            response = client.post(
                f"/api/saves?rom_id={rom.id}",
                files={
                    "saveFile": (
                        "save.sav",
                        BytesIO(b"x" * 64),
                        "application/octet-stream",
                    )
                },
                headers={"Authorization": f"Bearer {access_token}"},
            )

        assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE

    def test_rejects_oversized_screenshot_file(
        self, client: TestClient, access_token: str, rom: Rom
    ) -> None:
        with mock.patch.object(uploads, "MAX_ASSET_UPLOAD_SIZE_BYTES", 32):
            response = client.post(
                f"/api/saves?rom_id={rom.id}",
                files={
                    "saveFile": (
                        "save.sav",
                        BytesIO(b"small"),
                        "application/octet-stream",
                    ),
                    "screenshotFile": ("shot.png", BytesIO(b"x" * 64), "image/png"),
                },
                headers={"Authorization": f"Bearer {access_token}"},
            )

        assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE


class TestEmulatorValidation:
    def _upload(
        self, client: TestClient, access_token: str, rom: Rom, emulator: str
    ) -> Response:
        return client.post(
            "/api/saves",
            params={"rom_id": rom.id, "emulator": emulator},
            files={
                "saveFile": ("save.sav", BytesIO(b"SAVE"), "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

    @pytest.mark.parametrize(
        "emulator", ["../../escape", "nested/dir", "back\\slash", "..", ".", " padded"]
    )
    def test_rejects_emulator_that_is_not_one_folder(
        self, client: TestClient, access_token: str, rom: Rom, emulator: str
    ) -> None:
        with mock.patch(
            "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
        ) as mock_write:
            response = self._upload(client, access_token, rom, emulator)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        mock_write.assert_not_awaited()

    def test_rejects_overlong_emulator(
        self, client: TestClient, access_token: str, rom: Rom
    ) -> None:
        response = self._upload(
            client, access_token, rom, "e" * (EMULATOR_MAX_LENGTH + 1)
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


class TestSavesSummaryEndpoint:
    @pytest.fixture
    def summary_saves(
        self, admin_user: User, rom: Rom, platform: Platform
    ) -> list[Save]:
        from datetime import datetime, timedelta, timezone, tzinfo

        from handler.database import db_save_handler

        saves = []
        base_time = datetime.now(timezone.utc) - timedelta(hours=10)

        configs = [
            (None, 0),
            (None, 1),
            (None, 2),
            ("Slot A", 3),
            ("Slot A", 4),
            ("Slot B", 5),
        ]

        for slot, offset in configs:
            created = make_save(
                rom,
                admin_user,
                f"summary_save_{offset}.sav",
                file_size_bytes=100 + offset,
                slot=slot,
            )
            db_save_handler.update_save(
                created.id, {"updated_at": base_time + timedelta(hours=offset)}
            )
            saves.append(created)
        return saves

    def test_get_saves_summary(
        self, client: TestClient, access_token: str, rom: Rom, summary_saves: list[Save]
    ) -> None:
        response = client.get(
            f"/api/saves/summary?rom_id={rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()

        assert "total_count" in data
        assert "slots" in data
        assert data["total_count"] == 6
        assert isinstance(data["slots"], list)
        assert len(data["slots"]) == 3

        slot_map = {s["slot"]: s for s in data["slots"]}
        assert None in slot_map or "null" in str(slot_map.keys())
        assert "Slot A" in slot_map
        assert "Slot B" in slot_map

    def test_get_saves_summary_validates_response_schema(
        self, client: TestClient, access_token: str, rom: Rom, summary_saves: list[Save]
    ) -> None:
        response = client.get(
            f"/api/saves/summary?rom_id={rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()

        assert isinstance(data["total_count"], int)
        assert isinstance(data["slots"], list)

        for slot_info in data["slots"]:
            assert "slot" in slot_info
            assert "count" in slot_info
            assert "latest" in slot_info

            assert isinstance(slot_info["count"], int)
            assert slot_info["count"] > 0

            latest = slot_info["latest"]
            assert "id" in latest
            assert "rom_id" in latest
            assert "user_id" in latest
            assert "file_name" in latest
            assert "created_at" in latest
            assert "updated_at" in latest

    def test_get_saves_summary_latest_is_most_recent(
        self, client: TestClient, access_token: str, rom: Rom, summary_saves: list[Save]
    ) -> None:
        response = client.get(
            f"/api/saves/summary?rom_id={rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()

        slot_a_info = next((s for s in data["slots"] if s["slot"] == "Slot A"), None)
        assert slot_a_info is not None
        assert slot_a_info["count"] == 2
        assert "summary_save_4" in slot_a_info["latest"]["file_name"]

    def test_get_saves_summary_requires_rom_id(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.get(
            "/api/saves/summary",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        data = response.json()
        assert "detail" in data
        assert any("rom_id" in str(err).lower() for err in data["detail"])

    def test_get_saves_summary_empty_rom(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.get(
            "/api/saves/summary?rom_id=999999",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["total_count"] == 0
        assert data["slots"] == []

    def test_get_saves_summary_requires_auth(
        self, client: TestClient, rom: Rom
    ) -> None:
        response = client.get(f"/api/saves/summary?rom_id={rom.id}")

        assert response.status_code == status.HTTP_401_UNAUTHORIZED


class TestSaveDownload:
    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_save_without_device_returns_file(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
        tmp_path: Path,
    ) -> None:
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save file content")
        mock_validate_path.return_value = test_file

        response = client.get(
            f"/api/saves/{save.id}/content",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.content == b"save file content"

        sync = db_device_save_sync_handler.get_sync(device_id="any", save_id=save.id)
        assert sync is None

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_save_through_its_download_path(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
        tmp_path: Path,
    ) -> None:
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save file content")
        mock_validate_path.return_value = test_file
        headers = {"Authorization": f"Bearer {access_token}"}

        download_path = client.get(f"/api/saves/{save.id}", headers=headers).json()[
            "download_path"
        ]
        response = client.get(download_path, headers=headers)

        assert " " not in download_path
        assert response.status_code == status.HTTP_200_OK
        assert response.content == b"save file content"

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_save_with_device_returns_file(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
        tmp_path: Path,
    ) -> None:
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save file content")
        mock_validate_path.return_value = test_file

        response = client.get(
            f"/api/saves/{save.id}/content?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.content == b"save file content"

    def test_download_save_not_found(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.get(
            "/api/saves/99999/content",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "99999" in response.json()["detail"]

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_other_user_downloads_public_save_on_visible_rom(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        viewer_access_token: str,
        save: Save,
        tmp_path: Path,
    ) -> None:
        # Sanity: public sharing still works when the ROM is visible.
        db_save_handler.update_save(save.id, {"is_public": True})
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"SHARED_SAVE")
        mock_validate_path.return_value = test_file

        response = client.get(
            f"/api/saves/{save.id}/content",
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.content == b"SHARED_SAVE"

    def test_hidden_rom_masks_public_save_download(
        self,
        client: TestClient,
        viewer_access_token: str,
        viewer_user: User,
        save: Save,
        rom: Rom,
    ) -> None:
        # A public save on a ROM hidden from the caller must stay 404-masked;
        # sharing cannot override the hidden-resource boundary.
        db_save_handler.update_save(save.id, {"is_public": True})
        hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

        response = client.get(
            f"/api/saves/{save.id}/content",
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_another_users_detached_public_save_is_not_served(
        self, client: TestClient, viewer_access_token: str, save: Save
    ) -> None:
        db_save_handler.update_save(save.id, {"is_public": True, "rom_id": None})

        response = client.get(
            f"/api/saves/{save.id}/content",
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_hidden_platform_masks_public_save_download(
        self,
        client: TestClient,
        viewer_access_token: str,
        viewer_user: User,
        save: Save,
        platform: Platform,
    ) -> None:
        # Hiding the parent platform cascades to its saves as well.
        db_save_handler.update_save(save.id, {"is_public": True})
        hide(PermEntity.PLATFORMS, platform.id, user_id=viewer_user.id)

        response = client.get(
            f"/api/saves/{save.id}/content",
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_save_file_missing_on_disk(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
        tmp_path: Path,
    ) -> None:
        missing_file = tmp_path / "nonexistent.sav"
        mock_validate_path.return_value = missing_file

        response = client.get(
            f"/api/saves/{save.id}/content",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "not found on disk" in response.json()["detail"]

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_save_validate_path_raises(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
    ) -> None:
        mock_validate_path.side_effect = ValueError("Invalid path")

        response = client.get(
            f"/api/saves/{save.id}/content",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "not found" in response.json()["detail"].lower()

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_with_device_id_optimistic_true_updates_sync(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
        tmp_path: Path,
    ) -> None:
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save content")
        mock_validate_path.return_value = test_file

        sync_before = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync_before is None

        response = client.get(
            f"/api/saves/{save.id}/content?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK

        sync_after = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync_after is not None
        assert sync_after.last_synced_at.replace(
            microsecond=0, tzinfo=None
        ) == save.updated_at.replace(microsecond=0, tzinfo=None)

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_with_device_id_optimistic_false_no_sync_update(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
        tmp_path: Path,
    ) -> None:
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save content")
        mock_validate_path.return_value = test_file

        response = client.get(
            f"/api/saves/{save.id}/content?device_id={device.id}&optimistic=false",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK

        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync is None

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_with_invalid_device_id_returns_404(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
        tmp_path: Path,
    ) -> None:
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save content")
        mock_validate_path.return_value = test_file

        response = client.get(
            f"/api/saves/{save.id}/content?device_id=nonexistent-device",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "nonexistent-device" in response.json()["detail"]

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_download_without_device_scope_forbidden(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        token_without_device_scopes: str,
        save: Save,
        device: Device,
        tmp_path: Path,
    ) -> None:
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save content")
        mock_validate_path.return_value = test_file

        response = client.get(
            f"/api/saves/{save.id}/content?device_id={device.id}",
            headers={"Authorization": f"Bearer {token_without_device_scopes}"},
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN


class TestConfirmDownload:
    def test_confirm_download_creates_sync_record(
        self,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
    ) -> None:
        sync_before = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync_before is None

        response = client.post(
            f"/api/saves/{save.id}/downloaded",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert len(data["device_syncs"]) == 1
        assert data["device_syncs"][0]["device_id"] == device.id

        sync_after = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync_after is not None
        assert sync_after.last_synced_at.replace(
            microsecond=0, tzinfo=None
        ) == save.updated_at.replace(microsecond=0, tzinfo=None)

    def test_confirm_download_updates_existing_sync(
        self,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
    ) -> None:
        from datetime import datetime, timedelta, timezone, tzinfo

        old_sync_time = datetime.now(timezone.utc) - timedelta(hours=5)
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id, save_id=save.id, synced_at=old_sync_time
        )

        response = client.post(
            f"/api/saves/{save.id}/downloaded",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK

        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync is not None

        assert sync.last_synced_at.replace(
            microsecond=0, tzinfo=None
        ) == save.updated_at.replace(microsecond=0, tzinfo=None)
        assert sync.last_synced_at.replace(
            microsecond=0, tzinfo=None
        ) != old_sync_time.replace(microsecond=0, tzinfo=None)

    def test_confirm_download_updates_device_last_seen(
        self,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
    ) -> None:
        original_last_seen = device.last_seen

        response = client.post(
            f"/api/saves/{save.id}/downloaded",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK

        updated_device = db_device_handler.get_device(
            device_id=device.id, user_id=device.user_id
        )

        assert updated_device is not None
        assert updated_device.last_seen is not None
        if original_last_seen:
            assert updated_device.last_seen > original_last_seen

    def test_confirm_download_save_not_found(
        self,
        client: TestClient,
        access_token: str,
        device: Device,
    ) -> None:
        response = client.post(
            "/api/saves/99999/downloaded",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "99999" in response.json()["detail"]

    def test_confirm_download_device_not_found(
        self,
        client: TestClient,
        access_token: str,
        save: Save,
    ) -> None:
        response = client.post(
            f"/api/saves/{save.id}/downloaded",
            json={"device_id": "nonexistent-device"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert "nonexistent-device" in response.json()["detail"]


class TestContentHashDeduplication:
    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save")
    def test_slot_upload_includes_content_hash(
        self,
        mock_scan_save: mock.MagicMock,
        mock_write_file: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ) -> None:
        from models.assets import Save as SaveModel

        mock_save = SaveModel(
            id=999,
            file_name="test [2026-01-31_12-00-00].sav",
            file_name_no_tags="test.sav",
            file_name_no_ext="test [2026-01-31_12-00-00]",
            file_extension="sav",
            file_path="/saves/path",
            file_size_bytes=1024,
            content_hash="abc123def456789012345678901234ab",
            rom_id=rom.id,
            user_id=1,
        )
        mock_scan_save.return_value = mock_save

        response = client.post(
            "/api/saves",
            params={"rom_id": rom.id, "slot": "Slot1"},
            files={
                "saveFile": (
                    "test.sav",
                    BytesIO(b"save content"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert "content_hash" in data
        assert data["content_hash"] == "abc123def456789012345678901234ab"

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch(
        "endpoints.saves.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save")
    def test_duplicate_hash_returns_existing_save(
        self,
        mock_scan_save: mock.MagicMock,
        mock_remove_file: mock.AsyncMock,
        mock_write_file: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        save: Save,
    ) -> None:
        from handler.database import db_save_handler

        db_save_handler.update_save(
            save.id, {"content_hash": "duplicate_hash_12345678901234"}
        )

        from models.assets import Save as SaveModel

        mock_save = SaveModel(
            id=None,
            file_name="new [2026-01-31_12-00-00].sav",
            file_name_no_tags="new.sav",
            file_name_no_ext="new [2026-01-31_12-00-00]",
            file_extension="sav",
            file_path="/saves/path",
            file_size_bytes=1024,
            content_hash="duplicate_hash_12345678901234",
            rom_id=rom.id,
            user_id=1,
        )
        mock_scan_save.return_value = mock_save

        # The save fixture has slot="autosave"; post to the same slot so the
        # slot-scoped dedupe lookup actually fires. (Different slots are
        # legitimately distinct records per the slot-scoped dedupe contract.)
        response = client.post(
            "/api/saves",
            params={"rom_id": rom.id, "slot": "autosave"},
            files={
                "saveFile": (
                    "new.sav",
                    BytesIO(b"save content"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["id"] == save.id
        assert data["content_hash"] == "duplicate_hash_12345678901234"
        mock_remove_file.assert_called_once()

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save")
    def test_duplicate_hash_with_overwrite_succeeds(
        self,
        mock_scan_save: mock.MagicMock,
        mock_write_file: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        save: Save,
    ) -> None:
        from handler.database import db_save_handler

        db_save_handler.update_save(
            save.id, {"content_hash": "duplicate_hash_12345678901234"}
        )

        from models.assets import Save as SaveModel

        mock_save = SaveModel(
            id=None,
            file_name="new [2026-01-31_12-00-00].sav",
            file_name_no_tags="new.sav",
            file_name_no_ext="new [2026-01-31_12-00-00]",
            file_extension="sav",
            file_path="/saves/path",
            file_size_bytes=1024,
            content_hash="duplicate_hash_12345678901234",
            rom_id=rom.id,
            user_id=1,
        )
        mock_scan_save.return_value = mock_save

        response = client.post(
            "/api/saves",
            params={"rom_id": rom.id, "slot": "Slot1", "overwrite": True},
            files={
                "saveFile": (
                    "new.sav",
                    BytesIO(b"save content"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save")
    def test_non_slot_upload_no_dedup_block(
        self,
        mock_scan_save: mock.MagicMock,
        mock_write_file: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        save: Save,
    ) -> None:
        from handler.database import db_save_handler

        db_save_handler.update_save(
            save.id, {"content_hash": "duplicate_hash_12345678901234"}
        )

        from models.assets import Save as SaveModel

        mock_save = SaveModel(
            id=None,
            file_name="new.sav",
            file_name_no_tags="new.sav",
            file_name_no_ext="new",
            file_extension="sav",
            file_path="/saves/path",
            file_size_bytes=1024,
            content_hash="duplicate_hash_12345678901234",
            rom_id=rom.id,
            user_id=1,
        )
        mock_scan_save.return_value = mock_save

        response = client.post(
            "/api/saves",
            params={"rom_id": rom.id},
            files={
                "saveFile": (
                    "new.sav",
                    BytesIO(b"save content"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK


class TestContentHashComputation:
    @mock.patch("handler.filesystem.fs_asset_handler.validate_path")
    async def test_compute_file_hash(
        self, mock_validate_path: mock.MagicMock, tmp_path: Path
    ) -> None:
        from handler.filesystem import fs_asset_handler

        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"test content for hashing")
        mock_validate_path.return_value = test_file

        hash_result = await fs_asset_handler._compute_file_hash(str(test_file))

        assert hash_result is not None
        assert len(hash_result) == 32

        hash_result2 = await fs_asset_handler._compute_file_hash(str(test_file))
        assert hash_result == hash_result2

    @mock.patch("handler.filesystem.fs_asset_handler.validate_path")
    async def test_same_content_produces_same_hash(
        self, mock_validate_path: mock.MagicMock, tmp_path: Path
    ) -> None:
        from handler.filesystem import fs_asset_handler

        file1 = tmp_path / "save1.sav"
        file2 = tmp_path / "save2.sav"
        file1.write_bytes(b"identical content")
        file2.write_bytes(b"identical content")
        mock_validate_path.side_effect = [file1, file2]

        hash1 = await fs_asset_handler._compute_file_hash(str(file1))
        hash2 = await fs_asset_handler._compute_file_hash(str(file2))

        assert hash1 == hash2

    @mock.patch("handler.filesystem.fs_asset_handler.validate_path")
    async def test_different_content_produces_different_hash(
        self, mock_validate_path: mock.MagicMock, tmp_path: Path
    ) -> None:
        from handler.filesystem import fs_asset_handler

        file1 = tmp_path / "save1.sav"
        file2 = tmp_path / "save2.sav"
        file1.write_bytes(b"content A")
        file2.write_bytes(b"content B")
        mock_validate_path.side_effect = [file1, file2]

        hash1 = await fs_asset_handler._compute_file_hash(str(file1))
        hash2 = await fs_asset_handler._compute_file_hash(str(file2))

        assert hash1 != hash2


def _build_fixture_a_zip() -> bytes:
    """Single-entry zip; pinned digest b3636b49ca5c3d807adee33e75d410ca."""
    import zipfile

    from tests._zipfile_shim import reload_zipfile

    reload_zipfile()
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("save.bin", b"\x42" * 256)
    return buf.getvalue()


def _build_fixture_b_zip() -> bytes:
    """Three-entry zip with a subdir; pinned digest 8cf6bb36a82a5ee4d7d15fc98599908d."""
    import zipfile

    from tests._zipfile_shim import reload_zipfile

    reload_zipfile()
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("inner/a.txt", b"alpha")
        zf.writestr("inner/b.txt", b"beta")
        zf.writestr("top.bin", b"\x00\x01\x02")
    return buf.getvalue()


def _build_fixture_c_zip() -> bytes:
    """Switch-shaped nested zip; pinned digest c0c992d1f1f883f56065bb13b68dfdee."""
    import zipfile

    from tests._zipfile_shim import reload_zipfile

    reload_zipfile()
    buf = BytesIO()
    title = "0100F2C0115B6000"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(f"{title}/NX6400000-SYSTEM/SYDAT.BIN", b"system data v1")
        zf.writestr(f"{title}/album/000_Photo.jpg", b"\xff\xd8\xff\xe0jpegdata" * 8)
        zf.writestr(f"{title}/album/000_Thumb.jpg", b"\xff\xd8thumbdata")
        zf.writestr(f"{title}/slot_01/caption.sav", b"slot1 caption")
        zf.writestr(f"{title}/slot_01/progress.sav", b"\x01" * 64)
        zf.writestr(f"{title}/slot_02/caption.sav", b"slot2 caption")
        zf.writestr(f"{title}/slot_02/progress.sav", b"\x02" * 64)
        zf.writestr(f"{title}/storage/CacheStorageKey.dat", b"key=abcd1234")
        zf.writestr(f"{title}/storage/empty.dat", b"")
        zf.writestr(f"{title}/Pokémon.dat", b"unicode-name")
    return buf.getvalue()


FIXTURE_A_HASH = "b3636b49ca5c3d807adee33e75d410ca"
FIXTURE_B_HASH = "8cf6bb36a82a5ee4d7d15fc98599908d"
FIXTURE_C_HASH = "c0c992d1f1f883f56065bb13b68dfdee"


class TestUploadHashContract:
    """Round-trip a real zip through the upload endpoint and pin the
    content_hash the server stores.

    The compute_content_hash path-resolution bug (commit 7996c1293) lived
    precisely here: scan_save -> compute_content_hash -> is_zipfile. Mocking
    scan_save or compute_content_hash defeats the purpose. These tests
    intentionally exercise the unmocked pipeline so any regression in zip
    detection, per-entry hash assembly, or path handling fails loudly.
    """

    def _upload(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        payload: bytes,
        filename: str,
        slot: str = "autosave",
    ) -> Response:
        return client.post(
            f"/api/saves?rom_id={rom.id}&slot={slot}&emulator=test_emulator",
            files={
                "saveFile": (filename, BytesIO(payload), "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

    def test_fixture_a_round_trip_pins_hash(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        payload = _build_fixture_a_zip()
        response = self._upload(client, access_token, rom, payload, "fixture_a.zip")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["content_hash"] == FIXTURE_A_HASH

    def test_fixture_b_round_trip_pins_hash(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        payload = _build_fixture_b_zip()
        response = self._upload(client, access_token, rom, payload, "fixture_b.zip")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["content_hash"] == FIXTURE_B_HASH

    def test_fixture_c_round_trip_pins_hash(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        payload = _build_fixture_c_zip()
        response = self._upload(client, access_token, rom, payload, "fixture_c.zip")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["content_hash"] == FIXTURE_C_HASH

    def test_identical_repost_to_same_slot_dedupes_to_first_id(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        """Second upload of identical bytes to the same slot should return the
        first record's id (server-side dedupe via content_hash)."""
        payload = _build_fixture_a_zip()

        first = self._upload(client, access_token, rom, payload, "fixture_a.zip")
        assert first.status_code == status.HTTP_200_OK
        first_id = first.json()["id"]

        second = self._upload(client, access_token, rom, payload, "fixture_a.zip")
        assert second.status_code == status.HTTP_200_OK
        assert second.json()["id"] == first_id
        assert second.json()["content_hash"] == FIXTURE_A_HASH


class TestSlotScopedDedupeMatrix:
    """Verify the slot-scoped content_hash dedupe rules.

    Pre-fix, get_save_by_content_hash ignored slot, so identical bytes uploaded
    to different slots collapsed into one record (breaking clone-save-to-new-
    slot). Each scenario below pins one cell of the truth table.
    """

    def _upload(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        payload: bytes,
        slot: str,
        filename: str = "matrix.zip",
    ) -> Response:
        return client.post(
            f"/api/saves?rom_id={rom.id}&slot={slot}&emulator=test_emulator",
            files={
                "saveFile": (filename, BytesIO(payload), "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

    def test_same_bytes_same_slot_dedupes(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        payload = _build_fixture_a_zip()

        first = self._upload(client, access_token, rom, payload, slot="slot1")
        second = self._upload(client, access_token, rom, payload, slot="slot1")

        assert first.status_code == status.HTTP_200_OK
        assert second.status_code == status.HTTP_200_OK
        assert second.json()["id"] == first.json()["id"]

    def test_a_deduplicated_device_upload_records_the_device_sync(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        device: Device,
        _isolated_assets_dir: Path,
    ) -> None:
        payload = _build_fixture_a_zip()

        def upload(client_hash: str) -> Response:
            return client.post(
                f"/api/saves?rom_id={rom.id}&slot=slot1&emulator=test_emulator"
                f"&device_id={device.id}&content_hash={client_hash}",
                files={
                    "saveFile": (
                        "matrix.zip",
                        BytesIO(payload),
                        "application/octet-stream",
                    )
                },
                headers={"Authorization": f"Bearer {access_token}"},
            )

        first = upload("first_hash")
        second = upload("retry_hash")

        assert second.status_code == status.HTTP_200_OK
        assert second.json()["id"] == first.json()["id"]
        sync = db_device_save_sync_handler.get_sync(device.id, first.json()["id"])
        assert sync is not None
        assert sync.last_sync_hash == "retry_hash"
        assert sync.last_sync_server_hash == first.json()["content_hash"]

    def _device_upload(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        device: Device,
        payload: bytes,
        filename: str,
        extra: str = "",
    ) -> Response:
        return client.post(
            f"/api/saves?rom_id={rom.id}&slot=slot1&emulator=test_emulator"
            f"&device_id={device.id}&content_hash=client_hash{extra}",
            files={
                "saveFile": (filename, BytesIO(payload), "application/octet-stream")
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

    def _upload_then_supersede(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        device: Device,
        payload: bytes,
    ) -> tuple[int, int]:
        """Upload ``payload`` then newer bytes, both backdated so a bump is visible."""
        old = self._device_upload(client, access_token, rom, device, payload, "old.sav")
        new = self._device_upload(
            client, access_token, rom, device, b"a newer save", "new.sav"
        )
        assert new.status_code == status.HTTP_200_OK
        base_time = datetime.now(timezone.utc) - timedelta(hours=2)
        db_save_handler.update_save(old.json()["id"], {"updated_at": base_time})
        db_save_handler.update_save(
            new.json()["id"], {"updated_at": base_time + timedelta(hours=1)}
        )
        return old.json()["id"], new.json()["id"]

    def test_a_deduplicated_upload_of_an_older_version_makes_it_the_slot_head(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        device: Device,
        _isolated_assets_dir: Path,
    ) -> None:
        payload = _build_fixture_a_zip()
        old_id, _ = self._upload_then_supersede(
            client, access_token, rom, device, payload
        )

        retry = self._device_upload(
            client, access_token, rom, device, payload, "old.sav"
        )

        assert retry.status_code == status.HTTP_200_OK
        assert retry.json()["id"] == old_id
        head_ids = db_save_handler.get_save_ids(
            user_id=device.user_id,
            rom_ids=[rom.id],
            slot="slot1",
            order_by="updated_at",
            visibility=UNRESTRICTED,
        )
        assert head_ids[0] == old_id
        bumped = db_save_handler.get_save_by_id(old_id)
        assert bumped is not None
        sync = db_device_save_sync_handler.get_sync(device.id, old_id)
        assert sync is not None
        assert to_utc(sync.last_synced_at) == to_utc(bumped.updated_at)

    def test_a_deduplicated_retry_of_the_slot_head_keeps_its_timestamp(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        device: Device,
        _isolated_assets_dir: Path,
    ) -> None:
        payload = _build_fixture_a_zip()
        first = self._device_upload(
            client, access_token, rom, device, payload, "head.sav"
        )
        backdated = datetime.now(timezone.utc) - timedelta(hours=1)
        db_save_handler.update_save(first.json()["id"], {"updated_at": backdated})

        retry = self._device_upload(
            client, access_token, rom, device, payload, "head.sav"
        )

        assert retry.json()["id"] == first.json()["id"]
        head = db_save_handler.get_save_by_id(first.json()["id"])
        assert head is not None
        assert to_utc(head.updated_at) <= backdated

    def test_a_deduplicated_upload_survives_the_prune_it_triggers(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        device: Device,
        _isolated_assets_dir: Path,
    ) -> None:
        payload = _build_fixture_a_zip()
        old_id, new_id = self._upload_then_supersede(
            client, access_token, rom, device, payload
        )

        retry = self._device_upload(
            client,
            access_token,
            rom,
            device,
            payload,
            "old.sav",
            "&autocleanup=true&autocleanup_limit=1",
        )

        assert retry.status_code == status.HTTP_200_OK
        assert retry.json()["id"] == old_id
        assert db_save_handler.get_save_by_id(new_id) is None
        assert db_device_save_sync_handler.get_sync(device.id, old_id) is not None

    def test_same_bytes_different_slots_creates_distinct_records(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        """Clone-save-to-new-slot must yield a separate DB row.

        Pre-fix this case incorrectly returned the first slot's id because the
        DAO dropped the slot filter from the content_hash lookup.
        """
        payload = _build_fixture_a_zip()

        first = self._upload(client, access_token, rom, payload, slot="slot1")
        second = self._upload(client, access_token, rom, payload, slot="slot2")

        assert first.status_code == status.HTTP_200_OK
        assert second.status_code == status.HTTP_200_OK
        assert second.json()["id"] != first.json()["id"]
        assert second.json()["slot"] == "slot2"
        assert second.json()["content_hash"] == first.json()["content_hash"]

    def test_slotless_upload_over_named_slot_file_refreshes_that_row(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        """A slot-less upload that lands on a named slot's file (same emulator
        and filename) must not leave that row reporting a stale hash.

        File identity is path+name, independent of slot, so writing new bytes
        there overwrites the named slot's file. The colliding row is refreshed
        in place rather than shadowed by a divergent null-slot duplicate.
        """
        slotted = self._upload(
            client, access_token, rom, _build_fixture_a_zip(), slot="slot1"
        )
        assert slotted.status_code == status.HTTP_200_OK
        shared_name = slotted.json()["file_name"]

        # Slot-less upload (slot param omitted) reusing the slot's on-disk
        # filename, but with new bytes.
        slotless = client.post(
            f"/api/saves?rom_id={rom.id}&emulator=test_emulator",
            files={
                "saveFile": (
                    shared_name,
                    BytesIO(_build_fixture_b_zip()),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert slotless.status_code == status.HTTP_200_OK
        assert slotless.json()["id"] == slotted.json()["id"]
        assert slotless.json()["content_hash"] == FIXTURE_B_HASH

        # No divergent second row was created for the same file.
        listing = client.get(
            f"/api/saves?rom_id={rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert listing.status_code == status.HTTP_200_OK
        rows = [s for s in listing.json() if s["file_name"] == shared_name]
        assert len(rows) == 1
        assert rows[0]["content_hash"] == FIXTURE_B_HASH

    def test_overwriting_a_colliding_save_never_hashed_records_its_bytes(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        admin_user: User,
        _isolated_assets_dir: Path,
    ) -> None:
        slotted = self._upload(
            client, access_token, rom, _build_fixture_a_zip(), slot="slot1"
        )
        with sync_session.begin() as session:
            session.execute(
                update(Save)
                .where(Save.id == slotted.json()["id"])
                .values(content_hash=None)
            )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&emulator=test_emulator",
            files={
                "saveFile": (
                    slotted.json()["file_name"],
                    BytesIO(_build_fixture_b_zip()),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        [record] = db_deleted_asset_handler.get_deletions(
            user_id=admin_user.id, rom_ids=[rom.id]
        )
        assert (record.slot, record.content_hashes) == (
            "slot1",
            [slotted.json()["content_hash"]],
        )

    def test_updating_a_save_never_hashed_records_its_bytes(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        admin_user: User,
        _isolated_assets_dir: Path,
    ) -> None:
        slotted = self._upload(
            client, access_token, rom, _build_fixture_a_zip(), slot="slot1"
        )
        with sync_session.begin() as session:
            session.execute(
                update(Save)
                .where(Save.id == slotted.json()["id"])
                .values(content_hash=None)
            )

        response = client.put(
            f"/api/saves/{slotted.json()['id']}",
            files={
                "saveFile": (
                    slotted.json()["file_name"],
                    BytesIO(_build_fixture_b_zip()),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        [record] = db_deleted_asset_handler.get_deletions(
            user_id=admin_user.id, rom_ids=[rom.id]
        )
        assert (record.slot, record.content_hashes) == (
            "slot1",
            [slotted.json()["content_hash"]],
        )

    def test_different_bytes_same_slot_creates_distinct_records(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        """No false-positive dedupe across distinct content within one slot."""
        import zipfile

        from tests._zipfile_shim import reload_zipfile

        payload_a = _build_fixture_a_zip()

        reload_zipfile()
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("save.bin", b"\x43" * 256)
        payload_b = buf.getvalue()

        first = self._upload(
            client, access_token, rom, payload_a, slot="slot1", filename="a.zip"
        )
        second = self._upload(
            client, access_token, rom, payload_b, slot="slot1", filename="b.zip"
        )

        assert first.status_code == status.HTTP_200_OK
        assert second.status_code == status.HTTP_200_OK
        assert second.json()["id"] != first.json()["id"]
        assert second.json()["content_hash"] != first.json()["content_hash"]


class TestSaveVisibilityPropagation:
    """Sharing a save should also publish its auto-captured thumbnail, so other
    users still see the preview alongside the shared save."""

    def test_sharing_save_syncs_thumbnail_visibility(
        self,
        client: TestClient,
        access_token: str,
        save: Save,
        rom: Rom,
        platform: Platform,
        admin_user: User,
    ) -> None:
        from handler.database import db_screenshot_handler

        # Thumbnail whose filename stem matches the save (how Save.screenshot links).
        thumb = make_screenshot(
            rom, admin_user, "test_save.png", file_size_bytes=1, is_public=False
        )

        response = client.put(
            f"/api/saves/{save.id}/visibility",
            json={"is_public": True},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["is_public"] is True

        refreshed = db_screenshot_handler.get_screenshot_by_id(thumb.id)
        assert refreshed is not None and refreshed.is_public is True

        # Un-sharing flips the thumbnail back to private too.
        client.put(
            f"/api/saves/{save.id}/visibility",
            json={"is_public": False},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        refreshed = db_screenshot_handler.get_screenshot_by_id(thumb.id)
        assert refreshed is not None and refreshed.is_public is False

    def test_a_screenshot_sent_with_a_shared_save_is_shared(
        self,
        client: TestClient,
        access_token: str,
        editor_access_token: str,
        rom: Rom,
        _isolated_assets_dir: Path,
    ) -> None:
        owner = {"Authorization": f"Bearer {access_token}"}
        created = client.post(
            f"/api/saves?rom_id={rom.id}",
            files={
                "saveFile": ("game.sav", BytesIO(b"SAVE"), "application/octet-stream")
            },
            headers=owner,
        ).json()
        client.put(
            f"/api/saves/{created['id']}/visibility",
            json={"is_public": True},
            headers=owner,
        )

        updated = client.put(
            f"/api/saves/{created['id']}",
            files={
                "saveFile": ("game.sav", BytesIO(b"SAVE2"), "application/octet-stream"),
                "screenshotFile": ("game.png", BytesIO(b"png"), "image/png"),
            },
            headers=owner,
        ).json()
        shot = client.get(
            updated["screenshot"]["download_path"],
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )

        assert shot.status_code == status.HTTP_200_OK


class TestSaveFavoritesAndLabels:
    """Owner-only annotations on a save: the star and the free-text labels."""

    def test_starring_and_unstarring_a_save_persists(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        response = client.put(
            f"/api/saves/{save.id}/favorite",
            json={"is_favorite": True},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["is_favorite"] is True

        response = client.put(
            f"/api/saves/{save.id}/favorite",
            json={"is_favorite": False},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["is_favorite"] is False

        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.is_favorite is False

    def test_setting_save_labels_persists(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        response = client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["100% run", "before the boss"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["labels"] == ["100% run", "before the boss"]

        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None
        assert refreshed.labels == ["100% run", "before the boss"]

    def test_setting_save_labels_replaces_the_previous_set(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        headers = {"Authorization": f"Bearer {access_token}"}
        client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["100% run", "seed 42"]},
            headers=headers,
        )

        response = client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["speedrun"]},
            headers=headers,
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["labels"] == ["speedrun"]

        response = client.put(
            f"/api/saves/{save.id}/labels", json={"labels": []}, headers=headers
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["labels"] == []

        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.labels == []

    def test_save_labels_are_trimmed_and_blanks_dropped(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        response = client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["  100% run  ", "   ", "", "seed 42"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["labels"] == ["100% run", "seed 42"]

        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.labels == ["100% run", "seed 42"]

    def test_save_labels_are_deduplicated_case_insensitively(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        response = client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["Run", "run", "RUN", "Seed"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        # The first spelling wins, and the order the client sent survives.
        assert response.json()["labels"] == ["Run", "Seed"]

        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.labels == ["Run", "Seed"]

    def test_overlong_save_label_is_rejected(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        headers = {"Authorization": f"Bearer {access_token}"}
        client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["seed 42"]},
            headers=headers,
        )

        response = client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["ok", "x" * (ASSET_LABEL_MAX_LENGTH + 1)]},
            headers=headers,
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

        # The request is rejected whole, so not even the valid label lands.
        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.labels == ["seed 42"]

    def test_too_many_save_labels_are_rejected(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        headers = {"Authorization": f"Bearer {access_token}"}
        client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["seed 42"]},
            headers=headers,
        )

        response = client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": [f"run {i}" for i in range(ASSET_LABELS_MAX + 1)]},
            headers=headers,
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.labels == ["seed 42"]

    def test_annotating_a_save_leaves_updated_at_untouched(
        self, client: TestClient, access_token: str, save: Save
    ) -> None:
        headers = {"Authorization": f"Bearer {access_token}"}
        # Backdate the row: the column has second precision, so a stray touch
        # would otherwise be invisible within the same second.
        db_save_handler.update_save(
            save.id, {"updated_at": datetime(2020, 1, 1, tzinfo=timezone.utc)}
        )
        before = db_save_handler.get_save_by_id(save.id)
        assert before is not None
        stamp = before.updated_at

        client.put(
            f"/api/saves/{save.id}/favorite",
            json={"is_favorite": True},
            headers=headers,
        )
        client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["seed 42"]},
            headers=headers,
        )
        client.put(
            f"/api/saves/{save.id}/visibility",
            json={"is_public": True},
            headers=headers,
        )

        # Annotating is not a write to the save's bytes, and device sync reads
        # `updated_at` to decide whether a device is stale.
        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None
        assert refreshed.updated_at == stamp
        assert refreshed.is_favorite is True
        assert refreshed.labels == ["seed 42"]
        assert refreshed.is_public is True

    def test_non_owner_cannot_star_a_save(
        self, client: TestClient, viewer_access_token: str, save: Save
    ) -> None:
        response = client.put(
            f"/api/saves/{save.id}/favorite",
            json={"is_favorite": True},
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.is_favorite is False

    def test_non_owner_cannot_label_a_save(
        self,
        client: TestClient,
        access_token: str,
        viewer_access_token: str,
        save: Save,
    ) -> None:
        client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["mine"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        response = client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["not mine"]},
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.labels == ["mine"]

    def test_starring_a_missing_save_returns_not_found(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.put(
            "/api/saves/99999/favorite",
            json={"is_favorite": True},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_labelling_a_missing_save_returns_not_found(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.put(
            "/api/saves/99999/labels",
            json={"labels": ["ghost"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_a_shared_save_hides_its_owners_annotations(
        self,
        client: TestClient,
        access_token: str,
        viewer_access_token: str,
        rom: Rom,
        save: Save,
    ) -> None:
        owner = {"Authorization": f"Bearer {access_token}"}
        client.put(
            f"/api/saves/{save.id}/labels",
            json={"labels": ["seed 42"]},
            headers=owner,
        )
        client.put(
            f"/api/saves/{save.id}/favorite", json={"is_favorite": True}, headers=owner
        )
        client.put(
            f"/api/saves/{save.id}/visibility", json={"is_public": True}, headers=owner
        )

        mine = client.get(f"/api/roms/{rom.id}", headers=owner)
        assert mine.status_code == status.HTTP_200_OK
        row = next(s for s in mine.json()["all_user_saves"] if s["id"] == save.id)
        assert row["labels"] == ["seed 42"]
        assert row["is_favorite"] is True

        theirs = client.get(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )
        assert theirs.status_code == status.HTTP_200_OK
        row = next(s for s in theirs.json()["all_user_saves"] if s["id"] == save.id)
        assert row["labels"] == []
        assert row["is_favorite"] is False


class TestSaveRename:
    """Renaming a save moves its file and keeps its screenshot bound."""

    @pytest.fixture
    def save_file(self, _isolated_assets_dir: Path, save: Save) -> Path:
        path = _isolated_assets_dir / save.full_path
        path.parent.mkdir(parents=True)
        path.write_bytes(b"SAVE_DATA")
        return path

    def _rename(
        self, client: TestClient, token: str, save_id: int, file_name: str
    ) -> Response:
        return client.put(
            f"/api/saves/{save_id}/file-name",
            json={"file_name": file_name},
            headers={"Authorization": f"Bearer {token}"},
        )

    def test_renaming_moves_the_file_and_its_screenshot(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        save: Save,
        save_file: Path,
        _isolated_assets_dir: Path,
    ) -> None:
        thumbnail = make_screenshot(rom, admin_user, "test_save.png", file_size_bytes=3)
        screenshots_dir = _isolated_assets_dir / thumbnail.file_path
        screenshots_dir.mkdir(parents=True)
        (screenshots_dir / "test_save.png").write_bytes(b"PNG")

        response = self._rename(client, access_token, save.id, "100% run.srm")

        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["file_name"] == "100% run.srm"
        assert body["file_extension"] == "srm"
        assert body["slot"] == "autosave"
        assert body["screenshot"]["file_name"] == "100% run.png"

        assert not save_file.exists()
        assert (save_file.parent / "100% run.srm").read_bytes() == b"SAVE_DATA"
        assert (screenshots_dir / "100% run.png").read_bytes() == b"PNG"

    def test_name_a_save_in_another_slot_holds_is_a_conflict(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        save: Save,
        save_file: Path,
    ) -> None:
        # Slots share a folder on disk, so the name has to be free across them.
        make_save(
            rom,
            admin_user,
            "archived.sav",
            emulator="test_emulator",
            slot=None,
            file_path=save.file_path,
            file_size_bytes=1,
        )

        response = self._rename(client, access_token, save.id, "archived.sav")

        assert response.status_code == status.HTTP_409_CONFLICT
        assert save_file.read_bytes() == b"SAVE_DATA"
        refreshed = db_save_handler.get_save_by_id(save.id)
        assert refreshed is not None and refreshed.file_name == "test_save.sav"

    @pytest.mark.parametrize("shared", [False, True], ids=["moved", "copied"])
    def test_name_over_255_bytes_is_rejected_before_any_move(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        admin_user: User,
        save: Save,
        save_file: Path,
        _isolated_assets_dir: Path,
        shared: bool,
    ) -> None:
        # The save's name fits, but the screenshot keeps its longer extension.
        thumbnail = make_screenshot(rom, admin_user, "test_save.jpeg")
        if shared:
            # A state of the same stem keeps the thumbnail, so it is copied.
            make_state(rom, admin_user, "test_save.state", file_size_bytes=1)
        screenshots_dir = _isolated_assets_dir / thumbnail.file_path
        screenshots_dir.mkdir(parents=True)
        (screenshots_dir / "test_save.jpeg").write_bytes(b"JPG")

        response = self._rename(client, access_token, save.id, "a" * 251 + ".srm")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "255 bytes" in response.json()["detail"]
        assert save_file.read_bytes() == b"SAVE_DATA"
        assert (screenshots_dir / "test_save.jpeg").read_bytes() == b"JPG"

    def test_unchanged_name_is_a_no_op(
        self, client: TestClient, access_token: str, save: Save, save_file: Path
    ) -> None:
        response = self._rename(client, access_token, save.id, "test_save.sav")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["file_name"] == "test_save.sav"
        assert save_file.exists()

    @pytest.mark.parametrize(
        "new_name, stored_name",
        [
            ("Before boss.zip", "Before boss.saves.zip"),
            ("Before boss.saves.zip", "Before boss.saves.zip"),
            ("Before boss.sav", "Before boss.sav"),
        ],
    )
    def test_broker_archive_keeps_its_suffix_through_a_rename(
        self,
        client: TestClient,
        access_token: str,
        save: Save,
        save_file: Path,
        new_name: str,
        stored_name: str,
    ) -> None:
        broker_name = "test_save [eden 2026-11-22 10-00-00].saves.zip"
        save_file.rename(save_file.with_name(broker_name))
        db_save_handler.update_save(save.id, {"file_name": broker_name})

        response = self._rename(client, access_token, save.id, new_name)

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["file_name"] == stored_name

    def test_non_owner_cannot_rename_a_save(
        self, client: TestClient, viewer_access_token: str, save: Save, save_file: Path
    ) -> None:
        db_save_handler.update_save(save.id, {"is_public": True})

        response = self._rename(client, viewer_access_token, save.id, "mine.sav")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert save_file.exists()


class TestApplyDatetimeTag:
    @pytest.fixture
    def sao_paulo_tz(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        monkeypatch.setenv("TZ", "America/Sao_Paulo")
        time.tzset()
        yield
        monkeypatch.undo()
        time.tzset()

    @pytest.mark.usefixtures("sao_paulo_tz")
    def test_stamps_the_server_local_time(self) -> None:
        captured_at = datetime(2026, 9, 22, 22, 10, 13, tzinfo=timezone.utc)

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz: tzinfo | None = None) -> Self:
                return cls.fromtimestamp(captured_at.timestamp(), tz)

        with mock.patch("utils.uploads.datetime", FrozenDatetime):
            tagged = apply_datetime_tag("suikoden [2020-01-01_00-00-00].srm")

        assert tagged == "suikoden [2026-09-22_19-10-13-000].srm"

    def test_replaces_a_millisecond_tag(self) -> None:
        tagged = apply_datetime_tag("suikoden [2020-01-01_00-00-00-123].srm")

        assert tagged.count("[") == 1
        assert "2020-01-01" not in tagged

    async def test_a_taken_or_claimed_name_moves_on_a_second(
        self, admin_user: User, rom: Rom
    ) -> None:
        saves_path = f"reserve-test-{uuid.uuid4().hex}"
        frozen = datetime(2026, 1, 1, 12, 0, 0)
        make_save(
            rom,
            admin_user,
            "game [2026-01-01_12-00-00-000].srm",
            file_path=saves_path,
            slot="autosave",
        )

        with mock.patch("handler.asset_store.datetime") as clock:
            clock.now.return_value = frozen
            first = await reserve_version_name(
                admin_user.id, rom.id, saves_path, "game.srm"
            )
            second = await reserve_version_name(
                admin_user.id, rom.id, saves_path, "game.srm"
            )

        assert (first, second) == (
            "game [2026-01-01_12-00-01-000].srm",
            "game [2026-01-01_12-00-02-000].srm",
        )


class TestSyncBaselineWriteSites:
    """Device-facing save paths record what each side held at the boundary."""

    @staticmethod
    def _baseline(device: Device, save_id: int) -> DeviceSaveSync:
        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save_id
        )
        assert sync is not None
        return sync

    @mock.patch("endpoints.saves.fs_asset_handler.validate_path")
    def test_optimistic_download_records_only_the_server_hash(
        self,
        mock_validate_path: mock.MagicMock,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
        tmp_path: Path,
    ) -> None:
        db_save_handler.update_save(save.id, {"content_hash": "server_hash"})
        test_file = tmp_path / "test.sav"
        test_file.write_bytes(b"save file content")
        mock_validate_path.return_value = test_file

        response = client.get(
            f"/api/saves/{save.id}/content?device_id={device.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        sync = self._baseline(device, save.id)
        assert sync.last_sync_hash is None
        assert sync.last_sync_server_hash == "server_hash"

    def test_confirm_download_pins_the_served_version(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        """A server write between download and confirm must still reach the device."""
        served_at = datetime(2026, 1, 5, tzinfo=timezone.utc)
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id,
            save_id=save.id,
            synced_at=served_at,
            last_sync_server_hash="served_hash",
        )
        db_save_handler.update_save(save.id, {"content_hash": "newer_hash"})

        response = client.post(
            f"/api/saves/{save.id}/downloaded",
            json={"device_id": device.id, "content_hash": "client_hash"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        sync = self._baseline(device, save.id)
        assert sync.last_sync_hash == "client_hash"
        assert sync.last_sync_server_hash == "served_hash"
        assert to_utc(sync.last_synced_at) == served_at
        result = compare_save_state(
            client_hash="client_hash",
            client_updated_at=datetime(2026, 1, 6, tzinfo=timezone.utc),
            server_hash="newer_hash",
            server_updated_at=datetime(2026, 1, 7, tzinfo=timezone.utc),
            device_last_synced_at=sync.last_synced_at,
            device_last_sync_hash=sync.last_sync_hash,
            device_last_sync_server_hash=sync.last_sync_server_hash,
        )
        assert result.action == "download"

    def test_confirm_download_records_a_client_hash_equal_to_the_server(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        db_save_handler.update_save(save.id, {"content_hash": "server_hash"})

        response = client.post(
            f"/api/saves/{save.id}/downloaded",
            json={"device_id": device.id, "content_hash": "server_hash"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        sync = self._baseline(device, save.id)
        assert sync.last_sync_hash == "server_hash"
        assert sync.last_sync_server_hash == "server_hash"

    @pytest.mark.parametrize("client_hash", ["client_hash", None])
    def test_confirm_download_without_a_served_version_records_no_hashes(
        self,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
        client_hash: str | None,
    ) -> None:
        db_save_handler.update_save(save.id, {"content_hash": "server_hash"})

        response = client.post(
            f"/api/saves/{save.id}/downloaded",
            json={"device_id": device.id, "content_hash": client_hash},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        sync = self._baseline(device, save.id)
        assert sync.last_sync_hash is None
        assert sync.last_sync_server_hash is None

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_records_the_client_hash(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        mock_scan.return_value = Save(
            file_name="baseline.sav",
            file_name_no_tags="baseline",
            file_name_no_ext="baseline",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            content_hash="server_hash",
            rom_id=rom.id,
            user_id=admin_user.id,
        )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}"
            f"&content_hash=client_hash",
            files={
                "saveFile": (
                    "baseline.sav",
                    BytesIO(b"save data"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        sync = self._baseline(device, response.json()["id"])
        assert sync.last_sync_hash == "client_hash"
        assert sync.last_sync_server_hash == "server_hash"

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_upload_with_an_empty_hash_records_only_the_server_hash(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        device: Device,
    ) -> None:
        mock_scan.return_value = Save(
            file_name="blank_hash.sav",
            file_name_no_tags="blank_hash",
            file_name_no_ext="blank_hash",
            file_extension="sav",
            file_path=f"{platform.slug}/saves",
            file_size_bytes=100,
            content_hash="server_hash",
            rom_id=rom.id,
            user_id=admin_user.id,
        )

        response = client.post(
            f"/api/saves?rom_id={rom.id}&device_id={device.id}&content_hash=",
            files={
                "saveFile": (
                    "blank_hash.sav",
                    BytesIO(b"save data"),
                    "application/octet-stream",
                )
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        sync = self._baseline(device, response.json()["id"])
        assert sync.last_sync_hash is None
        assert sync.last_sync_server_hash == "server_hash"

    @mock.patch(
        "endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("endpoints.saves.scan_save", new_callable=mock.AsyncMock)
    def test_update_save_records_the_client_hash(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        save: Save,
        device: Device,
    ) -> None:
        mock_scan.return_value = Save(file_size_bytes=100, content_hash="server_hash")

        response = client.put(
            f"/api/saves/{save.id}?device_id={device.id}&content_hash=client_hash",
            files={"saveFile": (save.file_name, BytesIO(b"v2"), "application/octet")},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        sync = self._baseline(device, save.id)
        assert sync.last_sync_hash == "client_hash"
        assert sync.last_sync_server_hash == "server_hash"

    def test_update_save_without_a_save_file_records_no_client_hash(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        """A metadata-only update must not mark the device's unsent save as synced."""
        db_save_handler.update_save(save.id, {"content_hash": "server_hash"})

        response = client.put(
            f"/api/saves/{save.id}?device_id={device.id}&content_hash=client_hash",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_200_OK
        sync = self._baseline(device, save.id)
        assert sync.last_sync_hash is None
        assert sync.last_sync_server_hash == "server_hash"

    def test_untrack_clears_the_baseline_and_retrack_leaves_it_empty(
        self, client: TestClient, access_token: str, save: Save, device: Device
    ) -> None:
        db_device_save_sync_handler.upsert_sync(
            device_id=device.id,
            save_id=save.id,
            last_sync_hash="client_hash",
            last_sync_server_hash="server_hash",
        )

        untrack = client.post(
            f"/api/saves/{save.id}/untrack",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert untrack.status_code == status.HTTP_200_OK
        sync = self._baseline(device, save.id)
        assert sync.last_sync_hash is None
        assert sync.last_sync_server_hash is None

        track = client.post(
            f"/api/saves/{save.id}/track",
            json={"device_id": device.id},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert track.status_code == status.HTTP_200_OK
        sync = self._baseline(device, save.id)
        assert sync.is_untracked is False
        assert sync.last_sync_hash is None
        assert sync.last_sync_server_hash is None


@pytest.mark.parametrize(
    ("params", "name"),
    [
        ({}, "a" * 300 + ".srm"),
        # 240 bytes, pushed over the limit by the 22-byte datetime tag.
        ({"slot": "Slot 1"}, "a" * 236 + ".srm"),
    ],
    ids=["plain", "tagged"],
)
def test_upload_save_over_255_bytes_rejected(
    client: TestClient, access_token: str, rom: Rom, params: dict[str, str], name: str
) -> None:
    response = client.post(
        "/api/saves",
        params={"rom_id": rom.id, **params},
        files={"saveFile": (name, BytesIO(b"save"), "application/octet-stream")},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "255 bytes" in response.json()["detail"]


@mock.patch("endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock)
def test_update_save_rejects_a_screenshot_name_over_255_bytes_before_writing(
    mock_write: mock.AsyncMock, client: TestClient, access_token: str, save: Save
) -> None:
    response = client.put(
        f"/api/saves/{save.id}",
        files={
            "saveFile": (save.file_name, BytesIO(b"v2"), "application/octet-stream"),
            "screenshotFile": ("あ" * 86 + ".png", BytesIO(b"png"), "image/png"),
        },
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "255 bytes" in response.json()["detail"]
    mock_write.assert_not_called()


@mock.patch("endpoints.saves.fs_asset_handler.write_file", new_callable=mock.AsyncMock)
def test_hidden_rom_masks_save_upload(
    mock_write: mock.AsyncMock,
    client: TestClient,
    viewer_access_token: str,
    viewer_user: User,
    rom: Rom,
) -> None:
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    response = client.post(
        f"/api/saves?rom_id={rom.id}",
        files={"saveFile": ("game.srm", BytesIO(b"save"), "application/octet-stream")},
        headers={"Authorization": f"Bearer {viewer_access_token}"},
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    mock_write.assert_not_awaited()
