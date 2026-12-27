"""Tests for `/api/users/me/appdata`."""

import asyncio
import hashlib
import os

import pytest
from fastapi import status
from tests.auth_helpers import bearer
from tests.factories import make_rom, make_save

from config import APPDATA_MAX_USER_BYTES
from handler.database import db_save_handler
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


def test_revision_download_survives_replacement_and_delete(
    client, access_token, assets_dir
):
    _put(client, access_token)
    _put(client, access_token, content=b"TWO!")
    revision_url = (
        f"{URL}/argosy/movable.sed/revisions/{hashlib.md5(b'ONE').hexdigest()}"
    )

    response = client.get(revision_url, headers=bearer(access_token))
    assert response.status_code == status.HTTP_200_OK
    assert response.content == b"ONE"
    assert response.headers["etag"] == _etag(b"ONE")

    deleted = client.delete(f"{URL}/argosy/movable.sed", headers=bearer(access_token))
    assert deleted.status_code == status.HTTP_204_NO_CONTENT
    response = client.get(revision_url, headers=bearer(access_token))
    assert response.status_code == status.HTTP_200_OK
    assert response.content == b"ONE"

    not_modified = client.get(
        revision_url,
        headers={**bearer(access_token), "If-None-Match": _etag(b"ONE")},
    )
    assert not_modified.status_code == status.HTTP_304_NOT_MODIFIED


