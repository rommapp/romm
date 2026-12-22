import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import status
from tests.auth_helpers import bearer, hide
from tests.factories import make_rom, make_save, make_screenshot, make_state

from handler.database import db_memory_card_handler
from models.permission import PermEntity

URL = "/api/export/save-data"


def _store(assets_dir: Path, asset: Any, content: bytes) -> None:
    path = assets_dir / asset.full_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _export(client, token: str) -> tuple[dict[str, bytes], dict[str, Any]]:
    response = client.get(URL, headers=bearer(token))
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        files = {name: archive.read(name) for name in archive.namelist()}
    return files, json.loads(files.pop("manifest.json"))


def test_rejects_anonymous(client):
    assert client.get(URL).status_code == status.HTTP_401_UNAUTHORIZED


def test_exports_every_kind_of_file(
    client,
    access_token: str,
    assets_dir: Path,
    save,
    state,
    screenshot,
    memory_card_version,
):
    _store(assets_dir, save, b"save")
    _store(assets_dir, state, b"state" * 1_000_000)
    _store(assets_dir, screenshot, b"picture")
    _store(assets_dir, memory_card_version, b"card")

    files, manifest = _export(client, access_token)

    game = "test_platform_slug/test_rom"
    assert files == {
        f"{game}/saves/test_emulator/test_save.sav": b"save",
        f"{game}/states/test_emulator/test_state.state": b"state" * 1_000_000,
        f"{game}/screenshots/test_screenshot.png": b"picture",
        "memory_cards/pcsx2/test_card/test_card.zip": b"card",
    }
    assert {entry["path"] for entry in manifest["files"]} == set(files)
    assert manifest["missing"] == []
    entry = next(e for e in manifest["files"] if e["type"] == "save")
    assert entry["slot"] == "autosave"
    assert entry["rom"]["fs_name"] == "test_rom.zip"


def test_an_account_without_files_gets_an_empty_manifest(client, access_token: str):
    files, manifest = _export(client, access_token)
    assert files == {}
    assert manifest["files"] == []


def test_leaves_out_other_users_files(
    client, access_token: str, assets_dir: Path, rom, viewer_user
):
    theirs = make_save(rom, viewer_user, "theirs.sav", is_public=True)
    _store(assets_dir, theirs, b"theirs")

    files, manifest = _export(client, access_token)

    assert files == {}
    assert manifest["missing"] == []


@pytest.mark.parametrize("entity", [PermEntity.ROMS, PermEntity.PLATFORMS])
def test_leaves_out_hidden_games(
    client,
    viewer_access_token: str,
    assets_dir: Path,
    platform,
    other_platform,
    viewer_user,
    entity: PermEntity,
):
    hidden_rom = make_rom(platform, "hidden")
    visible_rom = make_rom(other_platform, "visible")
    for rom in (hidden_rom, visible_rom):
        for make in (make_save, make_state, make_screenshot):
            _store(assets_dir, make(rom, viewer_user, f"{rom.name}.bin"), b"data")
    hidden_id = hidden_rom.id if entity == PermEntity.ROMS else platform.id
    hide(entity, hidden_id, user_id=viewer_user.id)

    files, manifest = _export(client, viewer_access_token)

    assert len(files) == 3
    assert all(name.startswith("other_slug/visible/") for name in files)
    assert "hidden" not in json.dumps(manifest)


def test_lists_a_file_gone_from_disk_as_missing(
    client, access_token: str, assets_dir: Path, save, state
):
    _store(assets_dir, state, b"state")

    files, manifest = _export(client, access_token)

    assert list(files.values()) == [b"state"]
    assert [entry["file_name"] for entry in manifest["missing"]] == ["test_save.sav"]


def test_a_read_error_does_not_end_the_export(
    client,
    access_token: str,
    assets_dir: Path,
    save,
    state,
    monkeypatch: pytest.MonkeyPatch,
):
    _store(assets_dir, save, b"save")
    _store(assets_dir, state, b"state")
    open_path = Path.open

    class FailingReader(io.BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            if self.tell():
                raise OSError("I/O error")
            return super().read(2)

    def open_or_fail(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.name == save.file_name:
            return FailingReader(b"save")
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_or_fail)

    files, manifest = _export(client, access_token)

    assert b"state" in files.values()
    assert [entry["type"] for entry in manifest["files"]] == ["state"]
    assert [entry["file_name"] for entry in manifest["missing"]] == ["test_save.sav"]


def test_numbers_files_whose_paths_differ_only_by_case(
    client, access_token: str, assets_dir: Path, rom, admin_user
):
    for folder, name in (("a", "game.srm"), ("b", "GAME.srm")):
        asset = make_save(rom, admin_user, name, file_path=folder)
        _store(assets_dir, asset, folder.encode())

    files, _ = _export(client, access_token)

    game = "test_platform_slug/test_rom/saves"
    assert files == {f"{game}/game.srm": b"a", f"{game}/GAME (2).srm": b"b"}


@pytest.mark.parametrize(
    ("name", "folder"),
    [("RPGs/Action", "RPGs-Action"), ("../..", "..-.."), ("..", "_")],
)
def test_a_card_name_stays_one_folder(
    client,
    access_token: str,
    assets_dir: Path,
    memory_card,
    memory_card_version,
    name: str,
    folder: str,
):
    db_memory_card_handler.update_card(memory_card.id, {"name": name})
    _store(assets_dir, memory_card_version, b"card")

    files, _ = _export(client, access_token)

    assert list(files) == [f"memory_cards/pcsx2/{folder}/test_card.zip"]
