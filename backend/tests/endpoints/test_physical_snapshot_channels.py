"""Snapshot channels on a physical game, which has no file and keys by its name."""

import io
import json
import uuid
import zipfile
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from httpx2 import Response
from tests._zipfile_shim import reload_zipfile
from tests.factories import make_metadata_only_rom, make_physical_rom
from tests.handler.snapshots.pushes import SRAM, md5
from tests.scan_rom_stubs import fake_scan_rom

from handler.database import (
    db_rom_handler,
    db_snapshot_handler,
    db_steam_library_handler,
)
from handler.database.base_handler import sync_session
from handler.snapshots.file_key import FileKey
from models.permission import HiddenEntity, PermEntity
from models.platform import Platform
from models.rom import Rom, RomFile
from models.user import User
from utils.memory_cards import content_hash_of_bytes

pytestmark = pytest.mark.usefixtures("_isolated_assets_dir")


@pytest.fixture
def physical(platform: Platform, admin_user: User) -> Rom:
    return make_physical_rom(platform, admin_user)


def push(client: TestClient, headers: dict[str, str], body: dict[str, Any]) -> Response:
    return client.post(
        "/api/snapshots",
        data={"manifest": json.dumps(body)},
        files={"save": ("hades.sav", SRAM)},
        headers=headers,
    )


def save_entry() -> dict[str, str]:
    return {"hash": md5(SRAM), "shape": "SINGLE", "format": "native"}


def first_push(client: TestClient, headers: dict[str, str], rom: Rom) -> dict[str, Any]:
    response = push(
        client,
        headers,
        {
            "rom_id": rom.id,
            "expected_current_id": None,
            "label": "default",
            "save": save_entry(),
        },
    )
    assert response.status_code == status.HTTP_201_CREATED, response.text
    body: dict[str, Any] = response.json()
    return body


def test_a_physical_game_takes_a_push_and_answers_a_repeat_as_unchanged(
    client: TestClient, headers: dict[str, str], physical: Rom
):
    first = first_push(client, headers, physical)

    again = push(
        client,
        headers,
        {
            "rom_id": physical.id,
            "channel_id": first["channel_id"],
            "expected_current_id": first["id"],
            "save": save_entry(),
        },
    )
    listed = client.get(
        "/api/channels", params={"rom_id": physical.id}, headers=headers
    ).json()
    content = client.get(first["save"]["download_path"], headers=headers)

    assert again.status_code == status.HTTP_200_OK, again.text
    assert again.json()["id"] == first["id"]
    assert [(c["id"], c["rom_id"], c["rom_file_id"]) for c in listed] == [
        (first["channel_id"], physical.id, None)
    ]
    assert content.content == SRAM


def test_a_push_is_refused_into_a_channel_of_the_same_name_on_another_platform(
    client: TestClient,
    headers: dict[str, str],
    other_platform: Platform,
    admin_user: User,
    physical: Rom,
):
    first = first_push(client, headers, physical)
    namesake = make_physical_rom(other_platform, admin_user)

    crossed = push(
        client,
        headers,
        {
            "rom_id": namesake.id,
            "channel_id": first["channel_id"],
            "expected_current_id": first["id"],
            "save": save_entry(),
        },
    )

    assert crossed.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, crossed.text
    assert "rom_id" in crossed.json()["detail"]


def test_a_physical_game_gets_a_channel_made_ahead_of_its_first_push(
    client: TestClient, headers: dict[str, str], physical: Rom
):
    created = client.post(
        "/api/channels",
        json={"rom_id": physical.id, "label": "Cloud"},
        headers=headers,
    )

    channel = db_snapshot_handler.get_channel(uuid.UUID(created.json()["id"]))
    assert created.status_code == status.HTTP_201_CREATED, created.text
    assert channel is not None
    assert FileKey.of_channel(channel) == FileKey.of_physical(physical)


