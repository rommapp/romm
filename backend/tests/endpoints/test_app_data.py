"""Tests for `/api/users/me/appdata`."""

import asyncio
import hashlib

import pytest
from fastapi import status
from tests.auth_helpers import bearer

from config import APPDATA_MAX_USER_BYTES
from handler.filesystem import app_data_handler as app_data_module
from handler.filesystem import fs_app_data_handler, fs_asset_handler

URL = "/api/users/me/appdata"


@pytest.fixture
def assets_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_asset_handler, "base_path", tmp_path)
    return tmp_path


def _put(client, token, path="argosy/movable.sed", content=b"ONE", **headers):
    return client.put(
        f"{URL}/{path}",
        content=content,
        headers={
            **bearer(token),
            "Content-Type": "application/octet-stream",
            **headers,
        },
    )


def _etag(content: bytes) -> str:
    return f'"{hashlib.md5(content).hexdigest()}"'


def test_requires_auth(client):
    assert client.get(URL).status_code == status.HTTP_401_UNAUTHORIZED
    assert client.get(f"{URL}/a/b").status_code == status.HTTP_401_UNAUTHORIZED


def test_put_get_list_round_trip(client, access_token, assets_dir):
    created = _put(client, access_token)
    assert created.status_code == status.HTTP_201_CREATED
    assert created.headers["etag"] == _etag(b"ONE")
    assert created.json()["namespace"] == "argosy"
    assert created.json()["key"] == "movable.sed"
    assert created.json()["size_bytes"] == 3

    replaced = _put(client, access_token, content=b"TWO!")
    assert replaced.status_code == status.HTTP_200_OK

    fetched = client.get(f"{URL}/argosy/movable.sed", headers=bearer(access_token))
    assert fetched.status_code == status.HTTP_200_OK
    assert fetched.content == b"TWO!"
    assert fetched.headers["content-type"] == "application/octet-stream"
    assert fetched.headers["etag"] == _etag(b"TWO!")

    _put(client, access_token, path="grout/config.json", content=b"{}")
    listed = client.get(URL, headers=bearer(access_token)).json()
    assert [(e["namespace"], e["key"]) for e in listed["entries"]] == [
        ("argosy", "movable.sed"),
        ("grout", "config.json"),
    ]
    assert listed["used_bytes"] == 6
    assert listed["max_bytes"] == APPDATA_MAX_USER_BYTES

    filtered = client.get(
        URL, params={"namespace": "grout"}, headers=bearer(access_token)
    ).json()
    assert [e["key"] for e in filtered["entries"]] == ["config.json"]
    assert filtered["used_bytes"] == 6


def test_if_none_match_returns_304(client, access_token, assets_dir):
    _put(client, access_token)
    response = client.get(
        f"{URL}/argosy/movable.sed",
        headers={**bearer(access_token), "If-None-Match": _etag(b"ONE")},
    )
    assert response.status_code == status.HTTP_304_NOT_MODIFIED
    assert response.content == b""


def test_conditional_writes(client, access_token, assets_dir):
    _put(client, access_token)

    stale = _put(client, access_token, content=b"X", **{"If-Match": _etag(b"OLD")})
    assert stale.status_code == status.HTTP_412_PRECONDITION_FAILED

    fresh = _put(client, access_token, content=b"X", **{"If-Match": _etag(b"ONE")})
    assert fresh.status_code == status.HTTP_200_OK

    exists = _put(client, access_token, content=b"Y", **{"If-None-Match": "*"})
    assert exists.status_code == status.HTTP_412_PRECONDITION_FAILED

    missing = _put(client, access_token, path="argosy/new", **{"If-Match": "*"})
    assert missing.status_code == status.HTTP_412_PRECONDITION_FAILED

    fetched = client.get(f"{URL}/argosy/movable.sed", headers=bearer(access_token))
    assert fetched.content == b"X"


def test_values_are_private(client, access_token, viewer_access_token, assets_dir):
    _put(client, access_token)
    other = client.get(f"{URL}/argosy/movable.sed", headers=bearer(viewer_access_token))
    assert other.status_code == status.HTTP_404_NOT_FOUND
    listed = client.get(URL, headers=bearer(viewer_access_token)).json()
    assert listed["entries"] == []


def test_delete(client, access_token, assets_dir):
    _put(client, access_token)
    stale = client.delete(
        f"{URL}/argosy/movable.sed",
        headers={**bearer(access_token), "If-Match": _etag(b"OLD")},
    )
    assert stale.status_code == status.HTTP_412_PRECONDITION_FAILED

    deleted = client.delete(f"{URL}/argosy/movable.sed", headers=bearer(access_token))
    assert deleted.status_code == status.HTTP_204_NO_CONTENT
    assert (
        client.get(
            f"{URL}/argosy/movable.sed", headers=bearer(access_token)
        ).status_code
        == status.HTTP_404_NOT_FOUND
    )
    again = client.delete(f"{URL}/argosy/movable.sed", headers=bearer(access_token))
    assert again.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize(
    "path",
    ["Argosy/key", "argosy/Key", ".hidden/key", "argosy/.romm_tmp_x", "a b/key"],
)
def test_invalid_names(client, access_token, assets_dir, path):
    response = _put(client, access_token, path=path)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_value_too_large(client, access_token, assets_dir):
    response = _put(
        client,
        access_token,
        content=b"x" * (app_data_module.APP_DATA_MAX_VALUE_BYTES + 1),
    )
    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE


def test_user_limit(client, access_token, assets_dir, monkeypatch):
    monkeypatch.setattr(app_data_module, "APPDATA_MAX_USER_BYTES", 5)
    assert _put(client, access_token, path="a/one", content=b"123").status_code == (
        status.HTTP_201_CREATED
    )
    full = _put(client, access_token, path="a/two", content=b"123")
    assert full.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    # Replacing a value only counts the difference.
    replaced = _put(client, access_token, path="a/one", content=b"12345")
    assert replaced.status_code == status.HTTP_200_OK


async def test_delete_all_removes_the_users_values(admin_user, assets_dir):
    await fs_app_data_handler.write(admin_user, "argosy", "key", b"data")
    await fs_app_data_handler.delete_all(admin_user)
    assert await fs_app_data_handler.list_entries(admin_user) == []


def test_entry_limit_counts_empty_values(client, access_token, assets_dir, monkeypatch):
    monkeypatch.setattr(app_data_module, "APP_DATA_MAX_USER_ENTRIES", 2)
    for key in ("one", "two"):
        assert _put(client, access_token, path=f"a/{key}", content=b"").status_code == (
            status.HTTP_201_CREATED
        )
    full = _put(client, access_token, path="a/three", content=b"")
    assert full.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    replaced = _put(client, access_token, path="a/one", content=b"x")
    assert replaced.status_code == status.HTTP_200_OK


async def test_delete_all_waits_for_a_write_in_progress(
    admin_user, assets_dir, monkeypatch
):
    started, release = asyncio.Event(), asyncio.Event()
    usage = fs_app_data_handler._usage

    async def slow_usage(user):
        started.set()
        await release.wait()
        return await usage(user)

    monkeypatch.setattr(fs_app_data_handler, "_usage", slow_usage)
    write = asyncio.create_task(
        fs_app_data_handler.write(admin_user, "argosy", "key", b"data")
    )
    await started.wait()
    delete = asyncio.create_task(fs_app_data_handler.delete_all(admin_user))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(write, delete)

    assert await fs_app_data_handler.list_entries(admin_user) == []
