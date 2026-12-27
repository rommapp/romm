from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from httpx2 import Response
from tests.auth_helpers import hide
from tests.factories import make_platform, make_rom

from config.config_manager import Config
from endpoints.roms import html5
from handler.database import db_rom_handler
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
def platform() -> Platform:
    return make_platform("browser")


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


def _get(
    client: TestClient, headers: dict[str, str], rom: Rom, path: str = ""
) -> Response:
    return client.get(f"/api/roms/{rom.id}/html5/{path}", headers=headers)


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


@pytest.fixture(autouse=True)
def enabled(mocker):
    mocker.patch.object(html5, "ENABLE_HTML5", True)


def _served_file(response: Response) -> str:
    assert response.status_code == status.HTTP_200_OK
    return unquote(response.headers["x-accel-redirect"])


def test_an_empty_path_serves_the_page_that_starts_the_game(
    client: TestClient, headers, game: Rom
):
    response = _get(client, headers, game)

    assert _served_file(response) == f"/library/{game.full_path}/index.html"
    # Without a charset, which would override the one the page declares.
    assert response.headers["content-type"] == "text/html"
    assert response.headers["content-security-policy"] == html5.CONTENT_SECURITY_POLICY


def test_a_lone_page_starts_itself(
    client: TestClient, headers, real_library: Path, platform: Platform
):
    rom = _make_lone_page(real_library, platform, "2048")

    assert _served_file(_get(client, headers, rom)) == f"/library/{rom.full_path}"
    assert _get(client, headers, rom, rom.fs_name).status_code == status.HTTP_200_OK


@pytest.mark.parametrize(
    ("folder", "index"), [("levels/", "index.html"), ("help/", "index.htm")]
)
def test_a_folder_path_serves_its_index(
    client: TestClient, headers, game: Rom, folder: str, index: str
):
    response = _get(client, headers, game, folder)

    assert _served_file(response) == f"/library/{game.full_path}/{folder}{index}"


def test_repeated_slashes_read_as_one(client: TestClient, headers, game: Rom):
    response = _get(client, headers, game, "/js//game.js")

    assert _served_file(response) == f"/library/{game.full_path}/js/game.js"


@pytest.mark.parametrize(
    ("path", "media_type"),
    [
        ("js/game.js", "text/javascript"),
        ("data/level 1.json", "application/json"),
        ("data/pack.js.gz", "application/octet-stream"),
    ],
)
def test_files_keep_their_type(
    client: TestClient, headers, game: Rom, path: str, media_type: str
):
    response = _get(client, headers, game, path)

    assert _served_file(response) == f"/library/{game.full_path}/{path}"
    assert response.headers["content-type"] == media_type


# Encoded because the client collapses plain dot segments before sending them.
@pytest.mark.parametrize("path", ["missing.js", "%2E%2E/other/index.html"])
def test_unknown_paths_are_not_found(client: TestClient, headers, game: Rom, path):
    assert _get(client, headers, game, path).status_code == status.HTTP_404_NOT_FOUND


def test_a_rom_without_a_page_is_not_found(
    client: TestClient, headers, real_library: Path, platform: Platform
):
    rom = _make_game(real_library, platform, "Flash", "game.swf")

    assert _get(client, headers, rom).status_code == status.HTTP_404_NOT_FOUND
    assert (
        _get(client, headers, rom, "game.swf").status_code == status.HTTP_404_NOT_FOUND
    )


@pytest.mark.parametrize("slug", ["flash", "snes"])
def test_a_page_on_another_platform_is_not_found(
    client: TestClient, headers, real_library: Path, slug: str
):
    rom = _make_game(real_library, make_platform(slug), "Hex GL", "index.html")

    for path in ("", "index.html"):
        response = _get(client, headers, rom, path)
        assert response.status_code == status.HTTP_404_NOT_FOUND


def test_a_platform_remapped_to_browser_is_served(
    mocker, client: TestClient, headers, real_library: Path
):
    config = Config(PLATFORMS_VERSIONS={"web": "browser"})
    mocker.patch.object(html5.cm, "get_config", return_value=config)
    rom = _make_game(real_library, make_platform("web"), "Hex GL", "index.html")

    assert _get(client, headers, rom).status_code == status.HTTP_200_OK


@pytest.mark.parametrize("path", ["", "index.html", "js/game.js"])
def test_a_direct_link_is_refused(client: TestClient, headers, game: Rom, path: str):
    response = _get(client, headers | {"Sec-Fetch-Dest": "document"}, game, path)

    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.parametrize("destination", ["iframe", "script", "empty"])
def test_the_player_and_its_game_are_served(
    client: TestClient, headers, game: Rom, destination: str
):
    response = _get(client, headers | {"Sec-Fetch-Dest": destination}, game)

    assert response.status_code == status.HTTP_200_OK


def test_needs_a_sign_in(client: TestClient, game: Rom):
    assert _get(client, {}, game).status_code == status.HTTP_401_UNAUTHORIZED


def test_needs_the_emulation_read_grant(
    client: TestClient, editor_headers, editor_user: User, game: Rom
):
    _revoke_emulation(editor_user)

    response = _get(client, editor_headers, game)

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_a_hidden_game_is_not_found(
    client: TestClient, editor_headers, editor_user: User, game: Rom
):
    hide(PermEntity.ROMS, game.id, user_id=editor_user.id)

    response = _get(client, editor_headers, game)

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_is_not_found_unless_enabled(mocker, client: TestClient, headers, game: Rom):
    mocker.patch.object(html5, "ENABLE_HTML5", False)

    assert _get(client, headers, game).status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize(
    ("paths", "entry"),
    [
        (["about.html", "Index.HTML", "js/index.html"], "Index.HTML"),
        (["index.htm", "index.html"], "index.html"),
        (["b.html", "a.html"], "a.html"),
        (["docs/index.html", "game.js"], None),
    ],
)
def test_finds_the_page_that_starts_the_game(paths: list[str], entry: str | None):
    assert html5.find_entry(paths) == entry
