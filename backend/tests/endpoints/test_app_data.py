"""Tests for `/api/users/me/appdata`."""

import asyncio
import hashlib

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from httpx import Response
from tests.auth_helpers import bearer
from tests.factories import make_save

from config import APPDATA_MAX_USER_BYTES
from handler.assets.store import pin_app_data, release_app_data_pins
from handler.database import db_save_handler
from handler.filesystem import app_data_handler as app_data_module
from handler.filesystem import fs_app_data_handler, fs_asset_handler
from models.assets import Save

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


def _md5(content: bytes) -> str:
    return hashlib.md5(content).hexdigest()


def _etag(content: bytes) -> str:
    return f'"{_md5(content)}"'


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


PINNED_URL = "/api/users/me/appdata-pinned"


def _stamp(client: TestClient, token: str, save: Save, content: bytes) -> Response:
    return client.put(
        f"/api/saves/{save.id}",
        params={"appdata_hash": _md5(content)},
        headers=bearer(token),
    )


def _pinned(client: TestClient, token: str, content: bytes, **headers: str) -> Response:
    return client.get(
        f"{PINNED_URL}/{_md5(content)}", headers={**bearer(token), **headers}
    )


def test_a_stamped_save_pins_the_value_past_replace_and_delete(
    client, access_token, assets_dir, save
):
    _put(client, access_token, path="identity/3ds")
    assert _pinned(client, access_token, b"ONE").status_code == (
        status.HTTP_404_NOT_FOUND
    )

    assert _stamp(client, access_token, save, b"ONE").status_code == status.HTTP_200_OK
    _put(client, access_token, path="identity/3ds", content=b"TWO!")
    client.delete(f"{URL}/identity/3ds", headers=bearer(access_token))

    fetched = _pinned(client, access_token, b"ONE")
    assert fetched.status_code == status.HTTP_200_OK
    assert fetched.content == b"ONE"
    assert fetched.headers["etag"] == _etag(b"ONE")
    cached = _pinned(client, access_token, b"ONE", **{"If-None-Match": _etag(b"ONE")})
    assert cached.status_code == status.HTTP_304_NOT_MODIFIED


def test_an_uploaded_save_pins_the_value(client, access_token, assets_dir, rom):
    _put(client, access_token, path="identity/3ds")

    uploaded = client.post(
        "/api/saves",
        params={"rom_id": rom.id, "appdata_hash": _md5(b"ONE")},
        files={"saveFile": ("game.sav", b"SAVE", "application/octet-stream")},
        headers=bearer(access_token),
    )

    assert uploaded.status_code == status.HTTP_200_OK
    assert _pinned(client, access_token, b"ONE").content == b"ONE"


def test_a_hash_no_value_has_is_recorded_but_not_pinned(
    client, access_token, assets_dir, save
):
    stamped = _stamp(client, access_token, save, b"GONE")

    assert stamped.json()["appdata_hash"] == _md5(b"GONE")
    assert _pinned(client, access_token, b"GONE").status_code == (
        status.HTTP_404_NOT_FOUND
    )


def test_writes_alone_pin_nothing(client, access_token, assets_dir):
    _put(client, access_token)
    _put(client, access_token, content=b"TWO!")

    for content in (b"ONE", b"TWO!"):
        assert _pinned(client, access_token, content).status_code == (
            status.HTTP_404_NOT_FOUND
        )


def test_pinned_values_are_private(
    client, access_token, viewer_access_token, assets_dir, save
):
    _put(client, access_token)
    _stamp(client, access_token, save, b"ONE")

    other = _pinned(client, viewer_access_token, b"ONE")

    assert other.status_code == status.HTTP_404_NOT_FOUND


def test_pinned_rejects_a_value_that_is_not_an_md5(client, access_token, assets_dir):
    response = client.get(f"{PINNED_URL}/{'A' * 32}", headers=bearer(access_token))
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_deleting_the_last_save_with_the_hash_releases_the_pin(
    client, access_token, assets_dir, save, rom, admin_user
):
    other = make_save(rom, admin_user, "other.sav", file_size_bytes=1)
    _put(client, access_token)
    _stamp(client, access_token, save, b"ONE")
    _stamp(client, access_token, other, b"ONE")

    def delete(save_id: int) -> Response:
        return client.post(
            "/api/saves/delete", json={"saves": [save_id]}, headers=bearer(access_token)
        )

    assert delete(save.id).status_code == status.HTTP_200_OK
    assert _pinned(client, access_token, b"ONE").status_code == status.HTTP_200_OK

    assert delete(other.id).status_code == status.HTTP_200_OK
    assert _pinned(client, access_token, b"ONE").status_code == (
        status.HTTP_404_NOT_FOUND
    )


def test_a_new_pin_releases_the_ones_no_save_records(
    client, access_token, assets_dir, save
):
    _put(client, access_token)
    _stamp(client, access_token, save, b"ONE")
    _put(client, access_token, content=b"TWO!")

    _stamp(client, access_token, save, b"TWO!")

    assert _pinned(client, access_token, b"TWO!").content == b"TWO!"
    assert _pinned(client, access_token, b"ONE").status_code == (
        status.HTTP_404_NOT_FOUND
    )


def test_pins_past_the_limit_are_skipped(
    client, access_token, assets_dir, save, rom, admin_user, monkeypatch
):
    monkeypatch.setattr(app_data_module, "APPDATA_MAX_USER_BYTES", 5)
    other = make_save(rom, admin_user, "other.sav", file_size_bytes=1)
    _put(client, access_token, path="a/one", content=b"123")
    _stamp(client, access_token, save, b"123")
    _put(client, access_token, path="a/one", content=b"456")

    stamped = _stamp(client, access_token, other, b"456")

    assert stamped.json()["appdata_hash"] == _md5(b"456")
    assert _pinned(client, access_token, b"456").status_code == (
        status.HTTP_404_NOT_FOUND
    )
    assert _pinned(client, access_token, b"123").content == b"123"


async def test_a_save_stamped_during_a_release_keeps_its_pin(
    admin_user, assets_dir, save, monkeypatch
):
    await fs_app_data_handler.write(admin_user, "argosy", "key", b"data")
    assert await fs_app_data_handler.pin(admin_user, _md5(b"data"))
    started, resume = asyncio.Event(), asyncio.Event()
    unpin = fs_app_data_handler.unpin

    async def slow_unpin(user, content_hashes):
        started.set()
        await resume.wait()
        await unpin(user, content_hashes)

    monkeypatch.setattr(fs_app_data_handler, "unpin", slow_unpin)
    release = asyncio.create_task(release_app_data_pins(admin_user))
    await started.wait()
    db_save_handler.update_save(save.id, {"appdata_hash": _md5(b"data")}, touch=False)
    pin = asyncio.create_task(pin_app_data(admin_user, _md5(b"data")))
    # Long enough for an unserialized pin to see the copy the release is about to drop.
    await asyncio.wait({pin}, timeout=0.2)
    resume.set()
    await asyncio.gather(release, pin)

    assert await fs_app_data_handler.read_pinned(admin_user, _md5(b"data")) == b"data"


async def test_delete_all_removes_the_users_pins(admin_user, assets_dir):
    await fs_app_data_handler.write(admin_user, "argosy", "key", b"data")
    assert await fs_app_data_handler.pin(admin_user, _md5(b"data"))

    await fs_app_data_handler.delete_all(admin_user)

    assert await fs_app_data_handler.pinned_sizes(admin_user) == {}
