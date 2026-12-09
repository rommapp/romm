import json
from dataclasses import replace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from handler.dump_store import EmptyDumpError
from tasks.scheduled.update_switch_titledb import (
    SWITCH_PRODUCT_ID_TABLE,
    SWITCH_TITLEDB_STORE,
    SWITCH_TITLEDB_TABLE,
    UpdateSwitchTitleDBTask,
    update_switch_titledb_task,
)
from tasks.tasks import RemoteFilePullTask


class TestUpdateSwitchTitleDBTask:
    @pytest.fixture
    def task(self) -> UpdateSwitchTitleDBTask:
        return UpdateSwitchTitleDBTask()

    @pytest.fixture
    def sample_titledb_data(self) -> dict[str, Any]:
        # The dump keys entries by title id and carries the application id as
        # `id`, so the two indexes are keyed differently.
        return {
            "70010000000025": {
                "id": "0100000000010000",
                "name": "Super Mario Odyssey",
                "publisher": "Nintendo",
                "region": "US",
                "version": "1.3.0",
            },
            "70010000000041": {
                "id": "0100000000020000",
                "name": "The Legend of Zelda: Breath of the Wild",
                "publisher": "Nintendo",
                "region": "US",
                "version": "1.6.0",
            },
            "70010000000046": {
                "id": "0100000000030000",
                "name": "Mario Kart 8 Deluxe",
                "publisher": "Nintendo",
                "region": "US",
                "version": "2.1.0",
            },
            "": {  # Empty key to test filtering
                "id": "should_be_filtered",
                "name": "Should not appear",
            },
            "70010000000052": None,  # None value to test filtering
        }

    @pytest.fixture
    def sample_json_content(self, sample_titledb_data: dict[str, Any]) -> bytes:
        return json.dumps(sample_titledb_data).encode("utf-8")

    def test_init(self, task: UpdateSwitchTitleDBTask) -> None:
        """Test task initialization"""
        assert task.spec.description == "Updates the Nintendo Switch TitleDB file"
        assert (
            task.url
            == "https://raw.githubusercontent.com/blawar/titledb/master/US.en.json"
        )

    @patch.object(RemoteFilePullTask, "run")
    async def test_run_builds_the_store(
        self,
        mock_super_run: MagicMock,
        task: UpdateSwitchTitleDBTask,
        sample_titledb_data: dict[str, Any],
        sample_json_content: bytes,
    ) -> None:
        mock_super_run.return_value = sample_json_content

        await task.run()

        mock_super_run.assert_called_once_with()
        assert SWITCH_TITLEDB_STORE.exists()
        for title_id, entry in sample_titledb_data.items():
            if title_id and entry:
                assert SWITCH_TITLEDB_STORE.get(SWITCH_TITLEDB_TABLE, title_id) == entry

    @patch.object(RemoteFilePullTask, "run")
    async def test_run_filters_empty_data(
        self,
        mock_super_run: MagicMock,
        task: UpdateSwitchTitleDBTask,
        sample_json_content: bytes,
    ) -> None:
        """Empty keys and None values are left out."""
        mock_super_run.return_value = sample_json_content

        await task.run()

        assert SWITCH_TITLEDB_STORE.get(SWITCH_TITLEDB_TABLE, "") is None
        assert SWITCH_TITLEDB_STORE.get(SWITCH_TITLEDB_TABLE, "70010000000052") is None
        assert (
            SWITCH_TITLEDB_STORE.get(SWITCH_PRODUCT_ID_TABLE, "should_be_filtered")
            is None
        )

    @patch.object(RemoteFilePullTask, "run")
    async def test_run_writes_more_than_one_batch(
        self, mock_super_run: MagicMock, task: UpdateSwitchTitleDBTask
    ) -> None:
        large_dataset = {
            f"010000000{i:07d}": {"id": f"010000000{i:07d}", "name": f"Game {i}"}
            for i in range(5000)
        }
        mock_super_run.return_value = json.dumps(large_dataset).encode("utf-8")

        await task.run()

        for title_id in ("0100000000000000", "0100000000004999"):
            assert SWITCH_TITLEDB_STORE.get(SWITCH_TITLEDB_TABLE, title_id) is not None

    @patch.object(RemoteFilePullTask, "run")
    async def test_a_failed_download_fails_the_run(
        self, mock_super_run: MagicMock, task: UpdateSwitchTitleDBTask
    ) -> None:
        mock_super_run.side_effect = RuntimeError("Could not reach the TitleDB")

        with pytest.raises(RuntimeError, match="Could not reach the TitleDB"):
            await task.run()

    @patch.object(RemoteFilePullTask, "run")
    async def test_run_invalid_json(
        self, mock_super_run: MagicMock, task: UpdateSwitchTitleDBTask
    ) -> None:
        mock_super_run.return_value = b"invalid json content"

        with pytest.raises(json.JSONDecodeError):
            await task.run()

        assert not SWITCH_TITLEDB_STORE.exists()

    @patch.object(RemoteFilePullTask, "run")
    async def test_an_empty_dump_keeps_the_previous_store(
        self,
        mock_super_run: MagicMock,
        task: UpdateSwitchTitleDBTask,
        sample_json_content: bytes,
    ) -> None:
        mock_super_run.return_value = sample_json_content
        await task.run()

        mock_super_run.return_value = json.dumps({}).encode("utf-8")
        with pytest.raises(EmptyDumpError):
            await task.run()

        assert SWITCH_TITLEDB_STORE.get(SWITCH_TITLEDB_TABLE, "70010000000025")

    @patch.object(RemoteFilePullTask, "run")
    async def test_a_refresh_replaces_the_previous_store(
        self,
        mock_super_run: MagicMock,
        task: UpdateSwitchTitleDBTask,
        sample_json_content: bytes,
    ) -> None:
        mock_super_run.return_value = sample_json_content
        await task.run()

        mock_super_run.return_value = json.dumps(
            {"70010000000099": {"id": "0100000000990000", "name": "New Game"}}
        ).encode("utf-8")
        await task.run()

        assert SWITCH_TITLEDB_STORE.get(SWITCH_TITLEDB_TABLE, "70010000000025") is None
        assert SWITCH_TITLEDB_STORE.get(SWITCH_TITLEDB_TABLE, "70010000000099") == {
            "id": "0100000000990000",
            "name": "New Game",
        }

    @patch.object(RemoteFilePullTask, "run")
    async def test_product_id_mapping(
        self,
        mock_super_run: MagicMock,
        task: UpdateSwitchTitleDBTask,
        sample_titledb_data: dict[str, Any],
        sample_json_content: bytes,
    ) -> None:
        """The product id index points at its titleID index entry."""
        mock_super_run.return_value = sample_json_content

        await task.run()

        for title_id, entry in sample_titledb_data.items():
            if title_id and entry:
                assert (
                    SWITCH_TITLEDB_STORE.get(SWITCH_PRODUCT_ID_TABLE, entry["id"])
                    == title_id
                )

    @patch.object(RemoteFilePullTask, "run")
    @patch("tasks.scheduled.update_switch_titledb.log")
    async def test_completion_log(
        self,
        mock_log: MagicMock,
        mock_super_run: MagicMock,
        task: UpdateSwitchTitleDBTask,
        sample_json_content: bytes,
    ) -> None:
        mock_super_run.return_value = sample_json_content

        await task.run()

        mock_log.info.assert_called_with("Scheduled switch titledb update completed!")

    def test_runnable_with_the_scheduled_update_off(
        self, task: UpdateSwitchTitleDBTask
    ) -> None:
        """The setting ships false, and a failed rebuild is not queued again."""
        assert replace(task.spec, enabled=False).can_run_manually is True

    def test_task_instance(self) -> None:
        """Test that the module-level task instance is created correctly"""
        assert isinstance(update_switch_titledb_task, UpdateSwitchTitleDBTask)
        assert (
            update_switch_titledb_task.url
            == "https://raw.githubusercontent.com/blawar/titledb/master/US.en.json"
        )
