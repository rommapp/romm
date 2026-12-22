import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.auth_helpers import bearer, hide
from tests.factories import make_rom, make_save, make_screenshot, make_state

from handler.database import db_memory_card_handler, db_rom_handler
from handler.database.base_handler import sync_session
from models.assets import (
    BaseAsset,
    MemoryCard,
    MemoryCardVersion,
    Save,
    Screenshot,
    State,
)
from models.channel import Channel
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom
from models.user import User
from utils.filesystem import FILE_NAME_MAX_BYTES

URL = "/api/export/save-data"


def _store(assets_dir: Path, asset: BaseAsset, content: bytes) -> None:
    path = assets_dir / asset.full_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _export(client: TestClient, token: str) -> tuple[dict[str, bytes], dict[str, Any]]:
    response = client.get(URL, headers=bearer(token))
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        files = {name: archive.read(name) for name in archive.namelist()}
    return files, json.loads(files.pop("manifest.json"))


def test_rejects_anonymous(client: TestClient) -> None:
    assert client.get(URL).status_code == status.HTTP_401_UNAUTHORIZED


def test_exports_every_kind_of_file(
    client: TestClient,
    access_token: str,
    assets_dir: Path,
    save: Save,
    state: State,
    screenshot: Screenshot,
    memory_card_version: MemoryCardVersion,
) -> None:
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


def test_an_account_without_files_gets_an_empty_manifest(
    client: TestClient, access_token: str
) -> None:
    files, manifest = _export(client, access_token)
    assert files == {}
    assert manifest["files"] == []


def test_leaves_out_other_users_files(
    client: TestClient, access_token: str, assets_dir: Path, rom: Rom, viewer_user: User
) -> None:
    theirs = make_save(rom, viewer_user, "theirs.sav", is_public=True)
    _store(assets_dir, theirs, b"theirs")

    files, manifest = _export(client, access_token)

    assert files == {}
    assert manifest["missing"] == []


@pytest.mark.parametrize("entity", [PermEntity.ROMS, PermEntity.PLATFORMS])
def test_leaves_out_hidden_games(
    client: TestClient,
    viewer_access_token: str,
    assets_dir: Path,
    platform: Platform,
    other_platform: Platform,
    viewer_user: User,
    entity: PermEntity,
) -> None:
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
    client: TestClient, access_token: str, assets_dir: Path, save: Save, state: State
) -> None:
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
    client: TestClient, access_token: str, assets_dir: Path, rom: Rom, admin_user: User
) -> None:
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
    client: TestClient,
    access_token: str,
    assets_dir: Path,
    memory_card: MemoryCard,
    memory_card_version: MemoryCardVersion,
    name: str,
    folder: str,
) -> None:
    db_memory_card_handler.update_card(memory_card.id, {"name": name})
    _store(assets_dir, memory_card_version, b"card")

    files, _ = _export(client, access_token)

    assert list(files) == [f"memory_cards/pcsx2/{folder}/test_card.zip"]


def _store_on_channel(assets_dir: Path, rom: Rom, user: User) -> None:
    """Persist a save and a state of `rom`, filed under a channel keyed to its file."""
    with sync_session.begin() as session:
        channel = Channel(
            user_id=user.id,
            rom_id=rom.id,
            platform_id=rom.platform_id,
            target_file_name=rom.fs_name,
            target_file_size=1,
            target_file_hash="a" * 40,
            label="default",
        )
        session.add(channel)
        session.flush()
        channel_id = channel.id
    for make in (make_save, make_state):
        asset = make(rom, user, "game.bin", emulator="snes9x", channel_id=channel_id)
        _store(assets_dir, asset, b"data")


def test_exports_the_saves_and_states_of_a_removed_game(
    client: TestClient,
    access_token: str,
    assets_dir: Path,
    rom: Rom,
    admin_user: User,
) -> None:
    _store_on_channel(assets_dir, rom, admin_user)
    db_rom_handler.delete_rom(rom.id)

    files, manifest = _export(client, access_token)

    game = "removed_games/test_platform_slug/test_rom"
    assert files == {
        f"{game}/saves/snes9x/game.bin": b"data",
        f"{game}/states/snes9x/game.bin": b"data",
    }
    for entry in manifest["files"]:
        assert entry["rom"]["fs_name"] == "test_rom.zip"
        assert entry["rom"]["sha1_hash"] == "a" * 40


def test_exports_a_removed_games_save_that_no_longer_names_its_game(
    client: TestClient,
    access_token: str,
    assets_dir: Path,
    rom: Rom,
    save: Save,
) -> None:
    _store(assets_dir, save, b"save")
    db_rom_handler.delete_rom(rom.id)

    files, manifest = _export(client, access_token)

    assert files == {"removed_games/unknown/saves/test_emulator/test_save.sav": b"save"}
    assert "rom" not in manifest["files"][0]


def test_leaves_out_other_users_and_hidden_platforms_removed_games(
    client: TestClient,
    viewer_access_token: str,
    assets_dir: Path,
    rom: Rom,
    platform: Platform,
    admin_user: User,
    viewer_user: User,
) -> None:
    _store_on_channel(assets_dir, rom, admin_user)
    _store_on_channel(assets_dir, rom, viewer_user)
    db_rom_handler.delete_rom(rom.id)

    files, _ = _export(client, viewer_access_token)
    assert len(files) == 2

    hide(PermEntity.PLATFORMS, platform.id, user_id=viewer_user.id)
    files, manifest = _export(client, viewer_access_token)
    assert files == {}
    assert manifest["missing"] == []


def test_names_fit_the_filesystem_limit(
    client: TestClient,
    access_token: str,
    assets_dir: Path,
    rom: Rom,
    admin_user: User,
    memory_card: MemoryCard,
    memory_card_version: MemoryCardVersion,
) -> None:
    db_memory_card_handler.update_card(memory_card.id, {"name": "カ" * 255})
    _store(assets_dir, memory_card_version, b"card")
    longest = "a" * (FILE_NAME_MAX_BYTES - len(".srm")) + ".srm"
    for folder in ("one", "two"):
        save = make_save(rom, admin_user, longest, file_path=folder)
        _store(assets_dir, save, folder.encode())

    files, _ = _export(client, access_token)

    assert sorted(files.values()) == [b"card", b"one", b"two"]
    parts = [part for name in files for part in name.split("/")]
    assert max(len(part.encode()) for part in parts) <= FILE_NAME_MAX_BYTES
    assert any(name.endswith(" (2).srm") for name in files)