def test_revisions_are_private_and_hash_validated(
    client, access_token, viewer_access_token, assets_dir
):
    _put(client, access_token)
    revision_url = (
        f"{URL}/argosy/movable.sed/revisions/{hashlib.md5(b'ONE').hexdigest()}"
    )
    other = client.get(revision_url, headers=bearer(viewer_access_token))
    assert other.status_code == status.HTTP_404_NOT_FOUND

    invalid = client.get(
        f"{URL}/argosy/movable.sed/revisions/{'A' * 32}",
        headers=bearer(access_token),
    )
    assert invalid.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_revision_pruning_keeps_save_references(
    client, access_token, admin_user, platform, assets_dir, monkeypatch
):
    monkeypatch.setattr(app_data_module, "APP_DATA_MAX_REVISIONS", 2)
    monkeypatch.setattr(app_data_module, "APPDATA_MAX_REVISION_BYTES", 4)
    _put(client, access_token, path="argosy/key", content=b"aa")
    _put(client, access_token, path="argosy/key", content=b"bb")
    _put(client, access_token, path="argosy/key", content=b"cc")

    rom = make_rom(platform, "Test Game")
    make_save(rom, admin_user, "game.sav", appdata_hash=hashlib.md5(b"bb").hexdigest())
    response = _put(client, access_token, path="argosy/key", content=b"dd")

    revisions = [r async for r in fs_app_data_handler._revision_files(admin_user)]
    assert {r.content_hash for r in revisions} == {
        hashlib.md5(b"bb").hexdigest(),
        hashlib.md5(b"dd").hexdigest(),
    }

    response = client.get(
        f"{URL}/argosy/key/revisions/{hashlib.md5(b'bb').hexdigest()}",
        headers=bearer(access_token),
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.content == b"bb"


def test_referenced_revision_over_budget_does_not_overwrite_current(
    client, access_token, admin_user, platform, assets_dir, monkeypatch
):
    monkeypatch.setattr(app_data_module, "APPDATA_MAX_REVISION_BYTES", 1)
    rom = make_rom(platform, "Test Game")
    make_save(rom, admin_user, "game.sav", appdata_hash=hashlib.md5(b"aa").hexdigest())

    response = _put(client, access_token, path="argosy/a", content=b"aa")
    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    assert (
        client.get(f"{URL}/argosy/a", headers=bearer(access_token)).status_code
        == status.HTTP_404_NOT_FOUND
    )
    assert (
        client.get(
            f"{URL}/argosy/a/revisions/{hashlib.md5(b'aa').hexdigest()}",
            headers=bearer(access_token),
        ).status_code
        == status.HTTP_404_NOT_FOUND
    )


async def test_identical_content_is_deduplicated(
    client, access_token, admin_user, assets_dir
):
    _put(client, access_token, path="argosy/key", content=b"same")
    _put(client, access_token, path="argosy/key", content=b"same")
    revisions = [r async for r in fs_app_data_handler._revision_files(admin_user)]
    assert len(revisions) == 1
    assert revisions[0].content_hash == hashlib.md5(b"same").hexdigest()


async def test_replacement_only_unreferences_the_outgoing_key(
    client, access_token, admin_user, assets_dir, monkeypatch
):
    monkeypatch.setattr(app_data_module, "APPDATA_MAX_REVISION_BYTES", 8)
    _put(client, access_token, path="argosy/a", content=b"same")
    _put(client, access_token, path="argosy/z", content=b"same")
    same_hash = hashlib.md5(b"same").hexdigest()
    other_path = fs_app_data_handler._revision_file(
        admin_user, "argosy", "a", same_hash
    )
    os.utime(other_path, (1, 1))

    monkeypatch.setattr(app_data_module, "APPDATA_MAX_REVISION_BYTES", 7)
    response = _put(client, access_token, path="argosy/z", content=b"new")
    assert response.status_code == status.HTTP_200_OK

    revisions = [r async for r in fs_app_data_handler._revision_files(admin_user)]
    assert {(r.key, r.content_hash) for r in revisions} == {
        ("a", same_hash),
        ("z", hashlib.md5(b"new").hexdigest()),
    }
    other_revision = client.get(
        f"{URL}/argosy/a/revisions/{same_hash}", headers=bearer(access_token)
    )
    assert other_revision.status_code == status.HTTP_200_OK
    assert other_revision.content == b"same"


async def test_delete_all_removes_revisions(
    client, access_token, admin_user, assets_dir
):
    _put(client, access_token)
    await fs_app_data_handler.delete_all(admin_user)
    response = client.get(
        f"{URL}/argosy/movable.sed/revisions/{hashlib.md5(b'ONE').hexdigest()}",
        headers=bearer(access_token),
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_appdata_hashes_are_distinct_per_owner(
    client, access_token, admin_user, viewer_user, platform, assets_dir
):
    rom = make_rom(platform, "Test Game")
    make_save(rom, admin_user, "one.sav", appdata_hash="a" * 32)
    make_save(rom, admin_user, "two.sav", appdata_hash="b" * 32)
    make_save(rom, viewer_user, "other.sav", appdata_hash="c" * 32)

    assert db_save_handler.get_appdata_hashes(admin_user.id) == {"a" * 32, "b" * 32}


async def test_writes_serialize_across_handler_instances(
    admin_user, assets_dir, monkeypatch
):
    first = app_data_module.FSAppDataHandler(fs_asset_handler)
    second = app_data_module.FSAppDataHandler(fs_asset_handler)
    first_started, second_started, release = (asyncio.Event() for _ in range(3))
    first_usage = first._usage
    second_usage = second._usage

    async def slow_first(user):
        first_started.set()
        await release.wait()
        return await first_usage(user)

    async def note_second(user):
        second_started.set()
        return await second_usage(user)

    monkeypatch.setattr(first, "_usage", slow_first)
    monkeypatch.setattr(second, "_usage", note_second)
    first_write = asyncio.create_task(
        first.write(admin_user, "argosy", "first", b"one")
    )
    await asyncio.wait_for(first_started.wait(), 1)
    second_write = asyncio.create_task(
        second.write(admin_user, "argosy", "second", b"two")
    )
    try:
        await asyncio.sleep(0.05)
        second_blocked = not second_started.is_set()
    finally:
        release.set()
    await asyncio.wait_for(asyncio.gather(first_write, second_write), 2)

    assert second_blocked
    assert (
        await first.read_revision(
            admin_user, "argosy", "first", hashlib.md5(b"one").hexdigest()
        )
    ) is not None
    assert (
        await first.read_revision(
            admin_user, "argosy", "second", hashlib.md5(b"two").hexdigest()
        )
    ) is not None


@pytest.mark.parametrize("error_type", [OSError, asyncio.CancelledError])
async def test_failed_replacement_preserves_history(
    admin_user, assets_dir, monkeypatch, error_type
):
    await fs_app_data_handler.write(admin_user, "argosy", "key", b"old")
    monkeypatch.setattr(app_data_module, "APPDATA_MAX_REVISION_BYTES", len(b"old"))
    original_write = fs_app_data_handler._assets.write_file

    async def fail_current_write(file, path, filename=None):
        if filename == "key":
            raise error_type()
        return await original_write(file, path, filename)

    monkeypatch.setattr(fs_app_data_handler._assets, "write_file", fail_current_write)
    with pytest.raises(error_type):
        await fs_app_data_handler.write(admin_user, "argosy", "key", b"new")

    current = await fs_app_data_handler.read(admin_user, "argosy", "key")
    assert current is not None and current[0] == b"old"
    old_hash = hashlib.md5(b"old").hexdigest()
    old_revision = await fs_app_data_handler.read_revision(
        admin_user, "argosy", "key", old_hash
    )
    assert old_revision is not None and old_revision[0] == b"old"
    revisions = [r async for r in fs_app_data_handler._revision_files(admin_user)]
    assert [r.content_hash for r in revisions] == [old_hash]


async def test_failed_new_revision_rollback_removes_empty_dirs(
    admin_user, assets_dir, monkeypatch
):
    original_write = fs_app_data_handler._assets.write_file

    async def fail_current_write(file, path, filename=None):
        if filename == "fresh-key":
            raise OSError("disk full")
        return await original_write(file, path, filename)

    monkeypatch.setattr(fs_app_data_handler._assets, "write_file", fail_current_write)
    with pytest.raises(OSError, match="disk full"):
        await fs_app_data_handler.write(admin_user, "fresh-ns", "fresh-key", b"new")

    revision_root = fs_app_data_handler._revision_root(admin_user)
    assert not (revision_root / "fresh-ns").exists()


async def test_pruning_removes_empty_key_and_namespace_dirs(
    admin_user, assets_dir, monkeypatch
):
    monkeypatch.setattr(app_data_module, "APP_DATA_MAX_REVISIONS", 1)
    await fs_app_data_handler.write(admin_user, "old-ns", "old-key", b"old")
    old_hash = hashlib.md5(b"old").hexdigest()
    await fs_app_data_handler.delete(admin_user, "old-ns", "old-key")

    await fs_app_data_handler.write(admin_user, "new-ns", "new-key", b"new")

    revision_root = fs_app_data_handler._revision_root(admin_user)
    assert not (revision_root / "old-ns").exists()
    assert (
        await fs_app_data_handler.read_revision(
            admin_user, "old-ns", "old-key", old_hash
        )
    ) is None
