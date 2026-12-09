import os
import sqlite3
from dataclasses import replace
from typing import IO, Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_mock import MockerFixture

from config import LAUNCHBOX_API_ENABLED, TASK_TIMEOUT
from handler.dump_store import DumpWriter, EmptyDumpError, decode
from handler.metadata.launchbox_handler.handler import LaunchboxHandler
from handler.metadata.launchbox_handler.types import (
    LAUNCHBOX_ALTERNATE_NAME_TABLE,
    LAUNCHBOX_FILES_TABLE,
    LAUNCHBOX_FOLDED_NAME_TABLE,
    LAUNCHBOX_IMAGE_TABLE,
    LAUNCHBOX_MAME_TABLE,
    LAUNCHBOX_METADATA_STORE,
    LAUNCHBOX_METADATA_TABLE,
    LAUNCHBOX_NAME_TABLE,
)
from tasks.scheduled.update_launchbox_metadata import (
    UpdateLaunchboxMetadataTask,
    update_launchbox_metadata_task,
)
from tasks.tasks import RemoteFilePullTask

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")


def _read_fixture(name: str) -> bytes:
    with open(os.path.join(FIXTURES_DIR, name), "rb") as f:
        return f.read()


def _rows(table: str) -> dict[str, Any]:
    """Return every record of one table in the built store."""
    conn = sqlite3.connect(LAUNCHBOX_METADATA_STORE.path)
    try:
        return {
            key: decode(value)
            for key, value in conn.execute(f"SELECT key, value FROM {table}")
        }
    finally:
        conn.close()


@pytest.fixture
def task() -> UpdateLaunchboxMetadataTask:
    return UpdateLaunchboxMetadataTask()


@pytest.fixture
def sample_zip_content() -> bytes:
    return _read_fixture("sample_metadata.zip")


@pytest.fixture
def empty_elements_zip_content() -> bytes:
    return _read_fixture("sample_metadata_with_empty_elements.zip")


@pytest.fixture
def corrupt_zip_content() -> bytes:
    return b"not a valid zip file"


