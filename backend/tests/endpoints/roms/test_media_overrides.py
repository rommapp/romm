import json
import re
from pathlib import Path
from typing import cast
from unittest import mock

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from httpx2 import Response
from main import app
from tests.auth_helpers import bearer, hide
from tests.factories import make_physical_rom, make_rom

import endpoints.roms as roms_endpoints
import endpoints.roms.media as media_endpoints
import utils.uploads as uploads
from config.config_manager import MetadataMediaType
from handler.database import db_rom_handler, db_rom_media_override_handler
from handler.filesystem import fs_platform_handler
from handler.middleware.upload_size_middleware import UploadSizeLimitMiddleware
from models.audit_event import AuditAction
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom
from models.user import User


@pytest.fixture
def game(platform: Platform, real_library: Path) -> Rom:
    return make_rom(
        platform,
        "Game",
        fs_extension="sfc",
        fs_path=fs_platform_handler.get_platform_fs_structure(platform.fs_slug),
    )


def _bezel_path(game: Rom) -> str:
    return f"{game.fs_path}/bezels/Game.png"


def _upload(
    client: TestClient, token: str, game: Rom, name: str = "frame.png"
) -> Response:
    return client.put(
        f"/api/roms/{game.id}",
        headers=bearer(token),
        params={"media_type": "bezel"},
        files={"media_file": (name, b"png bytes", "image/png")},
    )


def _remove(client: TestClient, token: str, game: Rom) -> Response:
    return client.put(
        f"/api/roms/{game.id}",
        headers=bearer(token),
        params={"remove_media": ["bezel"]},
    )


def test_an_upload_becomes_the_slot_the_rom_shows(
    client: TestClient, access_token: str, game: Rom, real_library: Path
) -> None:
    response = _upload(client, access_token, game)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["media_urls"]["bezel"].startswith(
        f"/api/roms/{game.id}/media/bezel?ts="
    )
    assert {"slot": "bezel", "is_override": True}.items() <= next(
        a for a in body["resolved_artwork"] if a["slot"] == "bezel"
    ).items()
    assert (real_library / _bezel_path(game)).read_bytes() == b"png bytes"