def test_rom_id_is_refused_for_a_game_with_files_and_with_a_rom_file_id(
    client: TestClient, headers: dict[str, str], rom: Rom, physical: Rom
):
    game_file = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="game.sfc",
            file_path=rom.fs_path,
            file_size_bytes=8,
        )
    )
    body = {"expected_current_id": None, "label": "default", "save": save_entry()}

    with_files = push(client, headers, {**body, "rom_id": rom.id})
    both = push(
        client, headers, {**body, "rom_id": physical.id, "rom_file_id": game_file.id}
    )
    neither = client.post("/api/channels", json={"label": "x"}, headers=headers)
    feed = client.get("/api/channels", params={"rom_id": rom.id}, headers=headers)

    assert with_files.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "rom_file_id" in with_files.json()["detail"]["rom_id"]
    assert both.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert neither.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert feed.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_hidden_physical_game_answers_like_a_missing_one(
    client: TestClient,
    editor_headers: dict[str, str],
    editor_user: User,
    physical: Rom,
):
    with sync_session.begin() as session:
        session.add(
            HiddenEntity(
                entity=PermEntity.ROMS, entity_id=physical.id, user_id=editor_user.id
            )
        )

    seen = client.get(
        "/api/channels", params={"rom_id": physical.id}, headers=editor_headers
    )
    missing = client.get(
        "/api/channels", params={"rom_id": 999_999}, headers=editor_headers
    )

    assert seen.status_code == status.HTTP_404_NOT_FOUND
    assert missing.status_code == status.HTTP_404_NOT_FOUND
    assert seen.json() == missing.json()


def test_a_deleted_physical_game_comes_back_with_its_channel_when_added_again(
    client: TestClient, headers: dict[str, str], platform: Platform, physical: Rom
):
    first = first_push(client, headers, physical)
    db_rom_handler.delete_rom(physical.id)
    detached = db_snapshot_handler.get_channel(uuid.UUID(first["channel_id"]))

    with (
        patch("endpoints.roms.download_rom_resources", new_callable=AsyncMock),
        patch("endpoints.roms.scan_rom", side_effect=fake_scan_rom),
    ):
        readded = client.post(
            "/api/roms/physical",
            json={"platform_id": platform.id, "name": "Hades"},
            headers=headers,
        )

    channel = db_snapshot_handler.get_channel(uuid.UUID(first["channel_id"]))
    assert detached is not None and detached.rom_id is None
    assert readded.status_code == status.HTTP_200_OK, readded.text
    assert channel is not None and channel.rom_id == readded.json()["id"]
    assert [
        s["id"]
        for s in client.get(
            "/api/snapshots",
            params={"channel_id": first["channel_id"]},
            headers=headers,
        ).json()
    ] == [first["id"]]


def test_a_deleted_library_steam_game_comes_back_with_its_channel_when_imported_again(
    client: TestClient, headers: dict[str, str], platform: Platform, admin_user: User
):
    app_id = 1145360
    metadata_only = make_metadata_only_rom(platform, admin_user, app_id)
    first = first_push(client, headers, metadata_only)
    db_rom_handler.delete_rom(metadata_only.id)

    reimported = db_steam_library_handler.add_metadata_only_roms(
        [
            Rom(
                platform_id=platform.id,
                fs_name=metadata_only.fs_name,
                fs_path=metadata_only.fs_path,
                fs_size_bytes=0,
                name="Hades",
                steam_id=app_id,
                is_metadata_only=True,
            )
        ]
    )

    channel = db_snapshot_handler.get_channel(uuid.UUID(first["channel_id"]))
    assert channel is not None
    assert channel.rom_id == reimported.rom_ids[app_id]


def test_a_detached_channel_is_attached_to_a_physical_game_by_hand(
    client: TestClient,
    headers: dict[str, str],
    platform: Platform,
    admin_user: User,
    physical: Rom,
):
    first = first_push(client, headers, physical)
    db_rom_handler.delete_rom(physical.id)
    renamed = make_physical_rom(platform, admin_user, "Hades II")

    attached = client.post(
        f"/api/channels/{first['channel_id']}/attach",
        json={"rom_id": renamed.id},
        headers=headers,
    )

    channel = db_snapshot_handler.get_channel(uuid.UUID(first["channel_id"]))
    assert attached.status_code == status.HTTP_200_OK, attached.text
    assert channel is not None and channel.rom_id == renamed.id
    assert FileKey.of_channel(channel) == FileKey.of_physical(renamed)


