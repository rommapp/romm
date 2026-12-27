from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from islands.netplay.room_store import netplay_handler
from islands.netplay.tasks import CleanupNetplayTask
from tasks.registry import CLEANUP_NETPLAY_SPEC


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


@pytest.fixture
def listed(monkeypatch) -> AsyncMock:
    """One empty and one active room in the listing; yields the store's delete."""
    listing = {
        "empty": {"players": {}, "seats": {}},
        "active": {"players": {"player1": {}}, "seats": {}},
    }
    monkeypatch.setattr(netplay_handler, "get_all", AsyncMock(return_value=listing))
    monkeypatch.setattr(netplay_handler, "get", AsyncMock(side_effect=listing.get))
    monkeypatch.setattr(netplay_handler, "lock", lambda _room_id: nullcontext())
    delete = AsyncMock()
    monkeypatch.setattr(netplay_handler, "delete", delete)
    return delete


async def test_enabled_cleanup_removes_only_empty_rooms(listed):
    await CleanupNetplayTask().run()
    listed.assert_awaited_once_with(["empty"])


async def test_cleanup_spares_a_room_opened_again_since_the_listing(
    listed, monkeypatch
):
    reopened: dict[str, dict[str, dict[str, str]]] = {
        "players": {"player1": {}},
        "seats": {},
    }
    monkeypatch.setattr(netplay_handler, "get", AsyncMock(return_value=reopened))
    await CleanupNetplayTask().run()
    listed.assert_not_awaited()
