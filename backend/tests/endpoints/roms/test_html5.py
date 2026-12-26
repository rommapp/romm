from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from httpx2 import Response
from tests.auth_helpers import hide
from tests.factories import make_rom

from endpoints.roms import html5 as html5_endpoint
from handler import html5
from handler.database import db_rom_handler, db_user_handler
from handler.database.base_handler import sync_session
from models.permission import (
    PermAction,
    PermEntity,
    UserPermissionOverride,
)
from models.platform import Platform
from models.rom import Rom, RomFile
from models.user import User

PAGE = b"<!doctype html><head></head>"


def _make_game(library: Path, platform: Platform, name: str, *paths: str) -> Rom:
    rom = make_rom(platform, name, fs_extension="")
    for path in paths:
        folder, _, file_name = f"{rom.full_path}/{path}".rpartition("/")
        db_rom_handler.add_rom_file(
            RomFile(
                rom_id=rom.id, file_name=file_name, file_path=folder, file_size_bytes=1
            )
        )
        on_disk = library / folder / file_name
        on_disk.parent.mkdir(parents=True, exist_ok=True)
        on_disk.write_bytes(PAGE)
    return rom


def _make_lone_page(library: Path, platform: Platform, name: str) -> Rom:
    rom = make_rom(platform, name, fs_extension="html")
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name=rom.fs_name,
            file_path=rom.fs_path,
            file_size_bytes=1,
        )
    )
    on_disk = library / rom.full_path
    on_disk.parent.mkdir(parents=True, exist_ok=True)
    on_disk.write_bytes(PAGE)
    return rom


@pytest.fixture
def game(real_library: Path, platform: Platform) -> Rom:
    return _make_game(
        real_library,
        platform,
        "Hex GL",
        "index.html",
        "levels/index.html",
        "help/index.htm",
        "js/game.js",
        "data/level 1.json",
        "data/pack.js.gz",
    )


def _launch(client: TestClient, headers: dict[str, str], rom: Rom) -> str:
    response = client.post(f"/api/roms/{rom.id}/html5", headers=headers)
    assert response.status_code == status.HTTP_200_OK
    url = response.json()["url"]
    assert isinstance(url, str)
    return url


def _file(client: TestClient, url: str, path: str) -> Response:
    return client.get(f"{url.rpartition('/')[0]}/{path}")


def _revoke_emulation(user: User) -> None:
    with sync_session.begin() as s:
        s.add(
            UserPermissionOverride(
                user_id=user.id,
                entity=PermEntity.EMULATION,
                action=PermAction.READ,
                granted=False,
                own_only=False,
            )
        )


def test_the_page_is_served_sandboxed_without_a_sign_in(
    client: TestClient, headers, game: Rom
):
    response = client.get(_launch(client, headers, game))

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-type"] == "text/html"
    assert response.headers["content-security-policy"].startswith("sandbox ")
    assert response.content == html5.inject_bridge(PAGE)


@pytest.mark.parametrize("folder", ["levels/", "help/"])
def test_a_folder_path_serves_its_index(
    client: TestClient, headers, game: Rom, folder: str
):
    response = _file(client, _launch(client, headers, game), folder)

    assert response.status_code == status.HTTP_200_OK
    assert html5.BRIDGE_TAG in response.content


def test_a_fetched_page_is_served_unchanged(client: TestClient, headers, game: Rom):
    response = client.get(
        _launch(client, headers, game), headers={"Sec-Fetch-Dest": "empty"}
    )

    assert response.content == PAGE
    assert "Sec-Fetch-Dest" in response.headers["vary"]


def test_repeated_slashes_read_as_one(client: TestClient, headers, game: Rom):
    response = _file(client, _launch(client, headers, game), "/js//game.js")

    assert response.status_code == status.HTTP_200_OK


@pytest.mark.parametrize(
    ("path", "media_type"),
    [
        ("js/game.js", "text/javascript"),
        ("data/level 1.json", "application/json"),
        ("data/pack.js.gz", "application/octet-stream"),
    ],
)
def test_other_files_are_handed_to_nginx(
    client: TestClient, headers, game: Rom, path: str, media_type: str
):
    response = _file(client, _launch(client, headers, game), path)

    assert response.status_code == status.HTTP_200_OK
    # Without a charset, which would override the one the game's page declares.
    assert response.headers["content-type"] == media_type
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["x-accel-redirect"] == (
        f"/library/{game.full_path}/{path}".replace(" ", "%20")
    )


