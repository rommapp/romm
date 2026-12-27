"""The netplay room listing must not reveal rooms for a hidden rom."""

from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from tests.auth_helpers import hide, user_headers

from handler.auth.constants import Scope
from handler.database.base_handler import sync_session
from islands.netplay.room_store import NetplayPlayerInfo, NetplayRoom, netplay_handler
from models.permission import (
    PermAction,
    PermEntity,
    UserPermissionOverride,
)
from models.user import User


def _room(rom_id: int) -> NetplayRoom:
    return NetplayRoom(
        owner="sid",
        players={
            "p": NetplayPlayerInfo(
                socketId="sid",
                player_name="Player p",
                game_id=str(rom_id),
                slot=0,
                connected=True,
            )
        },
        seats={},
        room_name="Room",
        game_id=str(rom_id),
        password=None,
        max_players=4,
        core="fceumm",
        build="a" * 64,
        link=False,
    )


@pytest.fixture
def rooms(mocker) -> Mock:
    return cast(
        Mock,
        mocker.patch.object(netplay_handler, "get_all", AsyncMock(return_value={})),
    )


def test_listing_shows_rooms_for_a_visible_rom(client, viewer_user, rom, rooms):
    rooms.return_value = {"room-1": _room(rom.id)}

    resp = client.get(
        f"/api/netplay/list?game_id={rom.id}", headers=user_headers(viewer_user)
    )

    assert resp.status_code == 200
    assert "room-1" in resp.json()


def test_listing_hides_rooms_for_a_hidden_rom(client, viewer_user, rom, rooms):
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
    rooms.return_value = {"room-1": _room(rom.id)}

    resp = client.get(
        f"/api/netplay/list?game_id={rom.id}", headers=user_headers(viewer_user)
    )

    assert resp.status_code == 404
    rooms.assert_not_awaited()


def test_listing_of_a_missing_rom_is_not_found(client, viewer_user, rooms):
    resp = client.get(
        "/api/netplay/list?game_id=999999", headers=user_headers(viewer_user)
    )

    assert resp.status_code == 404
    rooms.assert_not_awaited()


def test_listing_needs_the_rom_read_scope(client, viewer_user, rooms):
    """The listing answers about a rom, so asset access alone is not enough."""
    headers = user_headers(viewer_user, scopes=[Scope.ASSETS_READ])

    resp = client.get("/api/netplay/list?game_id=1", headers=headers)

    assert resp.status_code == 403
    rooms.assert_not_awaited()


def _override_emulation_read(user: User, *, own_only: bool = False) -> None:
    with sync_session.begin() as s:
        s.add(
            UserPermissionOverride(
                user_id=user.id,
                entity=PermEntity.EMULATION,
                action=PermAction.READ,
                granted=own_only,
                own_only=own_only,
            )
        )


@pytest.mark.parametrize("own_only", [False, True], ids=["revoked", "own-only"])
def test_listing_is_empty_without_a_full_emulation_read(
    client, viewer_user, rom, rooms, own_only
):
    """Every listed room is someone else's, so only a library-wide grant shows them."""
    _override_emulation_read(viewer_user, own_only=own_only)
    rooms.return_value = {"room-1": _room(rom.id)}

    resp = client.get(
        f"/api/netplay/list?game_id={rom.id}", headers=user_headers(viewer_user)
    )

    assert resp.status_code == 200
    assert resp.json() == {}