def test_renaming_a_physical_games_file_name_keeps_its_channels(
    client: TestClient, headers: dict[str, str], physical: Rom
):
    first = first_push(client, headers, physical)

    renamed = db_rom_handler.update_rom(physical.id, {"fs_name": "Hades (2020)"})

    channel = db_snapshot_handler.get_channel(uuid.UUID(first["channel_id"]))
    listed = client.get(
        "/api/channels", params={"rom_id": physical.id}, headers=headers
    ).json()
    assert channel is not None
    assert FileKey.of_channel(channel) == FileKey.of_physical(renamed)
    assert [c["id"] for c in listed] == [first["channel_id"]]


def test_renaming_a_physical_game_to_a_deleted_ones_name_takes_its_channels(
    client: TestClient,
    headers: dict[str, str],
    platform: Platform,
    admin_user: User,
    physical: Rom,
):
    sequel = make_physical_rom(platform, admin_user, "Hades II")
    first = first_push(client, headers, sequel)
    db_rom_handler.delete_rom(sequel.id)

    db_rom_handler.update_rom(physical.id, {"fs_name": "Hades II"})

    channel = db_snapshot_handler.get_channel(uuid.UUID(first["channel_id"]))
    assert channel is not None and channel.rom_id == physical.id


def zipped(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_a_physical_games_folder_save_changed_only_in_an_rtc_file_is_new(
    client: TestClient, headers: dict[str, str], physical: Rom
):
    def push_folder(rtc: bytes, **fields: Any) -> Response:
        reload_zipfile()
        folder = zipped({"profile.sav": SRAM, "world.rtc": rtc})
        entry = {
            "hash": content_hash_of_bytes(folder),
            "shape": "FOLDER",
            "format": "native",
        }
        return client.post(
            "/api/snapshots",
            data={
                "manifest": json.dumps({"rom_id": physical.id, "save": entry, **fields})
            },
            files={"save": ("Hades.zip", folder)},
            headers=headers,
        )

    first = push_folder(b"run 1", expected_current_id=None, label="default")
    second = push_folder(
        b"run 2",
        channel_id=first.json()["channel_id"],
        expected_current_id=first.json()["id"],
    )

    assert first.status_code == status.HTTP_201_CREATED, first.text
    assert second.status_code == status.HTTP_201_CREATED, second.text


def test_a_physical_game_shares_no_channel_with_an_empty_file_of_its_name(
    rom: Rom, physical: Rom
):
    empty = RomFile(rom_id=rom.id, file_name=physical.fs_name, file_size_bytes=0)

    assert not FileKey.of_physical(physical).matches(FileKey.of_file(empty))


def test_physical_games_whose_names_differ_only_in_case_keep_their_own_channels(
    client: TestClient,
    headers: dict[str, str],
    platform: Platform,
    admin_user: User,
    physical: Rom,
):
    shouting = make_physical_rom(platform, admin_user, "HADES")
    first_push(client, headers, physical)

    listed = client.get(
        "/api/channels", params={"rom_id": shouting.id}, headers=headers
    ).json()

    assert listed == []


def test_a_game_with_files_has_no_physical_key(rom: Rom):
    with pytest.raises(ValueError, match="has files"):
        FileKey.of_physical(rom)


def test_a_steam_game_from_a_library_import_takes_a_push_by_its_id(
    client: TestClient, headers: dict[str, str], platform: Platform, admin_user: User
):
    metadata_only = make_metadata_only_rom(platform, admin_user)

    first = first_push(client, headers, metadata_only)
    listed = client.get(
        "/api/channels", params={"rom_id": metadata_only.id}, headers=headers
    ).json()

    assert [(c["id"], c["rom_id"], c["rom_file_id"]) for c in listed] == [
        (first["channel_id"], metadata_only.id, None)
    ]
