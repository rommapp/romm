from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from islands.netplay.room_store import NetplayPlayerInfo, NetplayRoom, netplay_handler
from islands.netplay.tasks import CleanupNetplayTask
from tasks.registry import CLEANUP_NETPLAY_SPEC


@pytest.fixture
async def rooms():
    stored = {
        room_id: NetplayRoom(
            owner="sid",
            players=players,
            peers=[],
            room_name="Room",
            game_id="1",
            domain=None,
            password=None,
            max_players=4,
        )
        for room_id, players in {
            "empty": {},
            "active": {
                "p": NetplayPlayerInfo(
                    socketId="sid", player_name="P", userid="p", playerId="p"
                )
            },
        }.items()
    }
    for room_id, room in stored.items():
        await netplay_handler.set(room_id, room)
    yield stored
    await netplay_handler.delete(list(stored))


def test_default_schedule():
    assert CLEANUP_NETPLAY_SPEC.enabled is True
    assert CLEANUP_NETPLAY_SPEC.cron_string == "*/30 * * * *"
    assert CLEANUP_NETPLAY_SPEC.manual_run is False


async def test_disabled_cleanup_does_not_access_rooms(monkeypatch):
    get_all = AsyncMock()
    monkeypatch.setattr(netplay_handler, "get_all", get_all)
    task = CleanupNetplayTask()
    task.spec = replace(task.spec, enabled=False)
    await task.run()
    get_all.assert_not_awaited()


async def test_enabled_cleanup_removes_only_empty_rooms(rooms):
    await CleanupNetplayTask().run()
    assert await netplay_handler.get("empty") is None
    assert await netplay_handler.get("active") == rooms["active"]


async def test_cleanup_keeps_a_room_joined_since_the_listing(rooms, monkeypatch):
    listed = dict(rooms)
    await netplay_handler.set("empty", rooms["active"])
    monkeypatch.setattr(netplay_handler, "get_all", AsyncMock(return_value=listed))
    await CleanupNetplayTask().run()
    assert await netplay_handler.get("empty") == rooms["active"]
