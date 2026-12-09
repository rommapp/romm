import hashlib
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.auth_helpers import bearer, hide
from tests.factories import make_save, make_screenshot, make_state

from handler.database import (
    db_device_handler,
    db_screenshot_handler,
    db_state_handler,
)
from handler.database.base_handler import sync_session
from models.assets import (
    ASSET_LABEL_MAX_LENGTH,
    ASSET_LABELS_MAX,
    EMULATOR_MAX_LENGTH,
    Save,
    Screenshot,
    State,
)
from models.device import Device
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom
from models.user import User
from utils import uploads
from utils.validation import MAX_ROM_IDS_PER_QUERY


@mock.patch("endpoints.states.fs_asset_handler.validate_path")
def test_owner_downloads_own_state(
    mock_validate_path: mock.MagicMock,
    client: TestClient,
    access_token: str,
    state: State,
    tmp_path: Path,
) -> None:
    test_file = tmp_path / "test.state"
    test_file.write_bytes(b"STATE_DATA")
    mock_validate_path.return_value = test_file

    response = client.get(
        f"/api/states/{state.id}/content", headers=bearer(access_token)
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.content == b"STATE_DATA"


def test_other_user_cannot_download_private_state(
    client: TestClient, viewer_access_token: str, state: State
) -> None:
    response = client.get(
        f"/api/states/{state.id}/content", headers=bearer(viewer_access_token)
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


@mock.patch("endpoints.states.fs_asset_handler.validate_path")
def test_other_user_downloads_public_state(
    mock_validate_path: mock.MagicMock,
    client: TestClient,
    viewer_access_token: str,
    state: State,
    tmp_path: Path,
) -> None:
    db_state_handler.update_state(state.id, {"is_public": True})
    test_file = tmp_path / "test.state"
    test_file.write_bytes(b"SHARED_STATE")
    mock_validate_path.return_value = test_file

    response = client.get(
        f"/api/states/{state.id}/content", headers=bearer(viewer_access_token)
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.content == b"SHARED_STATE"


def test_hidden_rom_masks_public_state_download(
    client: TestClient,
    viewer_access_token: str,
    viewer_user: User,
    state: State,
    rom: Rom,
) -> None:
    # A public state on a ROM hidden from the caller must stay 404-masked;
    # sharing cannot override the hidden-resource boundary.
    db_state_handler.update_state(state.id, {"is_public": True})
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    response = client.get(
        f"/api/states/{state.id}/content", headers=bearer(viewer_access_token)
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_another_users_detached_public_state_is_not_served(
    client: TestClient, viewer_access_token: str, state: State
) -> None:
    db_state_handler.update_state(state.id, {"is_public": True, "rom_id": None})

    response = client.get(
        f"/api/states/{state.id}/content", headers=bearer(viewer_access_token)
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_platform_masks_public_state_download(
    client: TestClient,
    viewer_access_token: str,
    viewer_user: User,
    state: State,
    platform: Platform,
) -> None:
    # Hiding the parent platform cascades to its states as well.
    db_state_handler.update_state(state.id, {"is_public": True})
    hide(PermEntity.PLATFORMS, platform.id, user_id=viewer_user.id)

    response = client.get(
        f"/api/states/{state.id}/content", headers=bearer(viewer_access_token)
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_download_state_not_found(client: TestClient, access_token: str) -> None:
    response = client.get("/api/states/99999/content", headers=bearer(access_token))
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_sharing_state_syncs_thumbnail_visibility(
    client: TestClient,
    access_token: str,
    state: State,
    rom: Rom,
    admin_user: User,
) -> None:
    # Thumbnail whose filename stem matches the state (how State.screenshot links).
    thumb = make_screenshot(
        rom, admin_user, "test_state.png", file_size_bytes=1, is_public=False
    )

    response = client.put(
        f"/api/states/{state.id}/visibility",
        json={"is_public": True},
        headers=bearer(access_token),
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["is_public"] is True

    refreshed = db_screenshot_handler.get_screenshot_by_id(thumb.id)
    assert refreshed is not None and refreshed.is_public is True


@pytest.mark.parametrize(
    "files",
    [
        {"stateFile": ("game.state", b"x" * 64, "application/octet-stream")},
        {
            "stateFile": ("game.state", b"small", "application/octet-stream"),
            "screenshotFile": ("shot.png", b"x" * 64, "image/png"),
        },
    ],
    ids=["state-file", "screenshot-file"],
)
def test_add_state_rejects_oversized_uploads(
    client: TestClient, access_token: str, rom: Rom, files: dict[str, Any]
) -> None:
    with mock.patch.object(uploads, "MAX_ASSET_UPLOAD_SIZE_BYTES", 32):
        response = client.post(
            f"/api/states?rom_id={rom.id}",
            files=files,
            headers=bearer(access_token),
        )

    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE


@pytest.mark.parametrize(
    "emulator", ["../../escape", "nested/dir", "back\\slash", "..", ".", " padded"]
)
@mock.patch(
    "handler.asset_store.fs_asset_handler.write_file", new_callable=mock.AsyncMock
)
def test_add_state_rejects_emulator_that_is_not_one_folder(
    mock_write: mock.AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    emulator: str,
) -> None:
    response = client.post(
        "/api/states",
        params={"rom_id": rom.id, "emulator": emulator},
        files={"stateFile": ("game.state", b"STATE!", "application/octet-stream")},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    mock_write.assert_not_awaited()


def test_add_state_rejects_overlong_emulator(
    client: TestClient, access_token: str, rom: Rom
) -> None:
    response = client.post(
        "/api/states",
        params={"rom_id": rom.id, "emulator": "e" * (EMULATOR_MAX_LENGTH + 1)},
        files={"stateFile": ("game.state", b"STATE!", "application/octet-stream")},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@mock.patch(
    "handler.asset_store.fs_asset_handler.write_file", new_callable=mock.AsyncMock
)
@mock.patch("handler.asset_store.scan_state", new_callable=mock.AsyncMock)
def test_hidden_rom_masks_state_upload(
    _mock_scan: mock.AsyncMock,
    mock_write: mock.AsyncMock,
    client: TestClient,
    viewer_access_token: str,
    viewer_user: User,
    rom: Rom,
) -> None:
    # Uploading onto a ROM hidden from the caller is 404-masked the same way
    # downloading from one is, and nothing reaches disk.
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    response = client.post(
        f"/api/states?rom_id={rom.id}",
        files={"stateFile": ("game.state", b"STATE!", "application/octet-stream")},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    mock_write.assert_not_awaited()


@mock.patch(
    "handler.asset_store.fs_asset_handler.write_file", new_callable=mock.AsyncMock
)
@mock.patch("handler.asset_store.scan_state", new_callable=mock.AsyncMock)
def test_hidden_platform_masks_state_upload(
    _mock_scan: mock.AsyncMock,
    mock_write: mock.AsyncMock,
    client: TestClient,
    viewer_access_token: str,
    viewer_user: User,
    rom: Rom,
    platform: Platform,
) -> None:
    # Hiding the parent platform cascades to uploads against its ROMs.
    hide(PermEntity.PLATFORMS, platform.id, user_id=viewer_user.id)

    response = client.post(
        f"/api/states?rom_id={rom.id}",
        files={"stateFile": ("game.state", b"STATE!", "application/octet-stream")},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    mock_write.assert_not_awaited()


@mock.patch(
    "handler.asset_store.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
)
@mock.patch(
    "handler.asset_store.fs_asset_handler.write_file", new_callable=mock.AsyncMock
)
@mock.patch("handler.asset_store.scan_state", new_callable=mock.AsyncMock)
def test_reupload_updates_file_path_and_emulator(
    mock_scan: mock.AsyncMock,
    _mock_write: mock.AsyncMock,
    mock_remove: mock.AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    platform: Platform,
    admin_user: User,
) -> None:
    """Re-uploading the same filename under a different emulator must move the
    row's file_path/emulator to where the new bytes landed, so the row never
    serves the previous emulator's state."""
    existing = make_state(
        rom,
        admin_user,
        "game.state",
        file_path=f"{platform.slug}/states/old_emu",
        file_size_bytes=100,
        emulator="old_emu",
    )

    new_path = f"{platform.slug}/states/new_emu"
    mock_scan.return_value = State(
        file_name="game.state",
        file_name_no_tags="game",
        file_name_no_ext="game",
        file_extension="state",
        file_path=new_path,
        file_size_bytes=200,
        rom_id=rom.id,
        user_id=admin_user.id,
    )

    response = client.post(
        f"/api/states?rom_id={rom.id}&emulator=new_emu",
        files={"stateFile": ("game.state", b"NEW STATE", "application/octet-stream")},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK

    updated = db_state_handler.get_state_by_id(existing.id)
    assert updated is not None
    assert updated.file_path == new_path
    assert updated.emulator == "new_emu"
    assert updated.file_size_bytes == 200
    # full_path now points at the freshly written bytes, not the stale ones.
    assert updated.full_path == f"{new_path}/game.state"
    # The orphaned bytes at the old location are cleaned up.
    mock_remove.assert_awaited_once_with(f"{platform.slug}/states/old_emu/game.state")


@contextmanager
def _kiosk_mode() -> Iterator[None]:
    """Both call sites of the setting, as a real KIOSK_MODE=true deploy sees it."""
    with (
        mock.patch("handler.auth.hybrid_auth.KIOSK_MODE", True),
        mock.patch("handler.auth.permissions.KIOSK_MODE", True),
    ):
        yield


@mock.patch("handler.asset_store.scan_state")
@mock.patch("handler.asset_store.fs_asset_handler.write_file")
def test_kiosk_mode_lets_logged_in_user_upload_state(
    mock_write_file: mock.MagicMock,
    mock_scan_state: mock.MagicMock,
    client: TestClient,
    viewer_access_token: str,
    rom: Rom,
    platform: Platform,
) -> None:
    mock_scan_state.return_value = State(
        file_name="game.state",
        file_name_no_tags="game",
        file_name_no_ext="game",
        file_extension="state",
        file_path=f"{platform.slug}/states",
        file_size_bytes=6.0,
    )

    with _kiosk_mode():
        response = client.post(
            f"/api/states?rom_id={rom.id}",
            files={"stateFile": ("game.state", b"STATE!", "application/octet-stream")},
            headers=bearer(viewer_access_token),
        )

    assert response.status_code == status.HTTP_200_OK
    assert mock_write_file.await_count == 1
    assert response.json()["file_name"] == "game.state"


def test_kiosk_mode_anonymous_visitor_cannot_upload_state(
    client: TestClient, rom: Rom
) -> None:
    with _kiosk_mode():
        response = client.post(
            f"/api/states?rom_id={rom.id}",
            files={"stateFile": ("game.state", b"STATE!", "application/octet-stream")},
        )

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_state_list_detail_and_rom_detail_send_the_content_hash(
    client: TestClient, access_token: str, rom: Rom, state: State
) -> None:
    content_hash = "a" * 32
    db_state_handler.update_state(state.id, {"content_hash": content_hash})

    listed = client.get(f"/api/states?rom_id={rom.id}", headers=bearer(access_token))
    single = client.get(f"/api/states/{state.id}", headers=bearer(access_token))
    rom_detail = client.get(f"/api/roms/{rom.id}", headers=bearer(access_token))

    assert listed.status_code == status.HTTP_200_OK
    assert [item["content_hash"] for item in listed.json()] == [content_hash]
    assert single.status_code == status.HTTP_200_OK
    assert single.json()["content_hash"] == content_hash
    assert rom_detail.status_code == status.HTTP_200_OK
    for key in ("user_states", "all_user_states"):
        assert [item["content_hash"] for item in rom_detail.json()[key]] == [
            content_hash
        ]


def test_uploaded_state_reports_its_content_hash(
    client: TestClient, access_token: str, rom: Rom, _isolated_assets_dir: Path
) -> None:
    data = b"STATE BYTES"

    uploaded = client.post(
        f"/api/states?rom_id={rom.id}&emulator=test_emulator",
        files={"stateFile": ("game.state", data, "application/octet-stream")},
        headers=bearer(access_token),
    )
    assert uploaded.status_code == status.HTTP_200_OK

    listed = client.get(f"/api/states?rom_id={rom.id}", headers=bearer(access_token))

    expected = hashlib.md5(data, usedforsecurity=False).hexdigest()
    assert uploaded.json()["content_hash"] == expected
    assert [item["content_hash"] for item in listed.json()] == [expected]


class TestRomIdsScope:
    def test_scopes_results_to_listed_roms(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        state: State,
        second_state: State,
    ) -> None:
        response = client.get(
            f"/api/states?rom_ids={rom.id}", headers=bearer(access_token)
        )

        assert response.status_code == status.HTTP_200_OK
        assert [item["id"] for item in response.json()] == [state.id]

    def test_accepts_repeated_ids(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        second_rom: Rom,
        state: State,
        second_state: State,
    ) -> None:
        response = client.get(
            f"/api/states?rom_ids={rom.id}&rom_ids={second_rom.id}",
            headers=bearer(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert {item["id"] for item in response.json()} == {state.id, second_state.id}

    def test_tolerates_duplicates(
        self, client: TestClient, access_token: str, rom: Rom, state: State
    ) -> None:
        response = client.get(
            f"/api/states?rom_ids={rom.id}&rom_ids={rom.id}",
            headers=bearer(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert [item["id"] for item in response.json()] == [state.id]

    def test_omitted_returns_all_states(
        self, client: TestClient, access_token: str, state: State, second_state: State
    ) -> None:
        response = client.get("/api/states", headers=bearer(access_token))

        assert response.status_code == status.HTTP_200_OK
        assert {item["id"] for item in response.json()} == {state.id, second_state.id}

    def test_narrows_to_the_intersection_with_rom_id(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        second_rom: Rom,
        state: State,
        second_state: State,
    ) -> None:
        response = client.get(
            f"/api/states?rom_id={rom.id}&rom_ids={second_rom.id}",
            headers=bearer(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == []

    def test_rejects_non_integer_ids(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.get(
            "/api/states?rom_ids=1&rom_ids=abc", headers=bearer(access_token)
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_rejects_non_positive_ids(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.get(
            "/api/states?rom_ids=1&rom_ids=0", headers=bearer(access_token)
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_rejects_scope_over_the_limit(
        self, client: TestClient, access_token: str
    ) -> None:
        rom_ids = "&".join(f"rom_ids={i}" for i in range(1, MAX_ROM_IDS_PER_QUERY + 2))

        response = client.get(f"/api/states?{rom_ids}", headers=bearer(access_token))

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@mock.patch(
    "handler.asset_store.fs_asset_handler.remove_file", new_callable=mock.AsyncMock
)
def test_delete_state_removes_file_and_screenshot(
    mock_remove: mock.AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    admin_user: User,
    state: State,
) -> None:
    make_screenshot(rom, admin_user, "test_state.png", file_size_bytes=3)

    response = client.post(
        "/api/states/delete",
        json={"states": [state.id]},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert db_state_handler.get_state_by_id(state.id) is None
    assert (
        db_screenshot_handler.get_screenshot(
            rom_id=rom.id,
            user_id=admin_user.id,
            file_name="test_state.state",
            file_name_no_ext="test_state",
        )
        is None
    )
    assert mock_remove.call_count == 2


class TestStateDeleteThumbnail:
    """Deleting a state takes its thumbnail only when nothing else shows it."""

    @pytest.fixture
    def screenshots_dir(self, _isolated_assets_dir: Path, platform: Platform) -> Path:
        path = _isolated_assets_dir / platform.slug / "screenshots"
        path.mkdir(parents=True)
        return path

    def _add_screenshot(
        self, rom: Rom, user: User, file_name: str, **fields: Any
    ) -> Screenshot:
        return make_screenshot(rom, user, file_name, file_size_bytes=3, **fields)

    def _delete(self, client: TestClient, token: str, state_id: int) -> Response:
        return client.post(
            "/api/states/delete", json={"states": [state_id]}, headers=bearer(token)
        )

    def test_a_thumbnail_a_save_still_shows_stays(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        admin_user: User,
        state: State,
        screenshots_dir: Path,
    ) -> None:
        make_save(rom, admin_user, "test_state.srm", file_size_bytes=1)
        thumbnail = self._add_screenshot(rom, admin_user, "test_state.png")
        (screenshots_dir / "test_state.png").write_bytes(b"PNG")

        response = self._delete(client, access_token, state.id)

        assert response.status_code == status.HTTP_200_OK
        assert db_screenshot_handler.get_screenshot_by_id(thumbnail.id) is not None
        assert (screenshots_dir / "test_state.png").read_bytes() == b"PNG"

    def test_a_gallery_screenshot_sharing_the_stem_stays(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        admin_user: User,
        state: State,
        screenshots_dir: Path,
    ) -> None:
        gallery = self._add_screenshot(
            rom, admin_user, "test_state.png", is_gallery=True
        )
        (screenshots_dir / "test_state.png").write_bytes(b"PNG")

        response = self._delete(client, access_token, state.id)

        assert response.status_code == status.HTTP_200_OK
        assert db_screenshot_handler.get_screenshot_by_id(gallery.id) is not None
        assert (screenshots_dir / "test_state.png").read_bytes() == b"PNG"

    def test_a_file_another_row_spells_differently_stays(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        admin_user: User,
        state: State,
        screenshots_dir: Path,
    ) -> None:
        variant = self._add_screenshot(rom, admin_user, "Test_state.png")
        # Newer, so the state resolves it whether or not lookups ignore case.
        thumbnail = self._add_screenshot(rom, admin_user, "test_state.png")
        (screenshots_dir / "test_state.png").write_bytes(b"PNG")
        # A second link stands in for a case-insensitive filesystem's alias.
        os.link(screenshots_dir / "test_state.png", screenshots_dir / "Test_state.png")

        response = self._delete(client, access_token, state.id)

        assert response.status_code == status.HTTP_200_OK
        assert db_screenshot_handler.get_screenshot_by_id(thumbnail.id) is None
        assert db_screenshot_handler.get_screenshot_by_id(variant.id) is not None
        assert (screenshots_dir / "test_state.png").read_bytes() == b"PNG"
        assert (screenshots_dir / "Test_state.png").read_bytes() == b"PNG"


class TestStateFavoritesAndLabels:
    """Owner-only annotations on a state: the star and the free-text labels."""

    def test_starring_and_unstarring_a_state_persists(
        self, client: TestClient, access_token: str, state: State
    ) -> None:
        response = client.put(
            f"/api/states/{state.id}/favorite",
            json={"is_favorite": True},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["is_favorite"] is True

        response = client.put(
            f"/api/states/{state.id}/favorite",
            json={"is_favorite": False},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["is_favorite"] is False

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.is_favorite is False

    def test_setting_state_labels_persists(
        self, client: TestClient, access_token: str, state: State
    ) -> None:
        response = client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["100% run", "before the boss"]},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["labels"] == ["100% run", "before the boss"]

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None
        assert refreshed.labels == ["100% run", "before the boss"]

    def test_setting_state_labels_replaces_the_previous_set(
        self, client: TestClient, access_token: str, state: State
    ) -> None:
        client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["100% run", "seed 42"]},
            headers=bearer(access_token),
        )

        response = client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["speedrun"]},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["labels"] == ["speedrun"]

        response = client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": []},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["labels"] == []

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.labels == []

    def test_state_labels_are_trimmed_and_blanks_dropped(
        self, client: TestClient, access_token: str, state: State
    ) -> None:
        response = client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["  100% run  ", "   ", "", "seed 42"]},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["labels"] == ["100% run", "seed 42"]

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.labels == ["100% run", "seed 42"]

    def test_state_labels_are_deduplicated_case_insensitively(
        self, client: TestClient, access_token: str, state: State
    ) -> None:
        response = client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["Run", "run", "RUN", "Seed"]},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_200_OK
        # The first spelling wins, and the order the client sent survives.
        assert response.json()["labels"] == ["Run", "Seed"]

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.labels == ["Run", "Seed"]

    def test_overlong_state_label_is_rejected(
        self, client: TestClient, access_token: str, state: State
    ) -> None:
        client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["seed 42"]},
            headers=bearer(access_token),
        )

        response = client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["ok", "x" * (ASSET_LABEL_MAX_LENGTH + 1)]},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

        # The request is rejected whole, so not even the valid label lands.
        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.labels == ["seed 42"]

    def test_too_many_state_labels_are_rejected(
        self, client: TestClient, access_token: str, state: State
    ) -> None:
        client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["seed 42"]},
            headers=bearer(access_token),
        )

        response = client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": [f"run {i}" for i in range(ASSET_LABELS_MAX + 1)]},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.labels == ["seed 42"]

    def test_annotating_a_state_leaves_updated_at_untouched(
        self, client: TestClient, access_token: str, state: State
    ) -> None:
        # Backdate the row: the column has second precision, so a stray touch
        # would otherwise be invisible within the same second.
        db_state_handler.update_state(
            state.id, {"updated_at": datetime(2020, 1, 1, tzinfo=timezone.utc)}
        )
        before = db_state_handler.get_state_by_id(state.id)
        assert before is not None
        stamp = before.updated_at

        client.put(
            f"/api/states/{state.id}/favorite",
            json={"is_favorite": True},
            headers=bearer(access_token),
        )
        client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["seed 42"]},
            headers=bearer(access_token),
        )
        client.put(
            f"/api/states/{state.id}/visibility",
            json={"is_public": True},
            headers=bearer(access_token),
        )

        # Annotating is not a write to the state's bytes, and the lists order
        # on `updated_at`.
        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None
        assert refreshed.updated_at == stamp
        assert refreshed.is_favorite is True
        assert refreshed.labels == ["seed 42"]
        assert refreshed.is_public is True

    def test_non_owner_cannot_star_a_state(
        self, client: TestClient, viewer_access_token: str, state: State
    ) -> None:
        response = client.put(
            f"/api/states/{state.id}/favorite",
            json={"is_favorite": True},
            headers=bearer(viewer_access_token),
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.is_favorite is False

    def test_non_owner_cannot_label_a_state(
        self,
        client: TestClient,
        access_token: str,
        viewer_access_token: str,
        state: State,
    ) -> None:
        client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["mine"]},
            headers=bearer(access_token),
        )

        response = client.put(
            f"/api/states/{state.id}/labels",
            json={"labels": ["not mine"]},
            headers=bearer(viewer_access_token),
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.labels == ["mine"]

    def test_starring_a_missing_state_returns_not_found(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.put(
            "/api/states/99999/favorite",
            json={"is_favorite": True},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_labelling_a_missing_state_returns_not_found(
        self, client: TestClient, access_token: str
    ) -> None:
        response = client.put(
            "/api/states/99999/labels",
            json={"labels": ["ghost"]},
            headers=bearer(access_token),
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND


@contextmanager
def _exact_screenshot_names() -> Iterator[None]:
    """Resolve screenshots by exact name, as PostgreSQL compares them."""

    def lookup(
        *,
        rom_id: int,
        user_id: int,
        file_name: str,
        file_name_no_ext: str | None = None,
        session: Session | None = None,
    ) -> Screenshot | None:
        names = {n for n in (file_name, file_name_no_ext) if n}
        with sync_session() as db:
            rows = db.scalars(
                select(Screenshot)
                .where(Screenshot.rom_id == rom_id, Screenshot.user_id == user_id)
                .order_by(Screenshot.id.desc())
            ).all()
        matches = [r for r in rows if names & {r.file_name, r.file_name_no_ext}]
        # The real lookup prefers a stem equal to the asset's whole name.
        matches.sort(key=lambda r: r.file_name_no_ext != file_name)
        return next(iter(matches), None)

    with mock.patch.object(db_screenshot_handler, "get_screenshot", side_effect=lookup):
        yield


class TestStateRename:
    """Renaming a state moves its file and keeps its screenshot bound."""

    @pytest.fixture
    def state_file(self, _isolated_assets_dir: Path, state: State) -> Path:
        path = _isolated_assets_dir / state.full_path
        path.parent.mkdir(parents=True)
        path.write_bytes(b"STATE_DATA")
        return path

    @pytest.fixture
    def thumbnail(
        self, _isolated_assets_dir: Path, rom: Rom, admin_user: User
    ) -> Screenshot:
        screenshot = make_screenshot(
            rom, admin_user, "test_state.png", file_size_bytes=3
        )
        path = _isolated_assets_dir / screenshot.file_path / screenshot.file_name
        path.parent.mkdir(parents=True)
        path.write_bytes(b"PNG")
        return screenshot

    @pytest.fixture
    def shared_save(self, rom: Rom, admin_user: User) -> Save:
        # Same stem as the state, so both resolve `test_state.png`.
        return make_save(rom, admin_user, "test_state.srm", file_size_bytes=1)

    def _rename(
        self, client: TestClient, token: str, state_id: int, file_name: str
    ) -> Response:
        return client.put(
            f"/api/states/{state_id}/file-name",
            json={"file_name": file_name},
            headers=bearer(token),
        )

    def test_renaming_moves_the_file_and_its_screenshot(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
    ) -> None:
        response = self._rename(client, access_token, state.id, "Before boss.state")

        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["file_name"] == "Before boss.state"
        assert body["file_name_no_ext"] == "Before boss"
        assert body["file_extension"] == "state"
        assert body["screenshot"]["file_name"] == "Before boss.png"

        assert not state_file.exists()
        assert (state_file.parent / "Before boss.state").read_bytes() == b"STATE_DATA"
        screenshots_dir = state_file.parents[2] / "screenshots"
        assert not (screenshots_dir / "test_state.png").exists()
        assert (screenshots_dir / "Before boss.png").read_bytes() == b"PNG"

        renamed = db_screenshot_handler.get_screenshot_by_id(thumbnail.id)
        assert renamed is not None and renamed.file_name_no_ext == "Before boss"

    def test_renaming_leaves_updated_at_untouched(
        self, client: TestClient, access_token: str, state: State, state_file: Path
    ) -> None:
        db_state_handler.update_state(
            state.id, {"updated_at": datetime(2020, 1, 1, tzinfo=timezone.utc)}
        )
        before = db_state_handler.get_state_by_id(state.id)
        assert before is not None

        response = self._rename(client, access_token, state.id, "renamed.state")
        assert response.status_code == status.HTTP_200_OK

        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None
        assert refreshed.updated_at == before.updated_at

    def test_name_is_sanitized(
        self, client: TestClient, access_token: str, state: State, state_file: Path
    ) -> None:
        response = self._rename(
            client, access_token, state.id, "../boss: phase 2.state"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["file_name"] == "boss- phase 2.state"
        assert (state_file.parent / "boss- phase 2.state").exists()

    def test_name_another_state_holds_is_a_conflict(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        admin_user: User,
        state: State,
        state_file: Path,
    ) -> None:
        # A different emulator's folder, so only the row makes the name taken.
        make_state(
            rom,
            admin_user,
            "Taken.state",
            emulator="other_emulator",
            file_path=f"{platform.slug}/states/other_emulator",
            file_size_bytes=2,
        )

        response = self._rename(client, access_token, state.id, "taken.state")

        assert response.status_code == status.HTTP_409_CONFLICT
        assert state_file.exists()
        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.file_name == "test_state.state"

    def test_name_binding_another_screenshot_is_a_conflict(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        screenshot: Screenshot,
    ) -> None:
        # Taking the stem would show that screenshot, and delete it with the state.
        response = self._rename(client, access_token, state.id, "test_screenshot.state")

        assert response.status_code == status.HTTP_409_CONFLICT
        assert state_file.exists()

    def test_gallery_screenshot_sharing_the_stem_stays_put(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
    ) -> None:
        db_screenshot_handler.update_screenshot(thumbnail.id, {"is_gallery": True})

        response = self._rename(client, access_token, state.id, "renamed.state")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["screenshot"] is None
        gallery = db_screenshot_handler.get_screenshot_by_id(thumbnail.id)
        assert gallery is not None and gallery.file_name == "test_state.png"

    def test_file_missing_from_disk_returns_not_found(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        _isolated_assets_dir: Path,
    ) -> None:
        response = self._rename(client, access_token, state.id, "renamed.state")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        refreshed = db_state_handler.get_state_by_id(state.id)
        assert refreshed is not None and refreshed.file_name == "test_state.state"

    def test_name_with_nothing_before_the_extension_is_rejected(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
    ) -> None:
        response = self._rename(client, access_token, state.id, ".state")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert state_file.exists()
        kept = db_screenshot_handler.get_screenshot_by_id(thumbnail.id)
        assert kept is not None and kept.file_name == "test_state.png"

    def test_blank_name_is_rejected(
        self, client: TestClient, access_token: str, state: State, state_file: Path
    ) -> None:
        response = self._rename(client, access_token, state.id, "   ")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert state_file.exists()

    def test_a_thumbnail_shared_with_a_save_is_copied_not_moved(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
        shared_save: Save,
    ) -> None:
        response = self._rename(client, access_token, state.id, "renamed.state")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["screenshot"]["file_name"] == "renamed.png"
        kept = db_screenshot_handler.get_screenshot_by_id(thumbnail.id)
        assert kept is not None and kept.file_name == "test_state.png"
        screenshots_dir = state_file.parents[2] / "screenshots"
        assert (screenshots_dir / "test_state.png").read_bytes() == b"PNG"
        assert (screenshots_dir / "renamed.png").read_bytes() == b"PNG"

    def test_a_shared_thumbnail_stays_when_the_stem_does(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
        shared_save: Save,
    ) -> None:
        response = self._rename(client, access_token, state.id, "test_state.st2")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["screenshot"]["id"] == thumbnail.id
        screenshots_dir = state_file.parents[2] / "screenshots"
        assert sorted(p.name for p in screenshots_dir.iterdir()) == ["test_state.png"]

    def test_a_case_only_rename_keeps_a_preview(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
        shared_save: Save,
    ) -> None:
        response = self._rename(client, access_token, state.id, "Test_state.state")

        assert response.status_code == status.HTTP_200_OK
        preview = response.json()["screenshot"]
        assert preview is not None
        screenshots_dir = state_file.parents[2] / "screenshots"
        assert (screenshots_dir / preview["file_name"]).read_bytes() == b"PNG"
        kept = db_screenshot_handler.get_screenshot_by_id(thumbnail.id)
        assert kept is not None and kept.file_name == "test_state.png"

    def test_a_case_only_rename_copies_a_shared_thumbnail_for_exact_lookups(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
        shared_save: Save,
    ) -> None:
        with _exact_screenshot_names():
            response = self._rename(client, access_token, state.id, "Test_state.state")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["screenshot"]["file_name"] == "Test_state.png"
        screenshots_dir = state_file.parents[2] / "screenshots"
        assert (screenshots_dir / "Test_state.png").read_bytes() == b"PNG"
        kept = db_screenshot_handler.get_screenshot_by_id(thumbnail.id)
        assert kept is not None and kept.file_name == "test_state.png"

    def test_a_folding_filesystem_gives_the_shared_file_a_second_row(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
        shared_save: Save,
    ) -> None:
        screenshots_dir = state_file.parents[2] / "screenshots"
        # A second link stands in for a case-insensitive filesystem's alias.
        os.link(screenshots_dir / "test_state.png", screenshots_dir / "Test_state.png")

        with _exact_screenshot_names():
            response = self._rename(client, access_token, state.id, "Test_state.state")

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["screenshot"]["file_name"] == "Test_state.png"
        assert sorted(p.name for p in screenshots_dir.iterdir()) == [
            "Test_state.png",
            "test_state.png",
        ]
        kept = db_screenshot_handler.get_screenshot_by_id(thumbnail.id)
        assert kept is not None and kept.file_name == "test_state.png"

    def test_a_failed_row_update_leaves_a_folded_shared_file(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
        shared_save: Save,
    ) -> None:
        screenshots_dir = state_file.parents[2] / "screenshots"
        os.link(screenshots_dir / "test_state.png", screenshots_dir / "Test_state.png")

        with (
            _exact_screenshot_names(),
            mock.patch(
                "handler.asset_store.db_state_handler.update_state",
                side_effect=RuntimeError("database gone"),
            ),
            pytest.raises(RuntimeError),
        ):
            self._rename(client, access_token, state.id, "Test_state.state")

        assert state_file.read_bytes() == b"STATE_DATA"
        # On a folding filesystem both names are the one file the save shows.
        assert (screenshots_dir / "Test_state.png").read_bytes() == b"PNG"
        assert (screenshots_dir / "test_state.png").read_bytes() == b"PNG"

    def test_a_failed_row_update_puts_the_files_back(
        self,
        client: TestClient,
        access_token: str,
        state: State,
        state_file: Path,
        thumbnail: Screenshot,
    ) -> None:
        with (
            mock.patch(
                "handler.asset_store.db_state_handler.update_state",
                side_effect=RuntimeError("database gone"),
            ),
            pytest.raises(RuntimeError),
        ):
            self._rename(client, access_token, state.id, "renamed.state")

        assert state_file.read_bytes() == b"STATE_DATA"
        assert not (state_file.parent / "renamed.state").exists()
        screenshots_dir = state_file.parents[2] / "screenshots"
        assert (screenshots_dir / "test_state.png").exists()
        assert not (screenshots_dir / "renamed.png").exists()
        # The thumbnail's row change rolled back with the state's.
        kept = db_screenshot_handler.get_screenshot_by_id(thumbnail.id)
        assert kept is not None and kept.file_name == "test_state.png"

    def test_non_owner_cannot_rename_a_state(
        self,
        client: TestClient,
        viewer_access_token: str,
        state: State,
        state_file: Path,
    ) -> None:
        db_state_handler.update_state(state.id, {"is_public": True})

        response = self._rename(client, viewer_access_token, state.id, "mine.state")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert state_file.exists()


def test_upload_state_over_255_bytes_rejected(
    client: TestClient, access_token: str, rom: Rom
) -> None:
    response = client.post(
        "/api/states",
        params={"rom_id": rom.id, "emulator": "retroarch"},
        files={
            "stateFile": ("あ" * 86 + ".state", b"state", "application/octet-stream")
        },
        headers=bearer(access_token),
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@mock.patch(
    "handler.asset_store.fs_asset_handler.write_file", new_callable=mock.AsyncMock
)
def test_add_state_rejects_a_screenshot_name_over_255_bytes_before_storing(
    mock_write: mock.AsyncMock, client: TestClient, access_token: str, rom: Rom
) -> None:
    response = client.post(
        "/api/states",
        params={"rom_id": rom.id},
        files={
            "stateFile": ("game.state", b"STATE!", "application/octet-stream"),
            "screenshotFile": ("あ" * 86 + ".png", b"png", "image/png"),
        },
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "255 bytes" in response.json()["detail"]
    mock_write.assert_not_awaited()


@mock.patch(
    "handler.asset_store.fs_asset_handler.write_file", new_callable=mock.AsyncMock
)
def test_update_state_rejects_a_screenshot_name_over_255_bytes_before_writing(
    mock_write: mock.AsyncMock, client: TestClient, access_token: str, state: State
) -> None:
    response = client.put(
        f"/api/states/{state.id}",
        files={
            "stateFile": (state.file_name, b"STATE!", "application/octet-stream"),
            "screenshotFile": ("あ" * 86 + ".png", b"png", "image/png"),
        },
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    mock_write.assert_not_awaited()


@mock.patch(
    "endpoints.states.fs_asset_handler.compute_content_hash",
    new_callable=mock.AsyncMock,
    return_value="a" * 32,
)
@mock.patch("endpoints.states.fs_asset_handler.write_file", new_callable=mock.AsyncMock)
def test_update_state_records_the_new_bytes_hash(
    _mock_write: mock.AsyncMock,
    _mock_hash: mock.AsyncMock,
    client: TestClient,
    access_token: str,
    admin_user: User,
    state: State,
) -> None:
    response = client.put(
        f"/api/states/{state.id}",
        files={"stateFile": (state.file_name, b"STATE!", "application/octet-stream")},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    updated = db_state_handler.get_state_by_id(state.id)
    assert updated is not None
    assert updated.content_hash == "a" * 32


class TestStateOriginDevice:
    @pytest.fixture
    def device(self, admin_user: User) -> Device:
        return db_device_handler.add_device(
            Device(id="state-origin-device", user_id=admin_user.id, name="Browser")
        )

    @mock.patch(
        "handler.asset_store.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    @mock.patch("handler.asset_store.scan_state", new_callable=mock.AsyncMock)
    def test_upload_records_the_device(
        self,
        mock_scan: mock.AsyncMock,
        _mock_write: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        platform: Platform,
        device: Device,
    ) -> None:
        mock_scan.return_value = State(
            file_name="game.state",
            file_name_no_tags="game",
            file_name_no_ext="game",
            file_extension="state",
            file_path=f"{platform.slug}/states",
            file_size_bytes=6,
        )

        response = client.post(
            f"/api/states?rom_id={rom.id}&device_id={device.id}",
            files={"stateFile": ("game.state", b"STATE!", "application/octet-stream")},
            headers=bearer(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["origin_device_id"] == device.id

    def test_upload_naming_another_users_device_is_refused(
        self, client: TestClient, access_token: str, rom: Rom, editor_user: User
    ) -> None:
        other = db_device_handler.add_device(
            Device(id="someone-elses", user_id=editor_user.id, name="Theirs")
        )

        response = client.post(
            f"/api/states?rom_id={rom.id}&device_id={other.id}",
            files={"stateFile": ("game.state", b"STATE!", "application/octet-stream")},
            headers=bearer(access_token),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.parametrize("names_device", [True, False])
    @mock.patch(
        "endpoints.states.fs_asset_handler.compute_content_hash",
        new_callable=mock.AsyncMock,
        return_value="a" * 32,
    )
    @mock.patch(
        "endpoints.states.fs_asset_handler.write_file", new_callable=mock.AsyncMock
    )
    def test_new_content_takes_the_writers_device(
        self,
        _mock_write: mock.AsyncMock,
        _mock_hash: mock.AsyncMock,
        client: TestClient,
        access_token: str,
        state: State,
        device: Device,
        names_device: bool,
    ) -> None:
        db_state_handler.update_state(state.id, {"origin_device_id": device.id})
        query = f"?device_id={device.id}" if names_device else ""

        response = client.put(
            f"/api/states/{state.id}{query}",
            files={"stateFile": (state.file_name, b"NEW", "application/octet-stream")},
            headers=bearer(access_token),
        )

        assert response.status_code == status.HTTP_200_OK
        expected = device.id if names_device else None
        assert response.json()["origin_device_id"] == expected
