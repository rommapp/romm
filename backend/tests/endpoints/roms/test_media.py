from pathlib import Path

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.auth_helpers import bearer, hide
from tests.factories import make_rom

from handler.database import db_rom_handler
from handler.database.base_handler import sync_session
from handler.filesystem import fs_resource_handler
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom, RomFile, RomFileCategory
from models.user import User


@pytest.fixture
def resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)
    return tmp_path


def _store(resources: Path, relative_path: str, size: int) -> str:
    target = resources / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"x" * size)
    return relative_path


@pytest.fixture
def media_rom(platform: Platform, resources: Path) -> Rom:
    rom = make_rom(
        platform,
        "media_rom",
        fs_extension="",
        path_cover_l=_store(resources, "roms/1/1/cover/big.png", 2048),
        ss_metadata={"box3d_path": _store(resources, "roms/1/1/box3d/ss.png", 100)},
        gamelist_metadata={
            "box3d_path": _store(resources, "roms/1/1/box3d/gl.png", 200)
        },
    )
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="boxart.png",
            file_path=f"{rom.fs_path}/{rom.fs_name}",
            file_size_bytes=4096,
            last_modified=1700000000.0,
        )
    )
    return rom


def test_lists_the_media_romm_shows_by_default(
    client: TestClient, access_token: str, platform: Platform, media_rom: Rom
) -> None:
    response = client.get(
        "/api/roms/media",
        headers=bearer(access_token),
        params={"platform_id": platform.id},
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert (body["total"], body["limit"], body["offset"]) == (1, 50, 0)
    [item] = body["items"]
    assert item["rom_id"] == media_rom.id
    assert item["total_bytes"] == 2048 + 100 + 4096
    assert [(m["type"], m["source"], m["size_bytes"]) for m in item["media"]] == [
        ("cover_large", "romm", 2048),
        ("box3d", "ss", 100),
        ("image", "library", 4096),
    ]


def test_include_shadowed_adds_the_copies_romm_does_not_show(
    client: TestClient, access_token: str, media_rom: Rom
) -> None:
    response = client.get(
        "/api/roms/media",
        headers=bearer(access_token),
        params={"rom_ids": [media_rom.id], "include_shadowed": True},
    )

    assert response.status_code == status.HTTP_200_OK
    [item] = response.json()["items"]
    assert [(m["source"], m["shadowed"]) for m in item["media"]] == [
        ("romm", False),
        ("ss", False),
        ("gamelist", True),
        ("library", False),
    ]
    assert item["total_bytes"] == 2048 + 100 + 200 + 4096


def test_pages_through_roms_in_id_order(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
) -> None:
    second = make_rom(platform, "second")

    response = client.get(
        "/api/roms/media",
        headers=bearer(access_token),
        params={"platform_id": platform.id, "limit": 1, "offset": 1},
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["total"] == 2
    assert [i["rom_id"] for i in body["items"]] == [second.id]
    assert body["items"][0] == {"rom_id": second.id, "total_bytes": 0, "media": []}


def test_rom_ids_and_platform_id_narrow_each_other(
    client: TestClient,
    access_token: str,
    rom: Rom,
    other_platform: Platform,
) -> None:
    other = make_rom(other_platform, "elsewhere")

    response = client.get(
        "/api/roms/media",
        headers=bearer(access_token),
        params={"rom_ids": [rom.id, other.id], "platform_id": other_platform.id},
    )

    assert response.status_code == status.HTTP_200_OK
    assert [i["rom_id"] for i in response.json()["items"]] == [other.id]


def test_hidden_roms_are_left_out(
    client: TestClient,
    viewer_access_token: str,
    viewer_user: User,
    rom: Rom,
    second_rom: Rom,
) -> None:
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    response = client.get(
        "/api/roms/media",
        headers=bearer(viewer_access_token),
        params={"rom_ids": [rom.id, second_rom.id]},
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["total"] == 1
    assert [i["rom_id"] for i in body["items"]] == [second_rom.id]


def test_a_scope_is_required(client: TestClient, access_token: str) -> None:
    response = client.get("/api/roms/media", headers=bearer(access_token))

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_requires_auth(client: TestClient, rom: Rom) -> None:
    response = client.get("/api/roms/media", params={"rom_ids": [rom.id]})

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_library_media_loads_only_top_level_images_and_videos(
    platform: Platform,
) -> None:
    rom = make_rom(platform, "folder_rom", fs_extension="")
    folder = f"{rom.fs_path}/{rom.fs_name}"
    files = [
        RomFile(file_name="cover.PNG", file_path=folder),
        RomFile(file_name="trailer.mp4", file_path=folder),
        RomFile(file_name="game.bin", file_path=folder),
        RomFile(file_name="cutscene.mp4", file_path=f"{folder}/content/Movie"),
        RomFile(file_name="gone.png", file_path=folder, missing_from_fs=True),
    ]
    for file in files:
        file.rom_id = rom.id
        file.file_size_bytes = 1
        db_rom_handler.add_rom_file(file)

    with sync_session.begin() as session:
        loaded = db_rom_handler.get_library_media_files_for_roms(
            [rom.id], session=session
        )

    assert sorted(f.file_name for f in loaded[rom.id]) == ["cover.PNG", "trailer.mp4"]


def test_rom_details_list_the_artwork_romm_shows(
    client: TestClient, access_token: str, media_rom: Rom
) -> None:
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=media_rom.id,
            file_name="shot.png",
            file_path=f"{media_rom.fs_path}/{media_rom.fs_name}",
            file_size_bytes=1,
            category=RomFileCategory.SCREENSHOT,
        )
    )

    response = client.get(f"/api/roms/{media_rom.id}", headers=bearer(access_token))

    assert response.status_code == status.HTTP_200_OK
    artwork = response.json()["resolved_artwork"]
    assert [(a["slot"], a["is_video"], a["file_name"]) for a in artwork] == [
        ("cover", False, None),
        ("box3d", False, None),
        ("file", False, "boxart.png"),
    ]
    assert artwork[1]["url"].startswith(
        "/assets/romm/resources/roms/1/1/box3d/ss.png?ts="
    )


def test_the_hero_is_served_as_its_own_slot(
    client: TestClient, access_token: str, media_rom: Rom
) -> None:
    db_rom_handler.update_rom(media_rom.id, {"path_hero": "roms/1/1/hero/hero.png"})

    response = client.get(f"/api/roms/{media_rom.id}", headers=bearer(access_token))

    artwork = {a["slot"]: a["url"] for a in response.json()["resolved_artwork"]}
    assert list(artwork)[:2] == ["cover", "hero"]
    assert artwork["hero"].startswith(
        "/assets/romm/resources/roms/1/1/hero/hero.png?ts="
    )