# Encoded because the client collapses plain dot segments before sending them.
@pytest.mark.parametrize("path", ["missing.js", "%2E%2E/other/index.html"])
def test_unknown_paths_are_not_found(client: TestClient, headers, game: Rom, path):
    response = _file(client, _launch(client, headers, game), path)

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_a_lone_page_is_served_by_name(
    client: TestClient, headers, real_library: Path, platform: Platform
):
    rom = _make_lone_page(real_library, platform, "2048")

    url = _launch(client, headers, rom)

    assert url.endswith(f"/{rom.fs_name}")
    assert client.get(url).status_code == status.HTTP_200_OK


def test_a_token_reads_only_its_own_game(
    client: TestClient, headers, real_library: Path, platform: Platform
):
    # Lone pages share a folder, so only the token tells the two games apart.
    rom = _make_lone_page(real_library, platform, "2048")
    other = _make_lone_page(real_library, platform, "Other")
    url = _launch(client, headers, rom)

    response = _file(
        client, url.replace(f"/roms/{rom.id}/", f"/roms/{other.id}/"), other.fs_name
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_a_rom_without_a_page_does_not_launch(
    client: TestClient, headers, real_library: Path, platform: Platform
):
    rom = _make_game(real_library, platform, "Flash", "game.swf")

    response = client.post(f"/api/roms/{rom.id}/html5", headers=headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_a_hidden_game_does_not_launch(
    client: TestClient, editor_headers, editor_user: User, game: Rom
):
    hide(PermEntity.ROMS, game.id, user_id=editor_user.id)

    response = client.post(f"/api/roms/{game.id}/html5", headers=editor_headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_launching_needs_the_emulation_read_grant(
    client: TestClient, editor_headers, editor_user: User, game: Rom
):
    _revoke_emulation(editor_user)

    response = client.post(f"/api/roms/{game.id}/html5", headers=editor_headers)

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_hiding_the_game_ends_a_launch(
    client: TestClient, editor_headers, editor_user: User, game: Rom
):
    url = _launch(client, editor_headers, game)
    hide(PermEntity.ROMS, game.id, user_id=editor_user.id)

    assert client.get(url).status_code == status.HTTP_404_NOT_FOUND


def test_revoking_the_grant_ends_a_launch(
    client: TestClient, editor_headers, editor_user: User, game: Rom
):
    url = _launch(client, editor_headers, game)
    _revoke_emulation(editor_user)

    assert client.get(url).status_code == status.HTTP_404_NOT_FOUND


def test_disabling_the_user_ends_a_launch(
    client: TestClient, editor_headers, editor_user: User, game: Rom
):
    url = _launch(client, editor_headers, game)
    db_user_handler.update_user(editor_user.id, {"enabled": False})

    assert client.get(url).status_code == status.HTTP_404_NOT_FOUND


def test_changing_the_password_ends_a_launch(
    client: TestClient, editor_headers, editor_user: User, game: Rom
):
    url = _launch(client, editor_headers, game)
    db_user_handler.update_user(editor_user.id, {"hashed_password": "changed"})

    assert client.get(url).status_code == status.HTTP_404_NOT_FOUND


# Read as URLs, these names are HTML, and nginx exempts a PDF from its sandbox.
@pytest.mark.parametrize(
    "path", ["data:text/html,x.pdf", "ab:c.html?x.pdf", "ab:c.html#x.pdf"]
)
def test_a_name_that_reads_as_a_url_keeps_its_own_type(
    client: TestClient, headers, real_library: Path, platform: Platform, path: str
):
    rom = _make_game(real_library, platform, "Trick", "index.html", path)

    response = _file(client, _launch(client, headers, rom), quote(path))

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-type"] == "application/pdf"


def test_is_not_found_while_disabled(mocker, client: TestClient, headers, game: Rom):
    url = _launch(client, headers, game)
    mocker.patch.object(html5_endpoint, "DISABLE_HTML5", True)

    launch = client.post(f"/api/roms/{game.id}/html5", headers=headers)

    assert launch.status_code == status.HTTP_404_NOT_FOUND
    assert client.get(url).status_code == status.HTTP_404_NOT_FOUND


def test_launching_requires_authentication(client: TestClient, game: Rom):
    response = client.post(f"/api/roms/{game.id}/html5")

    assert response.status_code in (
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
    )
