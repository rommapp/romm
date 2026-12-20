"""Tests for `/api/platforms/{id}/identity`."""

import hashlib

import pytest
from fastapi import status
from tests.auth_helpers import bearer, hide

from handler.database import db_user_identity_handler
from handler.filesystem import fs_asset_handler
from models.permission import PermEntity


@pytest.fixture
def assets_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_asset_handler, "base_path", tmp_path)
    return tmp_path


def _upload(client, token, platform_id, file_name="movable.sed", content=b"ONE"):
    return client.put(
        f"/api/platforms/{platform_id}/identity",
        files={"file": (file_name, content, "application/octet-stream")},
        headers=bearer(token),
    )


def test_identity_requires_auth(client, platform):
    response = client.get(f"/api/platforms/{platform.id}/identity")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_upload_then_read_and_download(client, access_token, platform, assets_dir):
    uploaded = _upload(client, access_token, platform.id)
    assert uploaded.status_code == status.HTTP_200_OK
    body = uploaded.json()
    assert body["platform_id"] == platform.id
    assert body["file_name"] == "movable.sed"
    assert body["file_size_bytes"] == 3
    assert body["content_hash"] == hashlib.md5(b"ONE").hexdigest()

    details = client.get(
        f"/api/platforms/{platform.id}/identity", headers=bearer(access_token)
    )
    assert details.status_code == status.HTTP_200_OK
    assert details.json() == body

    content = client.get(
        f"/api/platforms/{platform.id}/identity/content",
        headers=bearer(access_token),
    )
    assert content.status_code == status.HTTP_200_OK
    assert content.content == b"ONE"
    assert "movable.sed" in content.headers["content-disposition"]
    assert content.headers["content-type"] == "application/octet-stream"


def test_replace_overwrites_payload_and_keeps_created_at(
    client, access_token, platform, assets_dir
):
    first = _upload(client, access_token, platform.id).json()
    second = _upload(
        client, access_token, platform.id, file_name="otp.bin", content=b"TWO!"
    ).json()

    assert second["file_name"] == "otp.bin"
    assert second["content_hash"] == hashlib.md5(b"TWO!").hexdigest()
    assert second["created_at"] == first["created_at"]
    content = client.get(
        f"/api/platforms/{platform.id}/identity/content",
        headers=bearer(access_token),
    )
    assert content.content == b"TWO!"
    assert len([p for p in assets_dir.rglob("*") if p.is_file()]) == 1


def test_identity_is_private_to_its_owner(
    client, access_token, viewer_access_token, viewer_user, platform, assets_dir
):
    _upload(client, access_token, platform.id)

    for path in ("identity", "identity/content"):
        response = client.get(
            f"/api/platforms/{platform.id}/{path}",
            headers=bearer(viewer_access_token),
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND
    response = client.delete(
        f"/api/platforms/{platform.id}/identity", headers=bearer(viewer_access_token)
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND

    _upload(client, viewer_access_token, platform.id, content=b"MINE")
    response = client.get(
        f"/api/platforms/{platform.id}/identity/content",
        headers=bearer(access_token),
    )
    assert response.content == b"ONE"
    assert db_user_identity_handler.get_identity(viewer_user.id, platform.id)


def test_delete_removes_row_and_file(
    client, access_token, admin_user, platform, assets_dir
):
    _upload(client, access_token, platform.id)

    response = client.delete(
        f"/api/platforms/{platform.id}/identity", headers=bearer(access_token)
    )
    assert response.status_code == status.HTTP_200_OK
    assert db_user_identity_handler.get_identity(admin_user.id, platform.id) is None
    assert not [p for p in assets_dir.rglob("*") if p.is_file()]

    again = client.delete(
        f"/api/platforms/{platform.id}/identity", headers=bearer(access_token)
    )
    assert again.status_code == status.HTTP_404_NOT_FOUND


def test_missing_payload_file_answers_404(client, access_token, platform, assets_dir):
    _upload(client, access_token, platform.id)
    for payload in [p for p in assets_dir.rglob("*") if p.is_file()]:
        payload.unlink()

    response = client.get(
        f"/api/platforms/{platform.id}/identity/content",
        headers=bearer(access_token),
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_hidden_platform_answers_like_a_missing_one(
    client, viewer_access_token, viewer_user, platform, assets_dir
):
    _upload(client, viewer_access_token, platform.id)
    hide(PermEntity.PLATFORMS, platform.id, user_id=viewer_user.id)

    assert (
        _upload(client, viewer_access_token, platform.id).status_code
        == status.HTTP_404_NOT_FOUND
    )
    for path in ("identity", "identity/content"):
        response = client.get(
            f"/api/platforms/{platform.id}/{path}",
            headers=bearer(viewer_access_token),
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND
    response = client.delete(
        f"/api/platforms/{platform.id}/identity", headers=bearer(viewer_access_token)
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert db_user_identity_handler.get_identity(viewer_user.id, platform.id)


def test_upload_rejects_an_invalid_file_name(
    client, access_token, platform, assets_dir
):
    response = _upload(client, access_token, platform.id, file_name="..")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