class TestUpdateLaunchboxMetadataTask:
    def test_task_initialization(self, task: UpdateLaunchboxMetadataTask) -> None:
        assert task.spec.description == "Updates the LaunchBox metadata store"
        assert task.url == "https://gamesdb.launchbox-app.com/Metadata.zip"

    def test_task_instance_creation(self) -> None:
        assert isinstance(update_launchbox_metadata_task, UpdateLaunchboxMetadataTask)

    @patch.object(RemoteFilePullTask, "run")
    async def test_run_when_launchbox_api_enabled(
        self,
        mock_super_run: MagicMock,
        task: UpdateLaunchboxMetadataTask,
        sample_zip_content: bytes,
    ) -> None:
        mock_super_run.return_value = sample_zip_content

        await task.run()

        mock_super_run.assert_called_once_with()
        assert LAUNCHBOX_METADATA_STORE.exists()

    async def test_run_when_launchbox_api_disabled(
        self, task: UpdateLaunchboxMetadataTask, mocker: MockerFixture
    ) -> None:
        mocker.patch.object(LaunchboxHandler, "is_cloud_enabled", return_value=False)
        mock_log = mocker.patch("tasks.scheduled.update_launchbox_metadata.log")

        await task.run()

        mock_log.warning.assert_called_once_with(
            "Launchbox API is not enabled, skipping metadata update"
        )
        assert not LAUNCHBOX_METADATA_STORE.exists()

    @patch.object(RemoteFilePullTask, "run")
    async def test_a_failed_download_fails_the_run(
        self, mock_super_run: MagicMock, task: UpdateLaunchboxMetadataTask
    ) -> None:
        mock_super_run.side_effect = RuntimeError("Could not reach the dump")

        with pytest.raises(RuntimeError, match="Could not reach the dump"):
            await task.run()

    @patch.object(RemoteFilePullTask, "run")
    async def test_run_with_corrupt_zip_file(
        self,
        mock_super_run: MagicMock,
        task: UpdateLaunchboxMetadataTask,
        corrupt_zip_content: bytes,
    ) -> None:
        """A corrupt archive fails the run rather than finishing empty."""
        mock_super_run.return_value = corrupt_zip_content

        with pytest.raises(
            RuntimeError, match="Could not read the LaunchBox metadata archive"
        ):
            await task.run()

        assert not LAUNCHBOX_METADATA_STORE.exists()

    @patch.object(RemoteFilePullTask, "run")
    @patch("tasks.scheduled.update_launchbox_metadata.log")
    async def test_run_successful_completion(
        self,
        mock_log: MagicMock,
        mock_super_run: MagicMock,
        task: UpdateLaunchboxMetadataTask,
        sample_zip_content: bytes,
    ) -> None:
        mock_super_run.return_value = sample_zip_content

        await task.run()

        mock_log.info.assert_called_with(
            "Scheduled launchbox metadata update completed!"
        )

    @patch.object(RemoteFilePullTask, "run")
    async def test_builds_every_table(
        self,
        mock_super_run: MagicMock,
        task: UpdateLaunchboxMetadataTask,
        sample_zip_content: bytes,
    ) -> None:
        mock_super_run.return_value = sample_zip_content

        await task.run()

        # The fixture pads one entry per index, as a pretty-printed dump does.
        # Keys come out normalized, and the Files key carries its platform,
        # since one dump filename exists on several systems.
        assert set(_rows(LAUNCHBOX_METADATA_TABLE)) == {"12345", "67890"}

        # The title indexes point at the record, rather than repeating it.
        assert _rows(LAUNCHBOX_NAME_TABLE) == {
            "super mario 64:Nintendo 64": "12345",
            "crash bandicoot:PlayStation": "67890",
        }
        assert sorted(_rows(LAUNCHBOX_FOLDED_NAME_TABLE).values()) == [
            "12345",
            "67890",
        ]
        assert _rows(LAUNCHBOX_ALTERNATE_NAME_TABLE) == {
            "super mario 64 (usa)": "12345"
        }

        # Images keep only the fields media selection reads.
        assert _rows(LAUNCHBOX_IMAGE_TABLE) == {
            "12345": [
                {"FileName": "super_mario_64.jpg", "Type": "Cover"},
                {"FileName": "super_mario_64_screenshot.jpg", "Type": "Screenshot"},
            ]
        }

        # A table keeps its reader's field, never one the key already carries.
        assert _rows(LAUNCHBOX_FILES_TABLE) == {
            "super mario 64 (usa):Nintendo 64": {"GameName": "Super Mario 64"},
            "crash bandicoot (usa):PlayStation": {"GameName": "Crash Bandicoot"},
        }
        assert _rows(LAUNCHBOX_MAME_TABLE) == {
            "mario.zip": {"Name": "Super Mario Bros."},
            "pacman.zip": {"Name": "Pac-Man"},
        }

    @patch.object(RemoteFilePullTask, "run")
    async def test_an_archive_without_records_keeps_the_previous_store(
        self,
        mock_super_run: MagicMock,
        task: UpdateLaunchboxMetadataTask,
        sample_zip_content: bytes,
        empty_elements_zip_content: bytes,
    ) -> None:
        """Records with empty elements are skipped, which leaves nothing to swap in."""
        mock_super_run.return_value = sample_zip_content
        await task.run()

        mock_super_run.return_value = empty_elements_zip_content
        with pytest.raises(EmptyDumpError):
            await task.run()

        assert set(_rows(LAUNCHBOX_METADATA_TABLE)) == {"12345", "67890"}

    @patch.object(RemoteFilePullTask, "run")
    async def test_a_failed_run_keeps_the_previous_store(
        self,
        mock_super_run: MagicMock,
        task: UpdateLaunchboxMetadataTask,
        sample_zip_content: bytes,
        corrupt_zip_content: bytes,
    ) -> None:
        mock_super_run.return_value = sample_zip_content
        await task.run()

        mock_super_run.return_value = corrupt_zip_content
        with pytest.raises(RuntimeError):
            await task.run()

        assert set(_rows(LAUNCHBOX_METADATA_TABLE)) == {"12345", "67890"}
        assert list(LAUNCHBOX_METADATA_STORE.directory.iterdir()) == [
            LAUNCHBOX_METADATA_STORE.path
        ]

    @patch.object(RemoteFilePullTask, "run")
    async def test_store_is_absent_until_the_import_finishes(
        self,
        mock_super_run: MagicMock,
        task: UpdateLaunchboxMetadataTask,
        sample_zip_content: bytes,
    ) -> None:
        """The heartbeat reads a partial import as no store at all."""
        mock_super_run.return_value = sample_zip_content
        seen_mid_import: list[bool] = []

        def import_files(_source: IO[bytes], _writer: DumpWriter) -> None:
            seen_mid_import.append(LAUNCHBOX_METADATA_STORE.exists())

        with patch.dict(
            "tasks.scheduled.update_launchbox_metadata.ARCHIVE_IMPORTERS",
            {"Files.xml": import_files},
        ):
            await task.run()

        assert seen_mid_import == [False]
        assert LAUNCHBOX_METADATA_STORE.exists()


class TestManualRunGate:
    def test_runnable_when_only_the_provider_is_enabled(
        self, task: UpdateLaunchboxMetadataTask
    ) -> None:
        """Enabling LaunchBox without the cron must still leave a way to fill
        the store, otherwise the provider silently matches nothing."""
        assert task.spec.manual_run_when_disabled is LAUNCHBOX_API_ENABLED
        spec = replace(task.spec, enabled=False, manual_run_when_disabled=True)
        assert spec.can_run_manually is True

    def test_runnable_when_scheduled(self, task: UpdateLaunchboxMetadataTask) -> None:
        spec = replace(task.spec, enabled=True, manual_run_when_disabled=False)
        assert spec.can_run_manually is True

    def test_not_runnable_when_launchbox_is_off(
        self, task: UpdateLaunchboxMetadataTask
    ) -> None:
        spec = replace(task.spec, enabled=False, manual_run_when_disabled=False)
        assert spec.can_run_manually is False

    def test_timeout_is_generous(self, task: UpdateLaunchboxMetadataTask) -> None:
        """Downloading ~100MB and parsing ~500MB overruns the default timeout."""
        assert task.spec.timeout >= 30 * 60
        assert task.spec.timeout >= TASK_TIMEOUT
