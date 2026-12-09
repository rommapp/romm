import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from tests.factories import make_rom

from endpoints.roms import easyrpg
from handler.database import db_rom_handler
from handler.database.base_handler import sync_session
from handler.easyrpg import easyrpg_handler
from models.permission import (
    HiddenEntity,
    PermAction,
    PermEntity,
    UserPermissionOverride,
)
from models.platform import Platform
from models.rom import Rom, RomFile
from models.user import User


def _make_game(admin_user: User, platform: Platform, *paths: str) -> Rom:
    rom = make_rom(platform, "Yume Nikki", fs_extension="")
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)
    for path in paths:
        folder, _, name = f"{rom.full_path}/{path}".rpartition("/")
        db_rom_handler.add_rom_file(
            RomFile(rom_id=rom.id, file_name=name, file_path=folder, file_size_bytes=1)
        )
    return rom


@pytest.fixture
def game(admin_user: User, platform: Platform) -> Rom:
    return _make_game(admin_user, platform, "RPG_RT.ldb", "Music/Town.mid")


@pytest.fixture
def rtp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        easyrpg_handler.__dict__, "rtp_files", {"Music": ["Battle 1.mid"]}
    )


def test_index_maps_the_games_files(
    client: TestClient, headers: dict[str, str], game: Rom, rtp: None
) -> None:
    response = client.get(f"/api/roms/{game.id}/easyrpg/index.json", headers=headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["cache-control"] == "no-store"
    cache = response.json()["cache"]
    assert cache["rpg_rt.ldb"] == "RPG_RT.ldb"
    assert cache["music"]["town"] == "Town.mid"
    assert cache["music"]["戦闘1"] == "Battle 1.mid"


def test_game_files_are_handed_to_nginx(
    client: TestClient, headers: dict[str, str], game: Rom
) -> None:
    response = client.get(
        f"/api/roms/{game.id}/easyrpg/Music/Town.mid", headers=headers
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["x-accel-redirect"] == (
        f"/library/{game.full_path}/Music/Town.mid".replace(" ", "%20")
    )


def test_rtp_files_are_served_from_the_player_assets(
    client: TestClient, headers: dict[str, str], game: Rom, rtp: None
) -> None:
    response = client.get(
        f"/api/roms/{game.id}/easyrpg/Music/Battle 1.mid", headers=headers
    )

    assert response.status_code == status.HTTP_200_OK
    assert (
        response.headers["x-accel-redirect"]
        == "/assets/easyrpg/rtp/Music/Battle%201.mid"
    )


# Encoded, or the client collapses the dot segments before the route sees them.
@pytest.mark.parametrize("path", ["Music/Missing.mid", "%2E%2E/other/RPG_RT.ldb"])
def test_unknown_paths_are_not_found(
    client: TestClient, headers: dict[str, str], game: Rom, path: str
) -> None:
    response = client.get(f"/api/roms/{game.id}/easyrpg/{path}", headers=headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "File not found"


def test_a_folder_without_a_game_database_is_not_found(
    client: TestClient, headers: dict[str, str], admin_user: User, platform: Platform
) -> None:
    rom = _make_game(admin_user, platform, "game.bin")

    response = client.get(f"/api/roms/{rom.id}/easyrpg/index.json", headers=headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_a_hidden_game_is_not_found(
    client: TestClient, editor_headers: dict[str, str], editor_user: User, game: Rom
) -> None:
    with sync_session.begin() as s:
        s.add(
            HiddenEntity(
                entity=PermEntity.ROMS, entity_id=game.id, user_id=editor_user.id
            )
        )

    response = client.get(
        f"/api/roms/{game.id}/easyrpg/index.json", headers=editor_headers
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize(
    "own_only, expected",
    [(False, status.HTTP_403_FORBIDDEN), (True, status.HTTP_200_OK)],
    ids=["revoked", "own-only"],
)
def test_needs_the_emulation_read_grant(
    client: TestClient,
    editor_headers: dict[str, str],
    editor_user: User,
    game: Rom,
    own_only: bool,
    expected: int,
) -> None:
    """The player is the only reader, and a game it runs counts as the user's own."""
    with sync_session.begin() as s:
        s.add(
            UserPermissionOverride(
                user_id=editor_user.id,
                entity=PermEntity.EMULATION,
                action=PermAction.READ,
                granted=own_only,
                own_only=own_only,
            )
        )

    response = client.get(
        f"/api/roms/{game.id}/easyrpg/index.json", headers=editor_headers
    )

    assert response.status_code == expected


def test_is_not_found_while_disabled(
    mocker: MockerFixture, client: TestClient, headers: dict[str, str], game: Rom
) -> None:
    mocker.patch.object(easyrpg, "DISABLE_EASYRPG", True)

    response = client.get(f"/api/roms/{game.id}/easyrpg/index.json", headers=headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_requires_authentication(client: TestClient, game: Rom) -> None:
    response = client.get(f"/api/roms/{game.id}/easyrpg/index.json")

    assert response.status_code in (
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
    )
