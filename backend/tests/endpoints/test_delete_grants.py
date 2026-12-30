"""Deleting your own rows takes the entity's delete grant, not only its write scope."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.auth_helpers import user_headers
from tests.factories import make_save, make_screenshot, make_state

from handler.auth.constants import Scope
from handler.auth.permissions_map import LEGACY_VIEWER_GRANTS
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_collection_handler,
    db_device_handler,
    db_memory_card_handler,
    db_permission_handler,
    db_user_handler,
)
from handler.filesystem import (
    fs_asset_handler,
    fs_resource_handler,
    fs_retroarch_sync_handler,
)
from islands.music.db import db_music_handler
from islands.snapshots.db import db_snapshot_handler
from models.assets import MemoryCard
from models.channel import Channel
from models.collection import Collection, SmartCollection
from models.device import Device
from models.music import MusicPlaylist
from models.permission import PermAction
from models.rom import Rom
from models.user import User

# (method, path, JSON body) of the request that deletes the row just made.
DeleteCall = tuple[str, str, dict[str, Any] | None]

RETROARCH_SAVE_URL = "/api/sync/retroarch/saves/Snes9x/test_rom.srm"


def _collection(user: User, rom: Rom) -> DeleteCall:
    row = db_collection_handler.add_collection(
        Collection(name="Mine", description="", user_id=user.id),
        visibility=UNRESTRICTED,
    )
    return "DELETE", f"/api/collections/{row.id}", None


def _smart_collection(user: User, rom: Rom) -> DeleteCall:
    row = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Mine", description="", user_id=user.id, filter_criteria={}
        )
    )
    return "DELETE", f"/api/collections/smart/{row.id}", None


def _playlist(user: User, rom: Rom) -> DeleteCall:
    row = db_music_handler.add_playlist(MusicPlaylist(name="Mine", user_id=user.id))
    return "DELETE", f"/api/music/playlists/{row.id}", None


def _save(user: User, rom: Rom) -> DeleteCall:
    row = make_save(rom, user, "mine.srm")
    return "POST", "/api/saves/delete", {"saves": [row.id]}


def _state(user: User, rom: Rom) -> DeleteCall:
    row = make_state(rom, user, "mine.state")
    return "POST", "/api/states/delete", {"states": [row.id]}


def _screenshot(user: User, rom: Rom) -> DeleteCall:
    row = make_screenshot(rom, user, "mine.png")
    return "DELETE", f"/api/screenshots/{row.id}", None


def _memory_card(user: User, rom: Rom) -> DeleteCall:
    row = db_memory_card_handler.add_card(
        MemoryCard(
            user_id=user.id,
            emulator="pcsx2",
            platform_id=rom.platform_id,
            name="mine",
            slot=1,
            is_public=False,
        )
    )
    return "POST", "/api/memory-cards/delete", {"cards": [row.id]}


def _channel(user: User, rom: Rom) -> DeleteCall:
    row = db_snapshot_handler.add_channel(
        Channel(
            user_id=user.id,
            rom_id=rom.id,
            platform_id=rom.platform_id,
            target_file_name="game.sfc",
            target_file_size=1024,
            label="Mine",
        )
    )
    return "DELETE", f"/api/channels/{row.id}", None


def _device(user: User, rom: Rom) -> DeleteCall:
    row = db_device_handler.add_device(
        Device(id="handheld", user_id=user.id, name="Handheld")
    )
    return "DELETE", f"/api/devices/{row.id}", None


def _retroarch_save(user: User, rom: Rom) -> None:
    make_save(
        rom,
        user,
        "test_rom.srm",
        file_path=fs_asset_handler.build_saves_file_path(
            user=user,
            platform_fs_slug=rom.platform_fs_slug,
            rom_id=rom.id,
            emulator="snes9x",
        ),
        emulator="snes9x",
        slot=None,
    )


def _retroarch_delete(user: User, rom: Rom) -> DeleteCall:
    _retroarch_save(user, rom)
    return "DELETE", RETROARCH_SAVE_URL, None


def _retroarch_move(user: User, rom: Rom) -> DeleteCall:
    _retroarch_save(user, rom)
    return "MOVE", RETROARCH_SAVE_URL, None


@pytest.fixture(autouse=True)
def _isolated_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, handler in (
        ("assets", fs_asset_handler),
        ("resources", fs_resource_handler),
        ("retroarch_sync", fs_retroarch_sync_handler),
    ):
        base = (tmp_path / name).resolve()
        base.mkdir()
        monkeypatch.setattr(handler, "base_path", base)


def _set_delete_grants(user: User, *, granted: bool) -> User:
    """Grant or revoke, for `user` alone, every delete the Viewer group holds."""
    db_permission_handler.replace_user_overrides(
        user.id,
        [
            (entity, action, granted, own_only)
            for entity, action, own_only in LEGACY_VIEWER_GRANTS
            if action == PermAction.DELETE
        ],
    )
    updated = db_user_handler.get_user(user.id)
    assert updated is not None
    return updated


@pytest.mark.parametrize(
    "make_row",
    [
        _collection,
        _smart_collection,
        _playlist,
        _save,
        _state,
        _screenshot,
        _memory_card,
        _channel,
        _device,
        _retroarch_delete,
        _retroarch_move,
    ],
)
def test_deleting_your_own_row_takes_the_delete_grant(
    client: TestClient,
    viewer_user: User,
    rom: Rom,
    make_row: Callable[[User, Rom], DeleteCall],
) -> None:
    method, path, body = make_row(viewer_user, rom)

    user = _set_delete_grants(viewer_user, granted=False)
    # The write scopes stay, so only the grant check can refuse.
    assert {
        Scope.COLLECTIONS_WRITE,
        Scope.PLAYLISTS_WRITE,
        Scope.ASSETS_WRITE,
        Scope.DEVICES_WRITE,
    } <= set(user.oauth_scopes)
    refused = client.request(method, path, json=body, headers=user_headers(user))
    assert refused.status_code == status.HTTP_403_FORBIDDEN

    # The row survived the refusal, so the same request deletes it once granted.
    user = _set_delete_grants(viewer_user, granted=True)
    deleted = client.request(method, path, json=body, headers=user_headers(user))
    assert deleted.is_success

    gone = client.request(method, path, json=body, headers=user_headers(user))
    assert gone.status_code == status.HTTP_404_NOT_FOUND