def test_the_file_is_handed_to_nginx(
    client: TestClient,
    access_token: str,
    game: Rom,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media_endpoints, "DEV_MODE", False)
    _upload(client, access_token, game)

    response = client.get(
        f"/api/roms/{game.id}/media/bezel", headers=bearer(access_token)
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["x-accel-redirect"] == f"/library/{_bezel_path(game)}"
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_deleting_brings_the_provider_art_back(
    client: TestClient, access_token: str, game: Rom, real_library: Path
) -> None:
    _upload(client, access_token, game)

    response = _remove(client, access_token, game)

    assert response.status_code == status.HTTP_200_OK
    assert "bezel" not in response.json()["media_urls"]
    assert not (real_library / _bezel_path(game)).exists()
    assert (
        db_rom_media_override_handler.get_override(game.id, MetadataMediaType.BEZEL)
        is None
    )


def test_a_missing_file_is_not_found_and_removing_it_changes_nothing(
    client: TestClient, access_token: str, game: Rom
) -> None:
    get = client.get(f"/api/roms/{game.id}/media/bezel", headers=bearer(access_token))
    remove = _remove(client, access_token, game)

    assert get.status_code == status.HTTP_404_NOT_FOUND
    assert remove.status_code == status.HTTP_200_OK


def test_a_refused_media_file_saves_none_of_the_edit(
    client: TestClient, access_token: str, game: Rom
) -> None:
    response = client.put(
        f"/api/roms/{game.id}",
        headers=bearer(access_token),
        params={"media_type": "bezel"},
        data={"name": "Renamed"},
        files={"media_file": ("clip.mp4", b"x", "video/mp4")},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    stored = db_rom_handler.get_rom(game.id)
    assert stored is not None and stored.name == "Game"


def test_a_media_file_needs_its_kind(
    client: TestClient, access_token: str, game: Rom
) -> None:
    response = client.put(
        f"/api/roms/{game.id}",
        headers=bearer(access_token),
        files={"media_file": ("frame.png", b"x", "image/png")},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_an_upload_is_audited_as_an_artwork_edit(
    client: TestClient,
    access_token: str,
    game: Rom,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = mock.Mock()
    monkeypatch.setattr(roms_endpoints, "record", recorded)

    _upload(client, access_token, game)

    action, _request, _target, data = recorded.call_args.args
    assert action == AuditAction.ROM_EDIT
    assert data == {"changed": ["artwork"]}


def test_an_extension_the_kind_cannot_take_is_refused(
    client: TestClient, access_token: str, game: Rom
) -> None:
    response = _upload(client, access_token, game, name="clip.mp4")

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_an_upload_over_the_size_limit_is_refused(
    client: TestClient, access_token: str, game: Rom, real_library: Path
) -> None:
    with mock.patch.object(uploads, "MAX_ASSET_UPLOAD_SIZE_BYTES", 4):
        response = _upload(client, access_token, game)

    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    assert not (real_library / _bezel_path(game)).exists()


def test_the_size_limit_middleware_covers_rom_edits() -> None:
    # Starlette types the stack loosely, so the casts name what it holds.
    paths: list[re.Pattern[str]] = []
    for middleware in app.user_middleware:
        if cast(object, middleware.cls) is UploadSizeLimitMiddleware:
            paths.extend(cast(list[re.Pattern[str]], middleware.kwargs["paths"]))

    assert any(pattern.match("/api/roms/7") for pattern in paths)


def test_an_unknown_kind_is_rejected(
    client: TestClient, access_token: str, game: Rom
) -> None:
    response = client.get(
        f"/api/roms/{game.id}/media/poster", headers=bearer(access_token)
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_rom_with_no_file_has_no_media_folder(
    client: TestClient, access_token: str, admin_user: User, platform: Platform
) -> None:
    response = _upload(client, access_token, make_physical_rom(platform, admin_user))

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_a_viewer_cannot_upload(
    client: TestClient, viewer_access_token: str, game: Rom
) -> None:
    response = _upload(client, viewer_access_token, game)

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_a_hidden_rom_answers_like_a_missing_one(
    client: TestClient,
    access_token: str,
    editor_access_token: str,
    editor_user: User,
    game: Rom,
) -> None:
    _upload(client, access_token, game)
    hide(PermEntity.ROMS, game.id, user_id=editor_user.id)

    get = client.get(
        f"/api/roms/{game.id}/media/bezel", headers=bearer(editor_access_token)
    )
    upload = _upload(client, editor_access_token, game)

    assert get.status_code == status.HTTP_404_NOT_FOUND
    assert upload.status_code == status.HTTP_404_NOT_FOUND


def test_saving_the_metadata_editor_keeps_the_uploads(
    client: TestClient, access_token: str, game: Rom
) -> None:
    _upload(client, access_token, game)

    response = client.put(
        f"/api/roms/{game.id}",
        headers=bearer(access_token),
        data={"raw_manual_metadata": json.dumps({"genres": ["Puzzle"]})},
    )

    assert response.status_code == status.HTTP_200_OK
    assert "bezel" in response.json()["media_urls"]
    assert "media" not in response.json()["manual_metadata"]
    stored = db_rom_handler.get_rom(game.id)
    assert stored is not None
    assert stored.manual_metadata is not None
    assert stored.manual_metadata["genres"] == ["Puzzle"]


def test_the_metadata_editor_cannot_point_media_at_a_file(
    client: TestClient, access_token: str, game: Rom
) -> None:
    planted = {
        "media": {
            "bezel": {
                "file_path": "other/secret.png",
                "file_size_bytes": 1,
                "last_modified": 1.0,
            }
        }
    }

    response = client.put(
        f"/api/roms/{game.id}",
        headers=bearer(access_token),
        data={"raw_manual_metadata": json.dumps(planted)},
    )

    assert response.status_code == status.HTTP_200_OK
    assert "bezel" not in response.json()["media_urls"]


def test_a_rename_carries_the_media_folder_files(
    client: TestClient, access_token: str, game: Rom, real_library: Path
) -> None:
    (real_library / game.fs_path / game.fs_name).parent.mkdir(
        parents=True, exist_ok=True
    )
    (real_library / game.fs_path / game.fs_name).write_bytes(b"rom")
    _upload(client, access_token, game)

    response = client.put(
        f"/api/roms/{game.id}",
        headers=bearer(access_token),
        data={"fs_name": "Renamed.sfc"},
    )

    assert response.status_code == status.HTTP_200_OK
    renamed = f"{game.fs_path}/bezels/Renamed.png"
    assert (real_library / renamed).read_bytes() == b"png bytes"
    assert not (real_library / _bezel_path(game)).exists()
    override = db_rom_media_override_handler.get_override(
        game.id, MetadataMediaType.BEZEL
    )
    assert override is not None and override.file_path == renamed


@pytest.mark.parametrize("kind", ["screenshot", "manual", "video_normalized", "hero"])
def test_a_kind_the_media_folders_dont_hold_is_refused(
    client: TestClient, access_token: str, game: Rom, kind: str
) -> None:
    upload = client.put(
        f"/api/roms/{game.id}",
        headers=bearer(access_token),
        params={"media_type": kind},
        files={"media_file": ("frame.png", b"x", "image/png")},
    )
    remove = client.put(
        f"/api/roms/{game.id}",
        headers=bearer(access_token),
        params={"remove_media": [kind]},
    )

    assert upload.status_code == status.HTTP_400_BAD_REQUEST
    assert remove.status_code == status.HTTP_400_BAD_REQUEST
