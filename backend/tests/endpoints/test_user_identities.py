"""Tests for `/api/user_identities` and optional save identity links."""

import asyncio
import hashlib

import httpx2
import pytest
from fastapi import status
from main import app
from tests.auth_helpers import hide, user_headers
from tests.factories import make_platform, make_rom, make_save, make_user_identity

import handler.user_identity_handler as identity_handler
from handler.database import db_save_handler, db_user_identity_handler
from handler.filesystem import fs_user_identity_handler
from handler.middleware.upload_size_middleware import UploadSizeLimitMiddleware
from models.permission import PermEntity
from models.user_identity import IDENTITY_NAME_MAX_LENGTH


def _post_identity(
    client, token, platform, file_name="identity.bin", content=b"IDENTITY", **params
):
    return client.post(
        "/api/user_identities",
        params={"platform_id": platform.id, **params},
        files={"file": (file_name, content, "application/octet-stream")},
        headers={"Authorization": f"Bearer {token}"},
    )


def _cap_identity_uploads(client, monkeypatch, max_size: int) -> None:
    app = client.app
    layer = app.middleware_stack or app.build_middleware_stack()
    app.middleware_stack = layer
    while layer is not None:
        if isinstance(layer, UploadSizeLimitMiddleware) and any(
            pattern.match("/api/user_identities") for pattern in layer.paths
        ):
            break
        layer = getattr(layer, "app", None)
    assert layer is not None, "No upload size limit guards /api/user_identities"
    monkeypatch.setattr(layer, "max_size", max_size)


@pytest.fixture
def identity_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_user_identity_handler, "base_path", tmp_path)
    return tmp_path


