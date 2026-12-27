"""Tests for SyncPushPullTask and the device loop it runs."""

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from handler.database import db_device_handler
from handler.sync.push_pull.remote import DEVICE_SYNC_SECONDS
from models.device import Device, SyncMode
from models.user import User
from tasks import sync_push_pull_task as push_pull
from tasks.registry import SYNC_PUSH_PULL_SPEC
from tasks.sync_push_pull_task import (
    SyncPushPullTask,
    run_push_pull_sync,
    sync_push_pull_task,
)
from tasks.tasks import PeriodicTask, TaskType


class TestSyncPushPullTaskInit:
    @pytest.fixture
    def task(self):
        return SyncPushPullTask()

    def test_init(self, task: SyncPushPullTask):
        assert task.spec.title == "Push-Pull Sync"
        assert (
            task.spec.description
            == "Sync saves with devices over SSH, and with consoles over FTP"
        )
        assert task.spec.task_type == TaskType.SYNC

    def test_is_periodic_task(self, task: SyncPushPullTask):
        assert isinstance(task, PeriodicTask)

    def test_module_singleton_exists(self):
        assert sync_push_pull_task is not None
        assert isinstance(sync_push_pull_task, SyncPushPullTask)

    def test_cron_string_set(self, task: SyncPushPullTask):
        assert task.spec.cron_string is not None


class TestRunPushPullSync:
    @patch(
        "tasks.sync_push_pull_task.SYNC_PUSH_PULL_SPEC",
        replace(SYNC_PUSH_PULL_SPEC, enabled=False),
    )
    async def test_run_disabled_returns_disabled(self):
        from tasks.sync_push_pull_task import run_push_pull_sync

        result = await run_push_pull_sync()
        assert result["status"] == "disabled"

    @patch(
        "tasks.sync_push_pull_task.SYNC_PUSH_PULL_SPEC",
        replace(SYNC_PUSH_PULL_SPEC, enabled=True),
    )
    @patch("tasks.sync_push_pull_task.db_device_handler")
    async def test_run_no_devices(self, mock_device_handler):
        from tasks.sync_push_pull_task import run_push_pull_sync

        mock_device_handler.get_all_devices_by_sync_mode.return_value = []

        result = await run_push_pull_sync()
        assert result["status"] == "no_devices"

    @patch(
        "tasks.sync_push_pull_task.SYNC_PUSH_PULL_SPEC",
        replace(SYNC_PUSH_PULL_SPEC, enabled=True),
    )
    @patch("tasks.sync_push_pull_task.db_device_handler")
    async def test_run_device_not_found(self, mock_device_handler):
        from tasks.sync_push_pull_task import run_push_pull_sync

        mock_device_handler.get_device_by_id.return_value = None

        result = await run_push_pull_sync(device_id="nonexistent")
        assert result["status"] == "error"
        assert "not found" in result["message"]

    @patch(
        "tasks.sync_push_pull_task.SYNC_PUSH_PULL_SPEC",
        replace(SYNC_PUSH_PULL_SPEC, enabled=False),
    )
    async def test_run_force_override(self):
        from tasks.sync_push_pull_task import run_push_pull_sync

        with patch("tasks.sync_push_pull_task.db_device_handler") as mock_handler:
            mock_handler.get_device_by_id.return_value = None
            result = await run_push_pull_sync(device_id="test", force=True)
            assert result["status"] == "error"  # Device not found, but didn't skip


class TestRunPushPullSyncDevices:
    @pytest.fixture
    def sync_device(self, mocker):
        return mocker.patch.object(
            push_pull, "sync_device", AsyncMock(return_value={"status": "completed"})
        )

    def _device(self, user: User, device_id: str, enabled: bool) -> Device:
        return db_device_handler.add_device(
            Device(
                id=device_id,
                user_id=user.id,
                sync_mode=SyncMode.PUSH_PULL,
                sync_enabled=enabled,
            )
        )

    async def test_syncs_only_enabled_push_pull_devices(
        self, admin_user: User, sync_device: AsyncMock
    ):
        self._device(admin_user, "on", enabled=True)
        self._device(admin_user, "off", enabled=False)

        result = await run_push_pull_sync(force=True)

        assert result["status"] == "completed"
        assert [c.args[0].id for c in sync_device.await_args_list] == ["on"]

    async def test_a_named_device_passes_its_session_along(
        self, admin_user: User, sync_device: AsyncMock
    ):
        self._device(admin_user, "deck", enabled=True)

        await run_push_pull_sync(device_id="deck", session_id=7, force=True)

        call = sync_device.await_args
        assert call is not None
        assert (call.args[0].id, call.kwargs["session_id"]) == ("deck", 7)

    async def test_one_users_slow_devices_leave_time_for_the_rest(
        self,
        admin_user: User,
        viewer_user: User,
        sync_device: AsyncMock,
        monkeypatch: pytest.MonkeyPatch,
    ):
        for name in ("slow-1", "slow-2", "slow-3"):
            self._device(admin_user, name, enabled=True)
        self._device(viewer_user, "zz-last", enabled=True)
        clock = MagicMock(return_value=0.0)
        monkeypatch.setattr("tasks.sync_push_pull_task.time.monotonic", clock)

        async def take_the_longest(device: Device, **_kwargs: object) -> dict[str, str]:
            clock.return_value += DEVICE_SYNC_SECONDS
            return {"device_id": device.id, "status": "failed"}

        sync_device.side_effect = take_the_longest

        await run_push_pull_sync(force=True)

        synced = [c.args[0].user_id for c in sync_device.await_args_list]
        assert sorted(synced) == sorted([admin_user.id, viewer_user.id])
