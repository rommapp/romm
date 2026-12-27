"""Tests for the sync progress events."""

from unittest.mock import AsyncMock

import pytest

from endpoints.sockets import sync
from handler.auth.constants import Scope
from handler.socket_handler import socket_handler


@pytest.mark.parametrize(
    ("emit", "args"),
    [
        (sync.emit_sync_started, ["push_pull"]),
        (sync.emit_sync_progress, [1, 2, "a.sav"]),
        (sync.emit_sync_completed, [2, 0]),
        (sync.emit_sync_conflict, ["a.sav", 3, "Game", "changed on both sides"]),
        (sync.emit_sync_error, ["unreachable"]),
    ],
)
async def test_a_sync_event_reaches_only_the_device_it_is_about(mocker, emit, args):
    emit_to_user = mocker.patch.object(socket_handler, "emit_to_user", AsyncMock())

    await emit(5, "ps3", 7, *args)

    emit_to_user.assert_awaited_once()
    assert emit_to_user.await_args.kwargs == {
        "scope": Scope.ASSETS_READ,
        "device_id": "ps3",
    }