def test_user_identities_require_auth(client):
    response = client.get("/api/user_identities")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_identity_upload_download_and_replace_preserves_id(
    client, access_token, admin_user, platform, identity_dir
):
    first = _post_identity(client, access_token, platform, content=b"ONE")
    assert first.status_code == status.HTTP_200_OK
    body = first.json()
    identity_id = body["id"]
    assert body["user_id"] == admin_user.id
    assert body["platform_id"] == platform.id
    assert body["content_hash"] == hashlib.md5(b"ONE").hexdigest()

    listed = client.get(
        "/api/user_identities", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert listed.status_code == status.HTTP_200_OK
    assert [row["id"] for row in listed.json()] == [identity_id]

    downloaded = client.get(
        f"/api/user_identities/{identity_id}/content/identity.bin",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert downloaded.status_code == status.HTTP_200_OK
    assert downloaded.content == b"ONE"

    replaced = _post_identity(
        client, access_token, platform, file_name="identity.zip", content=b"TWO"
    )
    assert replaced.status_code == status.HTTP_200_OK
    assert replaced.json()["id"] == identity_id
    assert replaced.json()["content_hash"] == hashlib.md5(b"TWO").hexdigest()
    assert not any(identity_dir.rglob("identity.bin"))
    assert any(identity_dir.rglob("identity.zip"))


@pytest.mark.asyncio
async def test_concurrent_replacements_keep_bytes_and_metadata_consistent(
    client, access_token, platform, identity_dir, monkeypatch
):
    identity_id = _post_identity(client, access_token, platform).json()["id"]
    original_write = identity_handler._write_payload
    active = 0
    peak = 0

    async def monitored_write(*args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.05)
            return await original_write(*args, **kwargs)
        finally:
            active -= 1

    monkeypatch.setattr(identity_handler, "_write_payload", monitored_write)
    headers = {"Authorization": f"Bearer {access_token}"}

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as async_client:

        async def replace(content: bytes):
            return await async_client.post(
                "/api/user_identities",
                params={"platform_id": platform.id},
                files={"file": ("identity.bin", content, "application/octet-stream")},
                headers=headers,
            )

        responses = await asyncio.gather(replace(b"A" * 32), replace(b"B" * 48))

    assert [response.status_code for response in responses] == [200, 200]
    assert peak == 1

    stored = db_user_identity_handler.get_user_identity(identity_id)
    assert stored is not None
    downloaded = client.get(
        f"/api/user_identities/{identity_id}/content/identity.bin", headers=headers
    )
    assert downloaded.status_code == status.HTTP_200_OK
    assert stored.content_hash == hashlib.md5(downloaded.content).hexdigest()
    assert stored.file_size_bytes == len(downloaded.content)


def test_identity_owner_isolation(client, editor_user, admin_user, platform):
    identity = make_user_identity(admin_user, platform)
    other_headers = user_headers(editor_user)

    listed = client.get("/api/user_identities", headers=other_headers)
    assert listed.status_code == status.HTTP_200_OK
    assert listed.json() == []

    for path, method in [
        (f"/api/user_identities/{identity.id}", "get"),
        (f"/api/user_identities/{identity.id}/content/identity.bin", "get"),
        (f"/api/user_identities/{identity.id}", "put"),
        (f"/api/user_identities/{identity.id}", "delete"),
    ]:
        response = getattr(client, method)(path, headers=other_headers)
        assert response.status_code == status.HTTP_404_NOT_FOUND


def test_identity_viewer_can_upload(client, viewer_user, platform, identity_dir):
    response = _post_identity(
        client, user_headers(viewer_user)["Authorization"].split()[1], platform
    )
    assert response.status_code == status.HTTP_200_OK


def test_identity_rejects_overlong_filename_without_writing(
    client, access_token, admin_user, platform, identity_dir
):
    response = _post_identity(
        client, access_token, platform, file_name="x" * 1000 + ".bin"
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert db_user_identity_handler.list_user_identities(user_id=admin_user.id) == []
    assert not any(identity_dir.rglob("*"))


def test_identity_upload_is_capped_before_spooling(
    client, access_token, platform, identity_dir, monkeypatch
):
    _cap_identity_uploads(client, monkeypatch, 4)

    response = _post_identity(client, access_token, platform, content=b"x" * 64)

    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    assert response.json()["detail"].startswith("Request body exceeds")


def test_identity_update_is_capped_before_spooling(
    client, access_token, admin_user, platform, identity_dir, monkeypatch
):
    identity = make_user_identity(admin_user, platform)
    _cap_identity_uploads(client, monkeypatch, 4)

    response = client.put(
        f"/api/user_identities/{identity.id}",
        files={"file": ("identity.bin", b"x" * 64, "application/octet-stream")},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    assert response.json()["detail"].startswith("Request body exceeds")


def test_identity_default_name_is_bounded_before_upload(
    client, access_token, identity_dir
):
    long_platform = make_platform("long", custom_name="X" * 400)

    response = _post_identity(client, access_token, long_platform)

    assert response.status_code == status.HTTP_200_OK
    assert len(response.json()["name"]) == IDENTITY_NAME_MAX_LENGTH
    assert any(identity_dir.rglob("identity.bin"))


def test_identity_update_metadata_only_does_not_replace_payload(
    client, access_token, admin_user, platform
):
    identity = make_user_identity(admin_user, platform)
    response = client.put(
        f"/api/user_identities/{identity.id}",
        params={"name": "My console", "format_version": 2},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["name"] == "My console"
    assert response.json()["format_version"] == 2
    assert response.json()["file_name"] == identity.file_name
    assert response.json()["content_hash"] == identity.content_hash


def test_identity_save_tagging_is_owner_only_and_hidden_from_shared_saves(
    client, access_token, editor_user, admin_user, platform
):
    identity = make_user_identity(admin_user, platform)
    rom = make_rom(platform, "Halo")
    response = client.post(
        "/api/saves",
        params={"rom_id": rom.id, "identity_id": identity.id},
        files={"saveFile": ("game.sav", b"SAVE", "application/octet-stream")},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    save_id = response.json()["id"]
    assert response.json()["identity_id"] == identity.id

    replaced = client.post(
        "/api/saves",
        params={"rom_id": rom.id, "overwrite": True},
        files={"saveFile": ("game.sav", b"SAVE2", "application/octet-stream")},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert replaced.status_code == status.HTTP_200_OK
    assert replaced.json()["id"] == save_id
    assert replaced.json()["identity_id"] == identity.id

    db_save_handler.update_save(save_id, {"is_public": True})

    shared = client.get(f"/api/roms/{rom.id}", headers=user_headers(editor_user))
    assert shared.status_code == status.HTTP_200_OK
    assert shared.json()["all_user_saves"][0]["identity_id"] is None

    cleared = client.put(
        f"/api/saves/{save_id}",
        params={"identity_id": 0},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert cleared.status_code == status.HTTP_200_OK
    assert cleared.json()["identity_id"] is None
    persisted = db_save_handler.get_save_by_id(save_id)
    assert persisted is not None
    assert persisted.identity_id is None

    retagged = client.put(
        f"/api/saves/{save_id}",
        params={"identity_id": identity.id},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert retagged.status_code == status.HTTP_200_OK
    fetched = client.get(
        f"/api/saves/{save_id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert fetched.status_code == status.HTTP_200_OK
    assert fetched.json()["identity_id"] == identity.id


def test_repeated_slotted_upload_applies_identity_changes(
    client, access_token, admin_user, platform
):
    identity = make_user_identity(admin_user, platform)
    rom = make_rom(platform, "Halo")
    headers = {"Authorization": f"Bearer {access_token}"}

    def upload(identity_id=None):
        params = {"rom_id": rom.id, "slot": "main"}
        if identity_id is not None:
            params["identity_id"] = identity_id
        return client.post(
            "/api/saves",
            params=params,
            files={"saveFile": ("game.sav", b"SAVE", "application/octet-stream")},
            headers=headers,
        )

    created = upload()
    assert created.status_code == status.HTTP_200_OK
    save_id = created.json()["id"]

    tagged = upload(identity.id)
    assert tagged.status_code == status.HTTP_200_OK
    assert tagged.json()["identity_id"] == identity.id
    persisted = db_save_handler.get_save_by_id(save_id)
    assert persisted is not None
    assert persisted.identity_id == identity.id

    cleared = upload(0)
    assert cleared.status_code == status.HTTP_200_OK
    assert cleared.json()["identity_id"] is None
    persisted = db_save_handler.get_save_by_id(save_id)
    assert persisted is not None
    assert persisted.identity_id is None


def test_save_tagging_rejects_other_users_identity_and_platform_mismatch(
    client, access_token, editor_user, admin_user, platform
):
    identity = make_user_identity(admin_user, platform)
    rom = make_rom(platform, "Halo")
    response = client.post(
        "/api/saves",
        params={"rom_id": rom.id, "identity_id": identity.id},
        files={"saveFile": ("game.sav", b"SAVE", "application/octet-stream")},
        headers=user_headers(editor_user),
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND

    other_platform = make_platform("ps2")
    other_rom = make_rom(other_platform, "Halo")
    response = client.post(
        "/api/saves",
        params={"rom_id": other_rom.id, "identity_id": identity.id},
        files={"saveFile": ("game.sav", b"SAVE", "application/octet-stream")},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert other_platform.id != identity.platform_id


def test_identity_delete_clears_save_link_and_removes_payload(
    client, access_token, admin_user, platform, identity_dir
):
    identity = make_user_identity(admin_user, platform)
    payload_path = identity_dir / identity.full_path
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    payload_path.write_bytes(b"IDENTITY")
    rom = make_rom(platform, "Halo")
    save = make_save(rom, admin_user, "game.sav", identity_id=identity.id)

    response = client.delete(
        f"/api/user_identities/{identity.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert not any(identity_dir.rglob(identity.file_name))
    saved = db_save_handler.get_save_by_id(save.id)
    assert saved is not None
    assert saved.identity_id is None


def test_identity_hidden_platform_access_is_404(client, editor_user, platform):
    identity = make_user_identity(editor_user, platform)
    hide(PermEntity.PLATFORMS, platform.id, user_id=editor_user.id)
    headers = user_headers(editor_user)

    response = client.get(f"/api/user_identities/{identity.id}", headers=headers)
    assert response.status_code == status.HTTP_404_NOT_FOUND

    listed = client.get("/api/user_identities", headers=headers)
    assert listed.status_code == status.HTTP_200_OK
    assert listed.json() == []

    response = _post_identity(
        client, headers["Authorization"].split(" ", 1)[1], platform
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_identity_missing_payload_returns_404(
    client, access_token, admin_user, platform
):
    identity = make_user_identity(admin_user, platform, missing_from_fs=True)
    response = client.get(
        f"/api/user_identities/{identity.id}/content/identity.bin",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
