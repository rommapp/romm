import asyncio
import itertools
import time
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock

import pytest
import socketio
from pytest_mock import MockerFixture
from rq import Worker
from rq.exceptions import (
    AbandonedJobError,
    DeserializationError,
    InvalidJobOperation,
)
from rq.job import Job, JobStatus
from rq.timeouts import JobTimeoutException
from tests.scan_job_stubs import (
    NON_SCAN_FUNC,
    make_job,
    make_scoped_job,
    make_task_job,
    patch_held_scan_request_lock,
    patch_scan_jobs,
)

from config.config_manager import config_manager
from endpoints.responses.platform import PlatformSchema
from endpoints.responses.rom import SimpleRomSchema
from endpoints.sockets import scan as scan_module
from endpoints.sockets.scan import (
    ScanPayload,
    ScanStats,
    _ancestor_paths,
    _identify_rom,
    _scan_selected_roms,
    _should_extract_title_ids,
    _should_hash_incrementally,
    _should_reparse_tags,
    authorize_scan,
    scan_handler,
    scan_platforms,
    should_scan_rom,
    stop_scan_handler,
)
from exceptions.fs_exceptions import FolderStructureNotMatchException
from exceptions.socket_exceptions import ScanStoppedException
from handler import notification_handler
from handler import scan_handler as scan_handler_module
from handler.audit_handler import SYSTEM_ACTOR
from handler.auth import permission_events
from handler.auth.constants import Scope
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database import (
    db_collection_handler,
    db_permission_handler,
    db_platform_handler,
    db_rom_handler,
    db_user_handler,
)
from handler.database.roms_handler import ScannedRom, StoredRom, SyncedRomFiles
from handler.filesystem import (
    fs_firmware_handler,
    fs_platform_handler,
    fs_resource_handler,
    fs_rom_handler,
)
from handler.filesystem.roms_handler import (
    FSRom,
    FSRomsHandler,
    ParsedRomFiles,
    ParsedTags,
)
from handler.jobs.scan import SCAN_PLATFORMS_FUNC
from handler.metadata import meta_gamelist_handler
from handler.redis_handler import async_cache, redis_lock, scan_queue
from handler.roms.files import RomFilesRefresh
from handler.scan import new_roms as new_roms_module
from handler.scan import reassociation as reassociation_module
from handler.scan import unchanged as unchanged_module
from handler.scan.audience import ScanAudience
from handler.scan.sources import MetadataSource, ScanType
from handler.socket_handler import socket_handler, user_room
from models.audit_event import AuditAction
from models.firmware import Firmware
from models.notification import NotificationKind, NotificationLevel
from models.platform import Platform
from models.rom import QuickScanRom, Rom, RomFile, RomFileCategory, RomIdentity
from utils.gamelist_exporter import GamelistExporter
from utils.pegasus_exporter import PegasusExporter
from utils.platform_slugs import UniversalPlatformSlug as UPS

# A platform IGDB and MobyGames both cover, so rescans can consult either.
N64 = Platform(slug="n64", igdb_id=4, moby_id=9)


# The user every scan in this module reports to, who sees the whole library.
VIEWER_ID = 1


@pytest.fixture(autouse=True)
def one_viewer(mocker):
    mocker.patch.object(
        db_permission_handler,
        "get_user_visibilities",
        return_value={VIEWER_ID: UNRESTRICTED},
    )


def _audience(socket_manager: socketio.AsyncRedisManager) -> ScanAudience:
    return ScanAudience.load(socket_manager)


@pytest.fixture
def scan_job(mocker):
    """A current scan job whose meta updates land on `job.meta`."""
    job = make_job(SCAN_PLATFORMS_FUNC)
    mocker.patch.object(scan_module, "get_current_job", return_value=job)
    mocker.patch.object(scan_module, "update_job_meta", side_effect=job.meta.update)
    return job


@pytest.fixture
def hold_everything_back(mocker):
    """An interval no test can outrun, so coalescing is what decides."""
    mocker.patch.object(scan_module, "SCAN_STATS_PUBLISH_INTERVAL", 3600)


class TestScanStatsPublishing:
    """Counters are exact on every increment; only the reporting is coalesced."""

    @pytest.fixture
    def socket_manager(self, mocker):
        mocker.patch.object(scan_module, "update_job_meta")
        return AsyncMock()

    async def test_reports_once_for_a_burst_of_increments(
        self, hold_everything_back, socket_manager
    ):
        stats = ScanStats()
        audience = _audience(socket_manager)

        for _ in range(50):
            await stats.increment(audience=audience, scanned_roms=1)

        # The first increment reports, the rest ride along with it.
        socket_manager.emit.assert_awaited_once()
        assert stats.scanned_roms == 50

    async def test_flush_reports_what_a_burst_held_back(
        self, hold_everything_back, socket_manager
    ):
        stats = ScanStats()
        audience = _audience(socket_manager)
        for _ in range(5):
            await stats.increment(audience=audience, scanned_roms=1)
        socket_manager.emit.reset_mock()

        await stats.flush(audience)

        assert socket_manager.emit.await_args.args[1]["scanned_roms"] == 5

    async def test_flush_is_quiet_with_nothing_held_back(self, mocker, socket_manager):
        mocker.patch.object(scan_module, "SCAN_STATS_PUBLISH_INTERVAL", 0)
        stats = ScanStats()
        audience = _audience(socket_manager)
        await stats.increment(audience=audience, scanned_roms=1)
        socket_manager.emit.reset_mock()

        await stats.flush(audience)

        socket_manager.emit.assert_not_awaited()

    async def test_a_phase_boundary_reports_immediately(
        self, hold_everything_back, socket_manager
    ):
        stats = ScanStats()
        audience = _audience(socket_manager)
        await stats.increment(audience=audience, scanned_roms=1)
        socket_manager.emit.reset_mock()

        await stats.update(audience=audience, total_roms=12)

        assert socket_manager.emit.await_args.args[1]["total_roms"] == 12

    async def test_the_first_report_survives_a_clock_reading_near_zero(
        self, mocker, socket_manager
    ):
        # A monotonic clock counting from boot can read below the interval, and
        # the first report must not be coalesced against a scan that never ran.
        mocker.patch.object(time, "monotonic", return_value=0.01)
        stats = ScanStats()
        audience = _audience(socket_manager)

        await stats.increment(audience=audience, scanned_roms=1)

        socket_manager.emit.assert_awaited_once()


def test_scan_stats():
    stats = ScanStats()
    assert stats.scanned_platforms == 0
    assert stats.new_platforms == 0
    assert stats.identified_platforms == 0
    assert stats.scanned_roms == 0
    assert stats.new_roms == 0
    assert stats.identified_roms == 0
    assert stats.scanned_firmware == 0
    assert stats.new_firmware == 0

    stats.scanned_platforms += 1
    stats.new_platforms += 1
    stats.identified_platforms += 1
    stats.scanned_roms += 1
    stats.new_roms += 1
    stats.identified_roms += 1
    stats.scanned_firmware += 1
    stats.new_firmware += 1

    assert stats.scanned_platforms == 1
    assert stats.new_platforms == 1
    assert stats.identified_platforms == 1
    assert stats.scanned_roms == 1
    assert stats.new_roms == 1
    assert stats.identified_roms == 1
    assert stats.scanned_firmware == 1
    assert stats.new_firmware == 1


async def test_merging_scan_stats():
    stats = ScanStats(
        scanned_platforms=1,
        new_platforms=2,
        identified_platforms=3,
        scanned_roms=4,
        new_roms=5,
        identified_roms=6,
        scanned_firmware=7,
        new_firmware=8,
    )

    await stats.update(
        audience=_audience(Mock(spec=socketio.AsyncRedisManager)),
        scanned_platforms=stats.scanned_platforms + 10,
        new_platforms=stats.new_platforms + 11,
        identified_platforms=stats.identified_platforms + 12,
        scanned_roms=stats.scanned_roms + 13,
        new_roms=stats.new_roms + 14,
        identified_roms=stats.identified_roms + 15,
        scanned_firmware=stats.scanned_firmware + 16,
        new_firmware=stats.new_firmware + 17,
    )

    assert stats.scanned_platforms == 11
    assert stats.new_platforms == 13
    assert stats.identified_platforms == 15
    assert stats.scanned_roms == 17
    assert stats.new_roms == 19
    assert stats.identified_roms == 21
    assert stats.scanned_firmware == 23
    assert stats.new_firmware == 25


@pytest.fixture
def patched(mocker):
    """Patch the collaborators of scan_platforms so a scan can be driven whole."""
    socket_manager = AsyncMock()
    mocker.patch.object(scan_module, "_get_socket_manager", return_value=socket_manager)
    mocker.patch.object(
        fs_platform_handler,
        "get_platforms",
        AsyncMock(return_value=["existing", "new1", "new2"]),
    )
    # Each platform reports 100 roms on disk.
    mocker.patch.object(fs_rom_handler, "count_roms", AsyncMock(return_value=100))
    mocker.patch.object(meta_gamelist_handler, "clear_cache")
    mocker.patch.object(db_platform_handler, "mark_missing_platforms", return_value=[])
    # The "existing" platform is already in the database; "new1"/"new2" are not.
    existing_platform = MagicMock(id=1, fs_slug="existing")
    mocker.patch.object(
        db_platform_handler,
        "get_platforms",
        return_value=[existing_platform],
    )
    mocker.patch.object(db_rom_handler, "invalidate_filter_values_cache")
    config = MagicMock()
    config.GAMELIST_AUTO_EXPORT_ON_SCAN = False
    config.PEGASUS_AUTO_EXPORT_ON_SCAN = False
    mocker.patch.object(config_manager, "get_config", return_value=config)

    # Skip the actual per-platform scanning, returning the stats unchanged.
    async def fake_identify(**kwargs):
        return kwargs["scan_stats"]

    mocker.patch.object(scan_module, "_identify_platform", side_effect=fake_identify)
    return socket_manager


class TestScanFailureReporting:
    """A failed scan still reports the progress it made before saying it failed."""

    async def test_a_failure_publishes_what_an_increment_held_back(
        self, patched, hold_everything_back, mocker
    ):
        update_job_meta = mocker.patch.object(scan_module, "update_job_meta")

        async def scan_then_fail(**kwargs):
            await kwargs["scan_stats"].increment(
                audience=kwargs["audience"], scanned_roms=7
            )
            raise RuntimeError("boom")

        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=scan_then_fail
        )

        with pytest.raises(RuntimeError):
            await scan_platforms(platform_ids=[], metadata_sources=[])

        assert update_job_meta.call_args.args[0]["scan_stats"]["scanned_roms"] == 7
        assert patched.emit.await_args.args[0] == "scan:done_ko"


class TestScanClearsTheGalleryCache:
    @pytest.fixture
    def steps(self, patched: AsyncMock, mocker: MockerFixture) -> list[str]:
        steps: list[str] = []
        mocker.patch.object(scan_module, "redis_client")
        mocker.patch.object(
            db_rom_handler,
            "invalidate_filter_values_cache",
            side_effect=lambda: steps.append("cleared"),
        )

        async def emit(event: str, *_: object, **__: object) -> None:
            if event.startswith("scan:done"):
                steps.append(event)

        patched.emit.side_effect = emit
        return steps

    async def test_a_finished_scan_clears_before_it_reports(self, steps: list[str]):
        await scan_platforms(platform_ids=[], metadata_sources=[])

        assert steps == ["cleared", "scan:done"]

    async def test_a_stopped_scan_clears_before_it_reports(
        self, steps: list[str], mocker: MockerFixture
    ):
        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=ScanStoppedException()
        )

        await scan_platforms(platform_ids=[], metadata_sources=[])

        assert steps == ["cleared", "scan:done"]

    async def test_a_failed_scan_clears_before_it_reports(
        self, steps: list[str], mocker: MockerFixture
    ):
        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=RuntimeError("boom")
        )

        with pytest.raises(RuntimeError, match="boom"):
            await scan_platforms(platform_ids=[], metadata_sources=[])

        assert steps == ["cleared", "scan:done_ko"]


class TestScanEventsReachOnlyTheirAudience:
    """A user hears nothing of what is hidden from them, not even through counts."""

    RESTRICTED_ID = 2

    @pytest.fixture
    def restricted_viewer(self, mocker):
        mocker.patch.object(
            db_permission_handler,
            "get_user_visibilities",
            return_value={
                VIEWER_ID: UNRESTRICTED,
                self.RESTRICTED_ID: RomVisibilityFilter(
                    hidden_platform_ids=frozenset({99})
                ),
            },
        )

    @staticmethod
    def _sent(socket_manager: AsyncMock, event: str) -> list[tuple[Any, list[str]]]:
        return [
            (call.args[1], call.kwargs["to"])
            for call in socket_manager.emit.await_args_list
            if call.args[0] == event
        ]

    @pytest.mark.parametrize("hidden", [True, False])
    async def test_a_rom_is_reported_only_to_users_who_can_see_it(
        self, rom: Rom, hidden: bool
    ):
        loaded = db_rom_handler.get_rom(rom.id)
        assert loaded is not None
        socket_manager = AsyncMock()
        audience = ScanAudience(
            socket_manager,
            {
                VIEWER_ID: UNRESTRICTED,
                self.RESTRICTED_ID: RomVisibilityFilter(
                    hidden_rom_ids=frozenset({rom.id} if hidden else ())
                ),
            },
        )

        await scan_handler_module.emit_scanning_rom(audience, loaded, is_new=False)

        expected = [user_room(VIEWER_ID)]
        if not hidden:
            expected.append(user_room(self.RESTRICTED_ID))
        assert [to for _, to in self._sent(socket_manager, "scan:scanning_rom")] == [
            expected
        ]

    async def test_an_identifying_unrated_rom_is_held_from_age_ruled_users(
        self, rom: Rom
    ):
        loaded = db_rom_handler.get_rom(rom.id)
        assert loaded is not None
        assert loaded.min_age is None
        socket_manager = AsyncMock()
        audience = ScanAudience(
            socket_manager,
            {
                VIEWER_ID: UNRESTRICTED,
                self.RESTRICTED_ID: RomVisibilityFilter(age_limit=13),
            },
        )

        await scan_handler_module.emit_scanning_rom(
            audience, loaded, is_new=True, identifying=True
        )

        assert self._sent(socket_manager, "scan:scanning_rom")[0][1] == [
            user_room(VIEWER_ID)
        ]

    async def test_restricted_users_get_null_counts(
        self, patched, restricted_viewer, mocker
    ):
        mocker.patch.object(scan_module, "update_job_meta")

        await scan_platforms(platform_ids=[], metadata_sources=[])

        totals, nulled = self._sent(patched, "scan:update_stats")
        assert totals[0]["total_roms"] == 300
        assert totals[1] == [user_room(VIEWER_ID)]
        assert nulled[0] == dict.fromkeys(totals[0])
        assert nulled[1] == [user_room(self.RESTRICTED_ID)]
        (_, done_to), (nulled_done, _) = self._sent(patched, "scan:done")
        assert done_to == [user_room(VIEWER_ID)]
        assert set(nulled_done.values()) == {None}

    async def test_restricted_users_are_not_told_why_a_scan_failed(
        self, patched, restricted_viewer, mocker
    ):
        mocker.patch.object(
            scan_module,
            "_identify_platform",
            side_effect=RuntimeError("cannot read /romm/library/secret"),
        )

        with pytest.raises(RuntimeError):
            await scan_platforms(platform_ids=[], metadata_sources=[])

        assert self._sent(patched, "scan:done_ko") == [
            ("cannot read /romm/library/secret", [user_room(VIEWER_ID)]),
            (scan_module._SCAN_FAILED_REDACTED, [user_room(self.RESTRICTED_ID)]),
        ]

    async def test_a_user_restricted_during_the_last_platform_gets_null_counts(
        self, patched, mocker
    ):
        mocker.patch.object(scan_module, "update_job_meta")
        get_visibilities = mocker.patch.object(
            db_permission_handler,
            "get_user_visibilities",
            return_value={VIEWER_ID: UNRESTRICTED, self.RESTRICTED_ID: UNRESTRICTED},
        )

        async def restrict_during_the_last_platform(**kwargs):
            if kwargs["platform_slug"] == "new2":
                get_visibilities.return_value = {
                    VIEWER_ID: UNRESTRICTED,
                    self.RESTRICTED_ID: RomVisibilityFilter(age_limit=13),
                }
            return kwargs["scan_stats"]

        mocker.patch.object(
            scan_module,
            "_identify_platform",
            side_effect=restrict_during_the_last_platform,
        )

        await scan_platforms(platform_ids=[], metadata_sources=[])

        (_, done_to), (nulled_done, nulled_to) = self._sent(patched, "scan:done")
        assert done_to == [user_room(VIEWER_ID)]
        assert nulled_to == [user_room(self.RESTRICTED_ID)]
        assert set(nulled_done.values()) == {None}

    async def test_a_failed_reload_still_reports_the_failure(
        self, patched, restricted_viewer, mocker
    ):
        async def lose_the_database(**kwargs):
            mocker.patch.object(
                db_permission_handler,
                "get_user_visibilities",
                side_effect=RuntimeError("database is gone"),
            )
            raise RuntimeError("database is gone")

        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=lose_the_database
        )

        with pytest.raises(RuntimeError):
            await scan_platforms(platform_ids=[], metadata_sources=[])

        assert self._sent(patched, "scan:done_ko") == [
            ("database is gone", [user_room(VIEWER_ID)]),
            (scan_module._SCAN_FAILED_REDACTED, [user_room(self.RESTRICTED_ID)]),
        ]


class TestScanEndNotification:
    """A scan leaves a notification of how it ended, except a rescan of named roms."""

    @pytest.fixture
    def notify_scan_end(self, mocker):
        return mocker.patch.object(scan_module, "notify_scan_end", AsyncMock())

    async def test_a_finished_scan_reports_its_stats(self, patched, notify_scan_end):
        result = await scan_platforms(
            platform_ids=[], metadata_sources=[], started_by_user_id=3
        )

        notify_scan_end.assert_awaited_once_with(3, result)

    async def test_a_failed_scan_reports_the_error(
        self, patched, notify_scan_end, mocker
    ):
        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=RuntimeError("boom")
        )

        with pytest.raises(RuntimeError):
            await scan_platforms(
                platform_ids=[], metadata_sources=[], started_by_user_id=3
            )

        notify_scan_end.assert_awaited_once_with(3, "boom")

    async def test_a_stopped_scan_leaves_none(self, patched, notify_scan_end, mocker):
        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=ScanStoppedException()
        )
        mocker.patch.object(scan_module, "redis_client")

        await scan_platforms(platform_ids=[], metadata_sources=[], started_by_user_id=3)

        notify_scan_end.assert_not_awaited()


class TestScanAudit:
    """A scan leaves a start and an end in the audit log, however it ends."""

    @pytest.fixture
    def record(self, mocker):
        mocker.patch.object(scan_module, "notify_scan_end", AsyncMock())
        return mocker.patch.object(scan_module, "record")

    async def test_a_finished_scan_records_its_start_and_stats(self, patched, record):
        await scan_platforms(platform_ids=[], metadata_sources=[])

        start, finish = record.call_args_list
        assert start.args[:2] == (AuditAction.SCAN_START, SYSTEM_ACTOR)
        assert finish.args[0] == AuditAction.SCAN_FINISH
        assert finish.kwargs["data"]["status"] == "completed"
        assert "new_roms" in finish.kwargs["data"]

    async def test_a_failed_scan_records_the_error(self, patched, record, mocker):
        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=RuntimeError("boom")
        )

        with pytest.raises(RuntimeError):
            await scan_platforms(platform_ids=[], metadata_sources=[])

        data = record.call_args.kwargs["data"]
        assert (data["status"], data["error"]) == ("failed", "boom")

    async def test_a_stopped_scan_says_so(self, patched, record, mocker):
        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=ScanStoppedException()
        )
        mocker.patch.object(scan_module, "redis_client")

        await scan_platforms(platform_ids=[], metadata_sources=[])

        assert record.call_args.kwargs["data"]["status"] == "stopped"


class TestNotifyScanEnd:
    """Who hears about a scan's end depends on who started it."""

    @pytest.fixture
    def notify(self, mocker):
        return mocker.patch.object(notification_handler, "notify", AsyncMock())

    @pytest.fixture
    def notify_admins(self, mocker):
        return mocker.patch.object(notification_handler, "notify_admins", AsyncMock())

    async def test_the_starter_hears_of_a_quiet_scan(self, notify, notify_admins):
        await scan_module.notify_scan_end(3, ScanStats(scanned_roms=5))

        user_id, kind, level, data = notify.await_args.args
        assert (user_id, kind, level) == (
            3,
            NotificationKind.SCAN_COMPLETED,
            NotificationLevel.SUCCESS,
        )
        assert data["scanned_roms"] == 5
        notify_admins.assert_not_awaited()

    async def test_the_starter_hears_of_a_failure(self, notify, notify_admins):
        await scan_module.notify_scan_end(3, "boom")

        user_id, kind, _, data = notify.await_args.args
        assert (user_id, kind, data) == (
            3,
            NotificationKind.SCAN_FAILED,
            {"error": "boom"},
        )

    async def test_an_unattended_scan_that_changed_nothing_stays_quiet(
        self, notify, notify_admins
    ):
        await scan_module.notify_scan_end(None, ScanStats(scanned_roms=5))

        notify.assert_not_awaited()
        notify_admins.assert_not_awaited()

    async def test_an_unattended_scan_that_found_games_tells_the_admins(
        self, notify, notify_admins
    ):
        await scan_module.notify_scan_end(None, ScanStats(new_roms=2))

        assert notify_admins.await_args.args[0] == NotificationKind.SCAN_COMPLETED
        notify.assert_not_awaited()

    async def test_an_unattended_failure_tells_the_admins(self, notify, notify_admins):
        await scan_module.notify_scan_end(None, "boom")

        assert notify_admins.await_args.args[0] == NotificationKind.SCAN_FAILED


class TestScanTotals:
    """The scan tracker totals must reflect the platforms/roms actually scanned."""

    async def test_new_platforms_total_excludes_existing(self, patched, mocker):
        """NEW_PLATFORMS totals must skip platforms already in the database."""
        result = await scan_platforms(
            platform_ids=[],
            metadata_sources=[],
            scan_type=ScanType.NEW_PLATFORMS,
        )

        # Only the two new platforms (and their roms) should be counted.
        assert result.total_platforms == 2
        assert result.total_roms == 200

    async def test_complete_scan_counts_all_selected(self, patched, mocker):
        """COMPLETE totals include every filesystem platform being scanned."""
        mocker.patch.object(
            db_platform_handler,
            "get_platform_by_fs_slug",
            return_value=MagicMock(),
        )

        result = await scan_platforms(
            platform_ids=[],
            metadata_sources=[],
            scan_type=ScanType.COMPLETE,
        )

        assert result.total_platforms == 3
        assert result.total_roms == 300

    async def test_scan_selected_filesystem_slug(self, patched, mocker):
        """A never-scanned folder can be targeted by its filesystem slug."""
        result = await scan_platforms(
            platform_ids=[],
            metadata_sources=[],
            scan_type=ScanType.QUICK,
            platform_fs_slugs=["new1"],
        )

        # Only the selected folder is scanned, not every filesystem platform.
        assert result.total_platforms == 1
        assert result.total_roms == 100


class TestScanAutoExport:
    """Auto-export after a scan only rewrites the platforms the scan covered."""

    @pytest.fixture(
        params=[
            ("GAMELIST_AUTO_EXPORT_ON_SCAN", GamelistExporter),
            ("PEGASUS_AUTO_EXPORT_ON_SCAN", PegasusExporter),
        ],
        ids=["gamelist", "pegasus"],
    )
    def exported_ids(self, request, patched, mocker):
        flag, exporter = request.param
        config = MagicMock()
        config.GAMELIST_AUTO_EXPORT_ON_SCAN = False
        config.PEGASUS_AUTO_EXPORT_ON_SCAN = False
        setattr(config, flag, True)
        mocker.patch.object(config_manager, "get_config", return_value=config)
        existing = MagicMock(id=1, fs_slug="existing")
        # Read once before the scan and again after it has added the new folders.
        mocker.patch.object(
            db_platform_handler,
            "get_platforms",
            side_effect=[
                [existing],
                [
                    existing,
                    MagicMock(id=2, fs_slug="new1"),
                    MagicMock(id=3, fs_slug="new2"),
                ],
            ],
        )
        export = mocker.patch.object(
            exporter,
            "export_platform_to_file",
            AsyncMock(return_value=True),
        )
        return export

    async def test_new_platforms_scan_skips_existing_platforms(self, exported_ids):
        await scan_platforms(
            platform_ids=[],
            metadata_sources=[],
            scan_type=ScanType.NEW_PLATFORMS,
        )

        assert sorted(c.args[0] for c in exported_ids.await_args_list) == [2, 3]

    async def test_quick_scan_exports_every_scanned_platform(self, exported_ids):
        await scan_platforms(
            platform_ids=[], metadata_sources=[], scan_type=ScanType.QUICK
        )

        assert sorted(c.args[0] for c in exported_ids.await_args_list) == [1, 2, 3]


class TestScreenScraperScanReporting:
    """The scan hands ScreenScraper's own bookkeeping to ss_handler, and only
    when the scan actually uses ScreenScraper."""

    @pytest.fixture
    def patched(self, patched, mocker):
        """The shared harness, narrowed to a single platform with no roms."""
        mocker.patch.object(
            fs_platform_handler,
            "get_platforms",
            AsyncMock(return_value=["genesis"]),
        )
        mocker.patch.object(fs_rom_handler, "count_roms", AsyncMock(return_value=0))
        mocker.patch.object(db_platform_handler, "get_platforms", return_value=[])
        return patched

    async def test_begins_a_screenscraper_scan(self, patched, mocker):
        begin = mocker.patch.object(
            scan_module, "begin_ss_scan", new=AsyncMock(return_value=None)
        )

        await scan_platforms(
            platform_ids=[],
            metadata_sources=[MetadataSource.SS],
            scan_type=ScanType.QUICK,
        )

        begin.assert_awaited_once()

    async def test_leaves_screenscraper_state_alone_when_it_is_not_used(
        self, patched, mocker
    ):
        """The state is process-global and DEV_MODE scans run in-process, so a
        scan without ScreenScraper must not clear an overlapping scan's limits
        and skipped ROMs."""
        begin = mocker.patch.object(
            scan_module, "begin_ss_scan", new=AsyncMock(return_value=None)
        )

        await scan_platforms(
            platform_ids=[],
            metadata_sources=[MetadataSource.IGDB],
            scan_type=ScanType.QUICK,
        )

        begin.assert_not_awaited()

    async def test_reports_the_screenscraper_summary_at_the_end(self, patched, mocker):
        mocker.patch.object(
            scan_module, "begin_ss_scan", new=AsyncMock(return_value=None)
        )
        summary = mocker.patch.object(scan_module, "log_ss_scan_summary")

        await scan_platforms(
            platform_ids=[],
            metadata_sources=[MetadataSource.SS],
            scan_type=ScanType.QUICK,
        )

        summary.assert_called_once()

    async def test_stays_quiet_when_screenscraper_is_not_used(self, patched, mocker):
        summary = mocker.patch.object(scan_module, "log_ss_scan_summary")

        await scan_platforms(
            platform_ids=[], metadata_sources=[], scan_type=ScanType.QUICK
        )

        summary.assert_not_called()


class TestShouldScanRom:
    def test_new_platforms_scan_with_no_rom(self):
        """NEW_PLATFORMS should scan when rom is None"""
        result = should_scan_rom(ScanType.NEW_PLATFORMS, N64, None, [], ["igdb"])
        assert result is True

    def test_new_platforms_scan_with_existing_rom(self, rom: Rom):
        """NEW_PLATFORMS should not scan when rom exists"""
        result = should_scan_rom(ScanType.NEW_PLATFORMS, N64, rom, [], ["igdb"])
        assert result is False

    # Test QUICK scan type
    def test_quick_scan_with_no_rom(self):
        """QUICK should scan when rom is None"""
        result = should_scan_rom(ScanType.QUICK, N64, None, [], ["igdb"])
        assert result is True

    def test_quick_scan_with_existing_rom(self, rom: Rom):
        """QUICK should scan an existing rom, to reconcile its files"""
        result = should_scan_rom(ScanType.QUICK, N64, rom, [], ["igdb"])
        assert result is True

    # Test COMPLETE scan type
    def test_complete_scan_always_scans(self, rom: Rom):
        """COMPLETE should scan everything when unscoped, but respect roms_ids when scoped"""
        assert should_scan_rom(ScanType.COMPLETE, N64, None, [], ["igdb"]) is True
        assert should_scan_rom(ScanType.COMPLETE, N64, rom, [], ["igdb"]) is True
        # Scoped scan should not scan/add new filesystem ROMs when rom is None
        assert (
            should_scan_rom(ScanType.COMPLETE, N64, None, [rom.id], ["igdb"]) is False
        )
        # Scoped scan: rom not in list → skip even for COMPLETE
        assert (
            should_scan_rom(ScanType.COMPLETE, N64, rom, [rom.id + 99], ["igdb"])
            is False
        )
        assert should_scan_rom(ScanType.COMPLETE, N64, rom, [rom.id], ["igdb"]) is True

    # Test HASHES scan type
    def test_hashes_scan_always_scans(self, rom: Rom):
        """HASHES should scan everything when unscoped, but respect roms_ids when scoped"""
        assert should_scan_rom(ScanType.HASHES, N64, None, [], ["igdb"]) is True
        assert should_scan_rom(ScanType.HASHES, N64, rom, [], ["igdb"]) is True
        # Scoped scan should not scan/add new filesystem ROMs when rom is None
        assert should_scan_rom(ScanType.HASHES, N64, None, [rom.id], ["igdb"]) is False
        # Scoped scan: rom not in list → skip even for HASHES
        assert (
            should_scan_rom(ScanType.HASHES, N64, rom, [rom.id + 99], ["igdb"]) is False
        )
        assert should_scan_rom(ScanType.HASHES, N64, rom, [rom.id], ["igdb"]) is True

    # Test UNMATCHED scan type
    def test_unmatched_scan_with_no_rom(self):
        """UNMATCHED should not scan when rom is None"""
        result = should_scan_rom(ScanType.UNMATCHED, N64, None, [], ["igdb"])
        assert result is False

    def test_unmatched_scan_with_unmatched_rom(self, rom: Rom):
        """UNMATCHED should scan when rom is unmatched"""
        rom.igdb_id = None
        rom.moby_id = None
        rom.ss_id = None
        rom.ra_id = None
        rom.launchbox_id = None
        result = should_scan_rom(ScanType.UNMATCHED, N64, rom, [], ["igdb"])
        assert result is True

    def test_unmatched_scan_with_identified_rom(self, rom: Rom):
        """UNMATCHED should also scan when rom is identified"""
        rom.igdb_id = 1
        result = should_scan_rom(ScanType.UNMATCHED, N64, rom, [], ["moby"])
        assert result is True

    # Test UPDATE scan type
    def test_update_scan_with_no_rom(self):
        """UPDATE should not scan when rom is None"""
        result = should_scan_rom(ScanType.UPDATE, N64, None, [], ["igdb"])
        assert result is False

    def test_update_scan_with_identified_rom(self, rom: Rom):
        """UPDATE should scan when rom is identified"""
        rom.igdb_id = 1
        result = should_scan_rom(ScanType.UPDATE, N64, rom, [], ["igdb"])
        assert result is True

    def test_update_scan_with_unmatched_rom(self, rom: Rom):
        """UPDATE should not scan when rom is not identified"""
        rom.igdb_id = None
        rom.moby_id = None
        rom.ss_id = None
        rom.ra_id = None
        rom.launchbox_id = None
        result = should_scan_rom(ScanType.UPDATE, N64, rom, [], ["igdb"])
        assert result is False

    def test_unmatched_scan_retries_an_id_without_metadata(self, rom: Rom):
        rom.igdb_id = 1
        rom.igdb_metadata = {}
        assert should_scan_rom(ScanType.UNMATCHED, N64, rom, [], ["igdb"]) is True

        rom.igdb_metadata = {"total_rating": "90"}
        assert should_scan_rom(ScanType.UNMATCHED, N64, rom, [], ["igdb"]) is False

    def test_unmatched_scan_skips_a_source_the_platform_lacks(self, rom: Rom):
        rom.igdb_id = 1
        rom.igdb_metadata = {"total_rating": "90"}
        rom.libretro_id = None
        sources = ["igdb", "libretro"]

        assert should_scan_rom(ScanType.UNMATCHED, N64, rom, [], sources) is True
        not_covered = Platform(slug="not-a-platform", igdb_id=4)
        assert (
            should_scan_rom(ScanType.UNMATCHED, not_covered, rom, [], sources) is False
        )

    def test_playmatch_alone_picks_no_rom(self, rom: Rom):
        rom.igdb_id = 1
        rom.igdb_metadata = {"total_rating": "90"}
        sources = ["igdb", "playmatch"]

        assert should_scan_rom(ScanType.UNMATCHED, N64, rom, [], sources) is False
        assert should_scan_rom(ScanType.UPDATE, N64, rom, [], ["playmatch"]) is False

    # Test rom_ids parameter
    def test_scan_when_rom_id_in_list(self, rom: Rom):
        """Should scan when rom.id is in roms_ids list regardless of scan type"""
        rom.id = 1
        roms_ids = [1, 2, 3]

        # Test with different scan types
        for scan_type in [
            ScanType.QUICK,
            ScanType.UNMATCHED,
            ScanType.UPDATE,
        ]:
            result = should_scan_rom(scan_type, N64, rom, roms_ids, ["igdb"])
            assert result is True

    def test_no_scan_when_rom_id_not_in_list(self, rom: Rom):
        """When roms_ids is non-empty, scan is scoped: roms outside the list are skipped for every scan type"""
        rom.id = 4
        rom.igdb_id = None
        rom.moby_id = None
        rom.ss_id = None
        rom.ra_id = None
        rom.launchbox_id = None
        roms_ids = [1, 2, 3]

        for scan_type in [
            ScanType.NEW_PLATFORMS,
            ScanType.QUICK,
            ScanType.UPDATE,
            ScanType.UNMATCHED,
            ScanType.COMPLETE,
            ScanType.HASHES,
        ]:
            assert should_scan_rom(scan_type, N64, rom, roms_ids, ["igdb"]) is False

    # Edge cases
    def test_empty_roms_ids_list(self, rom: Rom):
        """Test behavior with empty roms_ids list"""
        rom.id = 1
        rom.igdb_id = 1

        assert should_scan_rom(ScanType.UPDATE, N64, rom, [], ["igdb"]) is True
        assert should_scan_rom(ScanType.NEW_PLATFORMS, N64, rom, [], ["igdb"]) is False

    def test_rom_id_type_conversion(self, rom: Rom):
        """Test that rom.id (int) is properly compared with roms_ids (list of strings)"""
        rom.id = 123
        roms_ids = [123, 456]

        # This should scan because 123 should match "123"
        result = should_scan_rom(ScanType.QUICK, N64, rom, roms_ids, ["igdb"])
        assert result is True

    @pytest.mark.parametrize(
        "scan_type,rom_exists,is_identified,rom_in_list,expected",
        [
            # Comprehensive test matrix
            (ScanType.NEW_PLATFORMS, False, None, False, False),
            (ScanType.NEW_PLATFORMS, True, True, False, False),
            (ScanType.NEW_PLATFORMS, True, True, True, True),
            (ScanType.QUICK, False, None, False, True),
            (ScanType.QUICK, True, True, False, True),
            (ScanType.COMPLETE, False, None, False, True),
            (ScanType.COMPLETE, True, False, False, True),
            (ScanType.HASHES, False, None, False, True),
            (ScanType.HASHES, True, False, False, True),
            (ScanType.UNMATCHED, True, False, False, True),
            (ScanType.UNMATCHED, True, True, False, False),
            (ScanType.UPDATE, True, True, False, True),
        ],
    )
    def test_comprehensive_scenarios(
        self,
        scan_type,
        rom_exists,
        is_identified,
        rom_in_list,
        expected,
    ):
        """Test comprehensive scenarios with different combinations"""
        rom: Rom = Mock(spec=Rom)
        roms_ids = []

        if rom_exists:
            rom.id = 1
            if is_identified:
                rom.igdb_id = 1
            else:
                rom.igdb_id = None
                rom.moby_id = None
                rom.ss_id = None
                rom.ra_id = None
                rom.launchbox_id = None

            if rom_in_list:
                roms_ids = [1]

        result = should_scan_rom(scan_type, N64, rom, roms_ids, ["igdb"])
        assert result is expected


class TestShouldReparseTags:
    """Which scans re-read filename tags onto a row that already exists."""

    @pytest.fixture
    def rom(self) -> Rom:
        rom: Rom = Mock(spec=Rom)
        rom.id = 1
        return rom

    def test_complete_rescan_reparses(self, rom: Rom):
        assert _should_reparse_tags(ScanType.COMPLETE, rom, []) is True

    @pytest.mark.parametrize(
        "scan_type",
        [
            ScanType.QUICK,
            ScanType.NEW_PLATFORMS,
            ScanType.UPDATE,
            ScanType.UNMATCHED,
        ],
    )
    def test_other_scans_leave_tags_alone(self, scan_type, rom: Rom):
        assert _should_reparse_tags(scan_type, rom, []) is False

    def test_hashes_rescan_leaves_tags_alone(self, rom: Rom):
        """A hashes rescan is scoped to file bytes, so it must not touch tags."""
        assert _should_reparse_tags(ScanType.HASHES, rom, []) is False

    def test_selected_roms_reparse_under_any_scan_type(self, rom: Rom):
        assert _should_reparse_tags(ScanType.QUICK, rom, [rom.id]) is True
        assert _should_reparse_tags(ScanType.HASHES, rom, [rom.id]) is True

    def test_unselected_rom_is_left_alone(self, rom: Rom):
        assert _should_reparse_tags(ScanType.QUICK, rom, [rom.id + 99]) is False


class TestShouldExtractTitleIds:
    """Which rescans pay for another native parse of a rom's binaries."""

    @staticmethod
    def _rom(platform_slug: str, title_id: str | None) -> Rom:
        # Built untyped and cast, since `platform_slug` is a read-only property.
        rom = Mock(spec=Rom)
        rom.title_id = title_id
        rom.platform_slug = platform_slug
        return cast(Rom, rom)

    def test_a_stored_id_is_not_re_read(self):
        rom = self._rom("psp", "ULUS-10041")

        assert _should_extract_title_ids(ScanType.UPDATE, rom) is False
        assert _should_extract_title_ids(ScanType.UNMATCHED, rom) is False

    def test_a_rom_without_an_id_is_read(self):
        assert (
            _should_extract_title_ids(ScanType.UPDATE, self._rom("psp", None)) is True
        )

    @pytest.mark.parametrize("scan_type", [ScanType.COMPLETE, ScanType.HASHES])
    def test_a_rescan_that_re_reads_the_bytes_re_reads_the_id(
        self, scan_type: ScanType
    ):
        """Replacing a file in place would otherwise leave the old id beside the
        hashes of the new bytes."""
        rom = self._rom("psp", "ULUS-10041")

        assert _should_extract_title_ids(scan_type, rom) is True

    @pytest.mark.parametrize("platform_slug", ["switch", "switch-2"])
    def test_switch_always_re_reads(self, platform_slug: str):
        """The same parse settles the per-file categories, which a rebuild would
        otherwise take from the folder names instead."""
        rom = self._rom(platform_slug, "0100ABCD12340000")

        assert _should_extract_title_ids(ScanType.UPDATE, rom) is True


class TestIdentifyRomTagReparse:
    """A complete rescan re-reads filename tags onto an existing entry.

    Tags are parsed once at insert and otherwise never revisited, so a change to
    `parse_tags` (a new normalization rule, say) would never reach rows scanned
    before it. A HASHES scan is used for the negative case so the flow returns
    right after the file-rebuild step.
    """

    @pytest.fixture
    def patched(self, mocker):
        mocker.patch.object(
            scan_module, "redis_client", Mock(get=Mock(return_value=None))
        )

        fs = fs_rom_handler
        mocker.patch.object(
            fs,
            "parse_tags",
            return_value=ParsedTags(
                version="1.1",
                revision="A",
                regions=["USA"],
                languages=["English"],
                other_tags=["Proto"],
            ),
        )
        mocker.patch.object(fs, "get_roms_fs_structure", return_value="test/roms")
        mocker.patch.object(fs, "get_file_name_with_no_tags", return_value="Game")
        mocker.patch.object(
            fs,
            "get_rom_files",
            AsyncMock(
                return_value=ParsedRomFiles(
                    rom_files=[],
                    crc_hash="crc",
                    md5_hash="md5",
                    sha1_hash="sha1",
                    ra_hash="",
                )
            ),
        )

        config = MagicMock()
        config.SKIP_HASH_CALCULATION = False
        mocker.patch.object(config_manager, "get_config", return_value=config)

        scan_rom = mocker.patch.object(
            scan_module,
            "scan_rom",
            AsyncMock(return_value=MagicMock(is_identified=False)),
        )

        # A COMPLETE scan runs past the point a HASHES scan returns at, into the
        # resource downloads and the closing emit, none of which is under test.
        mocker.patch.object(scan_module, "download_rom_resources", new=AsyncMock())
        mocker.patch.object(scan_handler_module, "SimpleRomSchema", MagicMock())

        db = mocker.patch.object(scan_module, "db_rom_handler")
        mocker.patch.object(reassociation_module, "db_rom_handler", db)
        db.add_rom.return_value = MagicMock(
            is_identified=False,
            id=1,
            url_cover="",
            url_manual="",
            url_screenshots=[],
        )
        db.sync_rom_files.return_value = SyncedRomFiles(
            files=[], orphaned_cover_paths=[]
        )
        return SimpleNamespace(db=db, scan_rom=scan_rom)

    def _existing_rom(self) -> Rom:
        """A row carrying the raw values an older parser would have written."""
        rom = Rom(
            platform_id=1,
            fs_name="Game (USA) (En) (Proto) (v1.1) (Rev A).zip",
            fs_path="test/roms",
            regions=["us"],
            languages=["en"],
            tags=["proto"],
            revision="",
            version="",
        )
        rom.id = 1
        return rom

    async def _run(self, rom: Rom, scan_type: ScanType, roms_ids: list[int]):
        fs_rom: FSRom = {
            "fs_name": "Game (USA) (En) (Proto) (v1.1) (Rev A).zip",
            "fs_path": "test/roms",
            "flat": True,
            "files": [],
            "crc_hash": "",
            "md5_hash": "",
            "sha1_hash": "",
            "ra_hash": "",
        }
        platform = Platform(name="Test", slug="test", fs_slug="test")
        platform.id = 1

        await _identify_rom(
            platform=platform,
            fs_rom=fs_rom,
            rom=rom,
            scan_type=scan_type,
            roms_ids=roms_ids,
            metadata_sources=[],
            launchbox_remote_enabled=False,
            audience=_audience(AsyncMock()),
            scan_stats=AsyncMock(),
            scanned_rom_ids=set(),
        )

    async def test_complete_rescan_rewrites_stale_tags(self, patched):
        rom = self._existing_rom()

        await self._run(rom, ScanType.COMPLETE, [])

        # scan_rom carries these columns forward from the rom it is handed, and
        # merging its result is what persists them.
        assert rom.regions == ["USA"]
        assert rom.languages == ["English"]
        assert rom.tags == ["Proto"]
        assert rom.revision == "A"
        assert rom.version == "1.1"

        # The mutated instance is the one carried onward, not a copy.
        assert patched.scan_rom.call_args.kwargs["rom"] is rom

    async def test_hashes_rescan_keeps_existing_tags(self, patched):
        rom = self._existing_rom()

        await self._run(rom, ScanType.HASHES, [])

        assert rom.regions == ["us"]
        assert rom.languages == ["en"]
        assert rom.tags == ["proto"]

    async def test_selected_rom_rewrites_tags(self, patched):
        rom = self._existing_rom()

        await self._run(rom, ScanType.HASHES, [rom.id])

        assert rom.regions == ["USA"]
        assert rom.languages == ["English"]


class TestScanAuthorization:
    """The `scan` and `scan:stop` socket handlers must require one of the scan scopes."""

    @pytest.fixture
    def emit(self, mocker):
        emit = AsyncMock()
        mocker.patch.object(socket_handler.socket_server, "emit", emit)
        return emit

    def _user(self, *scopes):
        user = MagicMock()
        user.oauth_scopes = list(scopes)
        return user

    async def test_reject_unauthenticated(self, mocker, emit):
        mocker.patch.object(
            scan_module, "get_authenticated_user", AsyncMock(return_value=None)
        )
        assert await authorize_scan("sid") is None
        emit.assert_awaited_once()

    async def test_reject_user_without_a_scan_scope(self, mocker, emit):
        mocker.patch.object(
            scan_module,
            "get_authenticated_user",
            AsyncMock(return_value=self._user(Scope.ROMS_WRITE, Scope.PLATFORMS_READ)),
        )
        assert await authorize_scan("sid") is None
        emit.assert_awaited_once()

    @pytest.mark.parametrize("scope", [Scope.TASKS_RUN, Scope.PLATFORMS_WRITE])
    async def test_allow_user_with_a_scan_scope(self, mocker, emit, scope):
        user = self._user(scope)
        mocker.patch.object(
            scan_module, "get_authenticated_user", AsyncMock(return_value=user)
        )
        assert await authorize_scan("sid") is user
        emit.assert_not_awaited()

    async def test_scan_handler_does_not_enqueue_when_unauthorized(self, mocker, emit):
        mocker.patch.object(
            scan_module, "get_authenticated_user", AsyncMock(return_value=None)
        )
        enqueue = mocker.patch.object(scan_queue, "enqueue")
        scan_platforms_mock = mocker.patch.object(
            scan_module, "scan_platforms", AsyncMock()
        )

        await scan_handler("sid", {"type": "complete"})

        enqueue.assert_not_called()
        scan_platforms_mock.assert_not_awaited()

    async def test_stop_scan_handler_does_not_cancel_when_unauthorized(
        self, mocker, emit
    ):
        mocker.patch.object(
            scan_module, "get_authenticated_user", AsyncMock(return_value=None)
        )
        queued_jobs = mocker.patch.object(scan_module, "get_queued_scan_jobs")

        await stop_scan_handler("sid")

        queued_jobs.assert_not_called()


def stub_new_rom_store(mocker, db: Mock, rom_id: int) -> None:
    """Make the mocked db handler store new ROMs, and see every scan result as a change."""

    def store(scanned: list[ScannedRom]) -> list[StoredRom]:
        return [StoredRom(MagicMock(id=rom_id), list(files)) for _, files in scanned]

    db.add_scanned_roms.side_effect = store
    mocker.patch.object(new_roms_module, "db_rom_handler", db)
    mocker.patch.object(scan_module, "rom_columns_differ", return_value=True)


def created_attrs(db: Mock) -> dict[str, Any]:
    """The columns the scan's only new ROM was stored with."""
    db.add_scanned_roms.assert_called_once()
    ((scanned,),) = db.add_scanned_roms.call_args.args
    return dict(scanned.attrs)


def patch_identify_rom(
    mocker,
    *,
    parsed: ParsedRomFiles,
    roms_fs_structure: str,
    name_with_no_tags: str,
    platform_slug: str,
    embed_switch_title_ids: bool = False,
    renamed_rom_fs_name: str | None = None,
) -> tuple[Mock, Platform]:
    """Stub out everything `_identify_rom` reaches so only the wiring under test
    is exercised, returning the patched db handler and the platform to scan."""
    mocker.patch.object(scan_module, "redis_client", Mock(get=Mock(return_value=None)))

    fs = fs_rom_handler
    mocker.patch.object(
        fs,
        "parse_tags",
        return_value=ParsedTags(
            version="", revision="", regions=[], languages=[], other_tags=[]
        ),
    )
    mocker.patch.object(fs, "get_roms_fs_structure", return_value=roms_fs_structure)
    mocker.patch.object(
        fs, "get_file_name_with_no_tags", return_value=name_with_no_tags
    )
    mocker.patch.object(fs, "get_rom_files", AsyncMock(return_value=parsed))
    mocker.patch.object(
        fs,
        "embed_switch_title_ids",
        AsyncMock(return_value=renamed_rom_fs_name),
    )

    config = MagicMock()
    config.SKIP_HASH_CALCULATION = False
    config.SKIP_TITLE_ID_EXTRACTION = False
    config.EMBED_SWITCH_TITLE_IDS = embed_switch_title_ids
    mocker.patch.object(config_manager, "get_config", return_value=config)

    mocker.patch.object(
        scan_module, "scan_rom", AsyncMock(return_value=MagicMock(is_identified=False))
    )

    db = mocker.patch.object(scan_module, "db_rom_handler")
    mocker.patch.object(reassociation_module, "db_rom_handler", db)
    db.add_rom.return_value = MagicMock(is_identified=False, id=99)
    stub_new_rom_store(mocker, db, rom_id=99)

    platform = Platform(name=platform_slug, slug=platform_slug, fs_slug=platform_slug)
    platform.id = 1
    return db, platform


async def run_identify_rom(
    platform: Platform,
    fs_rom: FSRom,
    shared_fs_names: frozenset[str] = frozenset(),
) -> None:
    await _identify_rom(
        platform=platform,
        fs_rom=fs_rom,
        rom=None,
        scan_type=ScanType.HASHES,
        roms_ids=[],
        metadata_sources=[],
        launchbox_remote_enabled=False,
        audience=_audience(AsyncMock()),
        scan_stats=AsyncMock(),
        scanned_rom_ids=set(),
        shared_fs_names=shared_fs_names,
    )


def make_fs_rom(fs_name: str, fs_path: str = "test/roms") -> FSRom:
    return {
        "fs_name": fs_name,
        "fs_path": fs_path,
        "flat": True,
        "files": [],
        "crc_hash": "",
        "md5_hash": "",
        "sha1_hash": "",
        "ra_hash": "",
    }


def patch_identify_platform(mocker, fs_roms: list[FSRom]) -> tuple[Mock, Mock]:
    """Stub what `_identify_platform` reaches for a `test` platform holding `fs_roms`.

    Returns:
        The patched ROM and firmware db handlers, for a test to adjust.
    """
    mocker.patch.object(scan_module, "redis_client", Mock(get=Mock(return_value=None)))
    platform = Platform(name="Test", slug="test", fs_slug="test")
    platform.id = 1
    platform.missing_from_fs = False
    db_platform = mocker.patch.object(scan_module, "db_platform_handler")
    db_platform.get_platform_by_fs_slug.return_value = platform
    db_platform.add_platform.return_value = platform
    mocker.patch.object(scan_module, "scan_platform", AsyncMock(return_value=platform))
    # The scanning_platform emit serializes the platform.
    mocker.patch.object(
        PlatformSchema,
        "model_validate",
        return_value=Mock(model_dump=Mock(return_value={"id": platform.id})),
    )
    mocker.patch.object(fs_firmware_handler, "get_firmware", AsyncMock(return_value=[]))
    mocker.patch.object(fs_rom_handler, "get_roms", AsyncMock(return_value=fs_roms))
    db_rom = mocker.patch.object(scan_module, "db_rom_handler")
    mocker.patch.object(unchanged_module, "db_rom_handler", db_rom)
    db_rom.get_roms_by_fs_name.return_value = {}
    db_rom.get_quick_scan_roms.return_value = []
    db_rom.mark_missing_roms.return_value = []
    db_firmware = mocker.patch.object(scan_module, "db_firmware_handler")
    db_firmware.mark_missing_firmware.return_value = []
    return db_rom, db_firmware


async def run_identify_platform(
    socket_manager: AsyncMock | None = None,
    scan_type: ScanType = ScanType.QUICK,
    scan_stats: AsyncMock | None = None,
) -> None:
    await scan_module._identify_platform(
        platform_slug="test",
        scan_type=scan_type,
        fs_platforms=["test"],
        roms_ids=[],
        metadata_sources=[],
        launchbox_remote_enabled=False,
        audience=_audience(socket_manager or AsyncMock()),
        scan_stats=scan_stats or AsyncMock(),
        scanned_rom_ids=set(),
    )


async def test_a_rescan_keeps_the_stored_placeholder_of_an_unchanged_file(mocker):
    """`keep_base_fields` reads the stored placeholder, so rebuilding the files
    must not re-derive it from a file name that has not changed."""
    patch_identify_rom(
        mocker,
        parsed=ParsedRomFiles(
            rom_files=[], crc_hash="", md5_hash="", sha1_hash="", ra_hash=""
        ),
        roms_fs_structure="pico/roms",
        name_with_no_tags="celeste",
        platform_slug="pico",
    )
    platform = Platform(name="pico", slug="pico", fs_slug="pico")
    platform.id = 1
    rom = Rom(fs_name="celeste.p8.png", fs_path="pico/roms", platform_id=1)
    rom.id = 7
    rom.fs_name_no_tags = "celeste.p8"
    scan_rom = mocker.patch.object(
        scan_module, "scan_rom", AsyncMock(return_value=MagicMock(is_identified=False))
    )

    await _identify_rom(
        platform=platform,
        fs_rom=make_fs_rom("celeste.p8.png", "pico/roms"),
        rom=rom,
        scan_type=ScanType.HASHES,
        roms_ids=[],
        metadata_sources=[],
        launchbox_remote_enabled=False,
        audience=_audience(AsyncMock()),
        scan_stats=AsyncMock(),
        scanned_rom_ids=set(),
    )

    scanned = scan_rom.call_args.kwargs["rom"]
    assert scanned.fs_name_no_tags == "celeste.p8"


class TestIdentifyRomReassociation:
    """`_identify_rom` reassociates a renamed/moved file with its missing entry.

    A HASHES scan is used so the flow returns right after the file-rebuild step,
    keeping the metadata/resource path out of scope for these wiring tests.
    """

    @pytest.fixture
    def patched(self, mocker):
        return patch_identify_rom(
            mocker,
            parsed=ParsedRomFiles(
                rom_files=[],
                crc_hash="crc",
                md5_hash="md5",
                sha1_hash="sha1",
                ra_hash="",
            ),
            roms_fs_structure="test/roms",
            name_with_no_tags="New Name",
            platform_slug="test",
        )

    async def _run(self, platform: Platform) -> None:
        await run_identify_rom(platform, make_fs_rom("New Name.zip"))

    async def test_reassociates_with_missing_entry(self, patched):
        db, platform = patched
        missing = MagicMock(id=42, name="Old Game", fs_name="old.zip")
        db.get_matching_missing_rom.return_value = missing
        db.update_rom.return_value = missing

        await self._run(platform)

        db.get_matching_missing_rom.assert_called_once_with(
            platform_id=1,
            crc_hash="crc",
            md5_hash="md5",
            sha1_hash="sha1",
            title_id=None,
            fs_name="New Name.zip",
            folder_files=[],
            flat_file=None,
        )
        db.update_rom.assert_called_once()
        rom_id, data = db.update_rom.call_args.args
        assert rom_id == 42
        db.claim_missing_rom.assert_called_once_with(42)
        assert data["fs_name"] == "New Name.zip"
        # No brand-new row is inserted; add_rom only persists the scan result.
        assert db.add_rom.call_count == 1

    async def test_creates_new_entry_when_another_file_claimed_the_match(self, patched):
        db, platform = patched
        db.get_matching_missing_rom.return_value = MagicMock(id=42)
        db.claim_missing_rom.return_value = False

        await self._run(platform)

        db.update_rom.assert_not_called()
        assert created_attrs(db)["fs_name"] == "New Name.zip"

    async def test_a_file_that_moved_folders_is_relocated_in_place(self, patched):
        """Enabling a custom structure (or dropping one) moves every rom. The
        entry follows its file, keeping the saves and collections attached to
        it, rather than being re-imported and orphaned as missing."""
        db, platform = patched
        moved = MagicMock(id=42, name="Mover", fs_name="Mover.zip")
        db.get_matching_missing_rom.return_value = moved
        db.update_rom.return_value = moved

        await run_identify_rom(platform, make_fs_rom("Mover.zip", "test/roms/Hacks"))

        rom_id, data = db.update_rom.call_args.args
        assert rom_id == 42
        assert data["fs_path"] == "test/roms/Hacks"
        assert db.add_rom.call_count == 1

    async def test_title_id_is_offered_when_the_platform_is_not_hashed(
        self, patched, mocker
    ):
        """Switch files carry no hashes, so the title id is the only identity.

        Without it a renamed Switch file lands as a duplicate and strands the
        original entry, along with its collections and notes, as missing.
        """
        db, platform = patched
        db.get_matching_missing_rom.return_value = None
        mocker.patch.object(
            fs_rom_handler,
            "get_rom_files",
            AsyncMock(
                return_value=ParsedRomFiles(
                    rom_files=[],
                    crc_hash="",
                    md5_hash="",
                    sha1_hash="",
                    ra_hash="",
                    identity=RomIdentity(title_id="0100ABCD12340000"),
                )
            ),
        )

        await self._run(platform)

        db.get_matching_missing_rom.assert_called_once_with(
            platform_id=1,
            crc_hash="",
            md5_hash="",
            sha1_hash="",
            title_id="0100ABCD12340000",
            fs_name="New Name.zip",
            folder_files=[],
            flat_file=None,
        )

    async def test_files_are_reconciled_in_place(self, patched):
        db, platform = patched
        db.update_rom.return_value = MagicMock(id=99)
        db.sync_rom_files.return_value = SyncedRomFiles(
            files=[], orphaned_cover_paths=[]
        )

        await self._run(platform)

        # Rows are reconciled against the scan, so file ids survive the rescan.
        db.sync_rom_files.assert_called_once_with(99, [])

    async def test_orphaned_soundtrack_covers_are_unlinked(self, patched, mocker):
        db, platform = patched
        db.update_rom.return_value = MagicMock(id=99)
        db.sync_rom_files.return_value = SyncedRomFiles(
            files=[], orphaned_cover_paths=["covers/track01.png"]
        )
        remove = mocker.patch.object(fs_resource_handler, "remove_soundtrack_cover")

        await self._run(platform)

        remove.assert_called_once_with("covers/track01.png")

    async def test_creates_new_entry_when_no_match(self, patched):
        db, platform = patched
        db.get_matching_missing_rom.return_value = None

        await self._run(platform)

        db.get_matching_missing_rom.assert_called_once()
        # No reassociation update happens on the create path.
        db.update_rom.assert_not_called()
        created = created_attrs(db)
        assert created["fs_name"] == "New Name.zip"
        # Hashes without listed files are not inserted.
        assert not {"crc_hash", "fs_size_bytes", "title_id"} & created.keys()
        assert db.add_rom.call_count == 1
        db.sync_rom_files.assert_not_called()

    async def test_shared_filename_is_not_offered_as_identity(self, patched):
        db, platform = patched
        missing = MagicMock(id=42, name="Old Game", fs_name="New Name.zip")
        db.get_matching_missing_rom.side_effect = lambda **kwargs: (
            missing if kwargs["fs_name"] else None
        )

        await run_identify_rom(
            platform,
            make_fs_rom("New Name.zip"),
            shared_fs_names=frozenset({"New Name.zip"}),
        )

        assert db.get_matching_missing_rom.call_args.kwargs["fs_name"] is None
        db.update_rom.assert_not_called()

    async def test_new_entry_is_inserted_with_hashes(self, patched, mocker):
        db, platform = patched
        db.get_matching_missing_rom.return_value = None
        mocker.patch.object(
            fs_rom_handler,
            "get_rom_files",
            AsyncMock(
                return_value=ParsedRomFiles(
                    rom_files=[
                        RomFile(
                            file_name="New Name.zip",
                            file_path="test/roms",
                            file_size_bytes=1024,
                        ),
                        RomFile(
                            file_name="New Name [DLC].zip",
                            file_path="test/roms",
                            file_size_bytes=512,
                        ),
                    ],
                    crc_hash="crc",
                    md5_hash="md5",
                    sha1_hash="sha1",
                    ra_hash="ra",
                    identity=RomIdentity(title_id="0100ABCD12340000"),
                )
            ),
        )

        await self._run(platform)

        created = created_attrs(db)
        expected = {
            "crc_hash": "crc",
            "md5_hash": "md5",
            "sha1_hash": "sha1",
            "ra_hash": "ra",
            "fs_size_bytes": 1536,
            "title_id": "0100ABCD12340000",
        }
        assert {key: created[key] for key in expected} == expected


class TestIdentifyRomTitleIdEmbedRename:
    """`_identify_rom` reconciles Rom.fs_name when a single-file Switch rom is
    renamed on disk to embed its title id."""

    NEW_NAME = "Game [0100ABCD12340000][v0].nsp"

    @pytest.fixture
    def patched(self, mocker):
        db, platform = patch_identify_rom(
            mocker,
            parsed=ParsedRomFiles(
                rom_files=[],
                crc_hash="crc",
                md5_hash="md5",
                sha1_hash="sha1",
                ra_hash="",
                identity=RomIdentity(title_id="0100ABCD12340000"),
            ),
            roms_fs_structure="switch/roms",
            name_with_no_tags="Game",
            platform_slug="switch",
            embed_switch_title_ids=True,
            renamed_rom_fs_name=self.NEW_NAME,
        )
        db.get_matching_missing_rom.return_value = None
        return db, platform

    async def test_new_entry_carries_embedded_name(self, patched):
        db, platform = patched
        fs_rom = make_fs_rom("Game.nsp")

        await run_identify_rom(platform, fs_rom)

        # The initial insert carries the renamed on-disk name, and the shared
        # fs_rom dict is updated so scan_rom persists the same name.
        assert created_attrs(db)["fs_name"] == self.NEW_NAME
        assert fs_rom["fs_name"] == self.NEW_NAME

    async def test_missing_entry_is_looked_up_by_the_discovered_name(self, patched):
        db, platform = patched

        await run_identify_rom(platform, make_fs_rom("Game.nsp"))

        assert db.get_matching_missing_rom.call_args.kwargs["fs_name"] == "Game.nsp"

    async def test_shared_check_reads_the_discovered_name(self, patched):
        db, platform = patched

        await run_identify_rom(
            platform,
            make_fs_rom("Game.nsp"),
            shared_fs_names=frozenset({"Game.nsp"}),
        )

        assert db.get_matching_missing_rom.call_args.kwargs["fs_name"] is None


class TestIdentifyRomPersistsFileCategory:
    """A file losing its category before the scan persists an update as
    a plain game."""

    UPDATE_TITLE_ID = "0100F4700B2E0800"

    @pytest.fixture
    def patched(self, mocker):
        update_file = RomFile(
            file_name="Game [UPD][v655360].nsp",
            file_path="switch/roms",
            file_size_bytes=1024,
            category=RomFileCategory.UPDATE,
        )
        db, platform = patch_identify_rom(
            mocker,
            parsed=ParsedRomFiles(
                rom_files=[update_file],
                crc_hash="crc",
                md5_hash="md5",
                sha1_hash="sha1",
                ra_hash="",
                identity=RomIdentity(title_id=self.UPDATE_TITLE_ID),
            ),
            roms_fs_structure="switch/roms",
            name_with_no_tags="Game",
            platform_slug="switch",
        )
        # The persist loop calls this per saved file; keep it inert.
        mocker.patch.object(scan_module, "persist_soundtrack_cover")
        db.get_matching_missing_rom.return_value = None
        return db, platform

    async def test_rebuilt_file_keeps_category(self, patched):
        db, platform = patched

        await run_identify_rom(platform, make_fs_rom("Game.nsp"))

        ((scanned,),) = db.add_scanned_roms.call_args.args
        (persisted,) = scanned.files
        assert isinstance(persisted, RomFile)
        assert persisted.category == RomFileCategory.UPDATE


class TestIdentifyPlatformMarksMissingBeforeScan:
    """`_identify_platform` must flag missing entries before identifying files.

    Reassociation matches a renamed/moved file against entries already flagged
    `missing_from_fs`. That flag is only accurate if it is synced before the
    identify loop runs, so a single rename+scan can reassociate instead of
    creating a duplicate.
    """

    async def test_mark_missing_runs_before_identify(self, mocker):
        calls: list[str] = []
        db_rom, _ = patch_identify_platform(mocker, [make_fs_rom("New Name.zip")])

        def record_mark_missing(*args, **kwargs):
            calls.append("mark_missing")
            return []

        db_rom.mark_missing_roms.side_effect = record_mark_missing

        async def fake_identify(**kwargs):
            calls.append("identify")

        mocker.patch.object(scan_module, "_identify_rom", side_effect=fake_identify)

        await run_identify_platform()

        assert "mark_missing" in calls and "identify" in calls
        assert calls.index("mark_missing") < calls.index("identify")

    async def test_names_shared_by_discovered_files_are_passed_on(self, mocker):
        patch_identify_platform(
            mocker,
            [
                make_fs_rom("Game.zip", "test/roms/a"),
                make_fs_rom("Game.zip", "test/roms/b"),
                make_fs_rom("Other.zip", "test/roms"),
            ],
        )
        identify = mocker.patch.object(scan_module, "_identify_rom", AsyncMock())

        await run_identify_platform()

        assert identify.await_count == 3
        for call in identify.await_args_list:
            assert call.kwargs["shared_fs_names"] == frozenset({"Game.zip"})


class TestIdentifyPlatformSupersededFolders:
    """A missing entry whose path is an ancestor of a discovered ROM is flagged as superseded."""

    async def test_flags_only_entries_holding_discovered_roms(self, mocker):
        db_rom, _ = patch_identify_platform(
            mocker,
            [
                make_fs_rom("Game.zip", "test/roms/Collection"),
                make_fs_rom("Game.zip", "test/roms/Bundle/"),
                make_fs_rom("Game.zip", "test/roms/Saga Deluxe"),
            ],
        )
        db_rom.mark_missing_roms.return_value = [
            Rom(fs_path="test/roms", fs_name="Collection"),
            Rom(fs_path="test", fs_name="roms"),
            Rom(fs_path="test/roms", fs_name="Bundle"),
            Rom(fs_path="test/roms", fs_name="Saga"),
            Rom(fs_path="test/roms", fs_name="Other"),
        ]
        mocker.patch.object(scan_module, "_identify_rom", AsyncMock())
        mock_log = mocker.patch.object(scan_module, "log")

        await run_identify_platform()

        stale = (
            " (now scanned as a folder of roms, delete this stale entry to clean up)"
        )
        warnings = {str(call.args[0]) for call in mock_log.warning.call_args_list}
        assert {
            *(f" - {name}{stale}" for name in ("Collection", "roms", "Bundle")),
            " - Saga",
            " - Other",
        } <= warnings, warnings


class TestAncestorPaths:
    def test_includes_each_path_and_its_parents(self):
        fs_roms = [
            make_fs_rom("a.zip", "test/roms/Saga Deluxe/Disc 1"),
            make_fs_rom("b.zip", "test/roms/Bundle/"),
        ]

        assert _ancestor_paths(fs_roms) == {
            "test",
            "test/roms",
            "test/roms/Saga Deluxe",
            "test/roms/Saga Deluxe/Disc 1",
            "test/roms/Bundle",
            "test/roms/Bundle/",
        }

    def test_empty_input(self):
        assert _ancestor_paths([]) == set()


class TestIdentifyPlatformEmitsRestoredRoms:
    """A platform scan tells the client about ROMs that came back.

    An update scan skips the entries it does not match, so nothing else in the
    loop emits for them and an open gallery would keep showing a stale
    "missing" badge until a refetch.
    """

    @pytest.fixture
    def patched(self, mocker):
        db_rom, _ = patch_identify_platform(mocker, [make_fs_rom("Game.zip")])
        rom = Rom(fs_name="Game.zip", platform_id=1)
        rom.id = 42
        db_rom.get_roms_by_fs_name.return_value = {"test/roms/Game.zip": rom}
        db_rom.get_roms_simple_by_ids.return_value = [rom]
        mocker.patch.object(
            SimpleRomSchema,
            "from_orm_with_factory",
            side_effect=lambda r, *a, **k: Mock(
                model_dump=Mock(return_value={"id": r.id})
            ),
        )
        mocker.patch.object(scan_module, "_identify_rom", AsyncMock())
        return db_rom

    async def _run(self, socket_manager, scan_type=ScanType.UPDATE):
        await run_identify_platform(socket_manager, scan_type)

    async def test_emits_for_rom_that_is_no_longer_missing(self, patched):
        patched.get_missing_rom_ids.return_value = {42}
        socket_manager = AsyncMock()

        await self._run(socket_manager)

        patched.bulk_mark_present.assert_called_once_with(1, [42])
        patched.get_roms_simple_by_ids.assert_called_once_with([42])
        assert any(
            call.args[0] == "scan:scanning_rom"
            for call in socket_manager.emit.call_args_list
        )

    async def test_emits_for_a_restored_rom_the_scan_visits(self, patched):
        patched.get_missing_rom_ids.return_value = {42}
        socket_manager = AsyncMock()

        await self._run(socket_manager, scan_type=ScanType.QUICK)

        patched.bulk_mark_present.assert_not_called()
        assert any(
            call.args[0] == "scan:scanning_rom"
            for call in socket_manager.emit.call_args_list
        )

    async def test_no_emit_for_rom_that_was_already_present(self, patched):
        patched.get_missing_rom_ids.return_value = set()
        socket_manager = AsyncMock()

        await self._run(socket_manager)

        patched.get_roms_simple_by_ids.assert_not_called()
        assert not any(
            call.args[0] == "scan:scanning_rom"
            for call in socket_manager.emit.call_args_list
        )

    async def test_restored_roms_hydrated_with_single_batched_call(
        self, patched, mocker
    ):
        """Three restored ROMs issue one batched hydration read, in visit order."""
        fs_roms = [make_fs_rom(f"Game{i}.zip") for i in range(3)]
        mocker.patch.object(fs_rom_handler, "get_roms", AsyncMock(return_value=fs_roms))
        roms = [
            Rom(id=11 + i, fs_name=fs_rom["fs_name"], platform_id=1)
            for i, fs_rom in enumerate(fs_roms)
        ]
        patched.get_roms_by_fs_name.return_value = {
            f"test/roms/{rom.fs_name}": rom for rom in roms
        }
        patched.get_missing_rom_ids.return_value = {rom.id for rom in roms}
        # Rows come back out of visit order, and the middle ROM drops out.
        patched.get_roms_simple_by_ids.return_value = [roms[2], roms[0]]
        socket_manager = AsyncMock()

        await self._run(socket_manager)

        patched.get_roms_simple_by_ids.assert_called_once_with([11, 12, 13])
        emits = [
            call
            for call in socket_manager.emit.call_args_list
            if call.args[0] == "scan:scanning_rom"
        ]
        assert [call.args[1]["id"] for call in emits] == [11, 13]


class TestIdentifyPlatformSkipsUnchangedRoms:
    """A quick scan counts a ROM whose files are unchanged without visiting it."""

    @pytest.fixture
    def patched(self, mocker):
        names = ["Changed.zip", "New.zip", "Same.zip"]
        db_rom, _ = patch_identify_platform(mocker, [make_fs_rom(n) for n in names])
        known = [
            QuickScanRom(i, "test/roms", name, 1, None, None)
            for i, name in [(1, "Changed.zip"), (3, "Same.zip")]
        ]
        db_rom.get_quick_scan_roms.return_value = known
        db_rom.get_quick_scan_files.side_effect = lambda rom_ids, max_files: (
            {rom_id: [] for rom_id in rom_ids},
            [],
        )
        db_rom.get_roms_by_fs_name.return_value = {
            rom.full_path: Rom(id=rom.id, fs_name=rom.fs_name, platform_id=1)
            for rom in known
        }
        db_rom.get_missing_rom_ids.return_value = set()
        db_rom.get_roms_simple_by_ids.return_value = []
        mocker.patch.object(
            fs_rom_handler,
            "is_unchanged",
            side_effect=lambda rom, *_: rom.fs_name == "Same.zip",
        )
        identify = mocker.patch.object(scan_module, "_identify_rom", AsyncMock())

        async def visited(scan_type=ScanType.QUICK) -> tuple[list[str], list[int]]:
            """The names the scan visited, and the counts it reported without a visit."""
            scan_stats = AsyncMock()
            await run_identify_platform(scan_type=scan_type, scan_stats=scan_stats)
            return [c.kwargs["fs_rom"]["fs_name"] for c in identify.call_args_list], [
                c.kwargs["scanned_roms"]
                for c in scan_stats.increment.call_args_list
                if "scanned_roms" in c.kwargs
            ]

        return SimpleNamespace(db_rom=db_rom, visited=visited)

    async def test_visits_only_new_and_changed_roms(self, patched):
        assert await patched.visited() == (["Changed.zip", "New.zip"], [1])
        assert patched.db_rom.get_roms_by_fs_name.call_args.kwargs["fs_names"] == {
            "Changed.zip",
            "New.zip",
        }

    async def test_visits_a_rom_whose_file_came_back(self, patched):
        patched.db_rom.get_missing_rom_ids.return_value = {3}

        assert await patched.visited() == (["Changed.zip", "New.zip", "Same.zip"], [])

    async def test_counts_nothing_once_the_scan_is_stopped(self, patched, mocker):
        # The first read of the flag, before the platform, finds it unset.
        flag = Mock(side_effect=itertools.chain([None], itertools.repeat(b"1")))
        mocker.patch.object(scan_module, "redis_client", Mock(get=flag))

        _, counted = await patched.visited()

        assert counted == []

    async def test_a_complete_scan_visits_every_rom(self, patched):
        assert await patched.visited(ScanType.COMPLETE) == (
            ["Changed.zip", "New.zip", "Same.zip"],
            [],
        )


class TestIdentifyPlatformFirmwareReporting:
    """The platform emit reports firmware discovered by this scan only.

    Reporting the platform's total firmware count made every re-scan look like
    it had found new firmware.
    """

    @pytest.fixture
    def patched(self, mocker):
        db_rom, db_firmware = patch_identify_platform(mocker, [])
        db_rom.get_missing_rom_ids.return_value = set()
        mocker.patch.object(
            fs_firmware_handler,
            "get_firmware",
            AsyncMock(return_value=["known.bin", "brand-new.bin"]),
        )
        mocker.patch.object(
            scan_module,
            "scan_firmware",
            AsyncMock(return_value=Firmware(file_name="known.bin", platform_id=1)),
        )
        mocker.patch.object(Firmware, "verify_file_hashes", return_value=True)
        # Only "brand-new.bin" is missing from the database.
        db_firmware.get_firmware_by_filename.side_effect = (
            lambda platform_id, file_name: (
                Firmware(file_name=file_name, platform_id=platform_id)
                if file_name == "known.bin"
                else None
            )
        )
        return db_firmware

    async def _emitted_platform_payload(self, socket_manager):
        await run_identify_platform(socket_manager)
        return next(
            call.args[1]
            for call in socket_manager.emit.call_args_list
            if call.args[0] == "scan:scanning_platform"
        )

    async def test_counts_only_firmware_missing_from_the_database(self, patched):
        payload = await self._emitted_platform_payload(AsyncMock())

        assert payload["new_firmware_count"] == 1
        assert "firmware_count" not in payload

    async def test_reports_zero_when_all_firmware_is_already_known(self, patched):
        patched.get_firmware_by_filename.side_effect = (
            lambda platform_id, file_name: Firmware(
                file_name=file_name, platform_id=platform_id
            )
        )

        payload = await self._emitted_platform_payload(AsyncMock())

        assert payload["new_firmware_count"] == 0


class TestShouldHashFirmware:
    """The firmware counterpart of `_should_get_rom_files`."""

    def _stored(self, md5: str = "d41d8cd9") -> Firmware:
        firmware = Firmware(file_name="bios.bin", platform_id=1)
        firmware.md5_hash = md5
        return firmware

    @pytest.mark.parametrize("scan_type", [ScanType.COMPLETE, ScanType.HASHES])
    def test_hashes_when_the_scan_asked_for_hashes(self, scan_type):
        assert scan_module._should_hash_firmware(scan_type, self._stored()) is True

    @pytest.mark.parametrize(
        "scan_type",
        [
            ScanType.QUICK,
            ScanType.NEW_PLATFORMS,
            ScanType.UPDATE,
            ScanType.UNMATCHED,
        ],
    )
    def test_skips_a_known_entry_on_every_other_scan(self, scan_type):
        assert scan_module._should_hash_firmware(scan_type, self._stored()) is False

    def test_hashes_an_entry_missing_from_the_database(self):
        assert scan_module._should_hash_firmware(ScanType.QUICK, None) is True

    def test_hashes_an_entry_with_no_stored_hash(self):
        assert (
            scan_module._should_hash_firmware(ScanType.QUICK, self._stored(md5=""))
            is True
        )


class TestIdentifyFirmwareRehashing:
    """Firmware follows the same re-read rule as ROM files.

    `_should_get_rom_files` only re-reads a file's bytes for a new entry or a
    COMPLETE/HASHES scan. Firmware had no such gate, so a scan of any type
    re-hashed every BIOS file on the platform.
    """

    @pytest.fixture
    def patched(self, mocker):
        mocker.patch.object(
            scan_module, "redis_client", Mock(get=Mock(return_value=None))
        )
        mocker.patch.object(Firmware, "verify_file_hashes", return_value=True)

        patches = SimpleNamespace(
            scan_firmware=mocker.patch.object(
                scan_module,
                "scan_firmware",
                AsyncMock(return_value=Firmware(file_name="bios.bin", platform_id=1)),
            ),
            get_file_size=mocker.patch.object(
                fs_firmware_handler,
                "get_file_size",
                AsyncMock(return_value=1024),
            ),
            get_fs_structure=mocker.patch.object(
                fs_firmware_handler,
                "get_firmware_fs_structure",
                return_value="bios/test",
            ),
            db_firmware=mocker.patch.object(scan_module, "db_firmware_handler"),
        )
        patches.db_firmware.get_firmware_by_filename.return_value = self._stored()
        return patches

    def _stored(
        self,
        *,
        size: int = 1024,
        md5: str = "d41d8cd9",
        missing=False,
        file_path: str = "bios/test",
    ):
        firmware = Firmware(file_name="bios.bin", file_path=file_path, platform_id=1)
        firmware.id = 7
        firmware.md5_hash = md5
        firmware.file_size_bytes = size
        firmware.missing_from_fs = missing
        return firmware

    async def _run(self, scan_type: ScanType = ScanType.QUICK) -> int:
        platform = Platform(name="Test", slug="test", fs_slug="test")
        platform.id = 1
        return await scan_module._identify_firmware(
            platform=platform, fs_fw="bios.bin", scan_type=scan_type
        )

    @pytest.mark.parametrize(
        "scan_type",
        [
            ScanType.QUICK,
            ScanType.NEW_PLATFORMS,
            ScanType.UPDATE,
            ScanType.UNMATCHED,
        ],
    )
    async def test_skips_rehashing_an_unchanged_file(self, patched, scan_type):
        assert await self._run(scan_type) == 0

        patched.scan_firmware.assert_not_called()
        patched.db_firmware.add_firmware.assert_not_called()

    @pytest.mark.parametrize("scan_type", [ScanType.COMPLETE, ScanType.HASHES])
    async def test_rehashes_when_the_scan_asked_for_hashes(self, patched, scan_type):
        await self._run(scan_type)

        patched.scan_firmware.assert_called_once()

    async def test_rehashes_when_the_file_size_changed(self, patched):
        patched.get_file_size.return_value = 2048

        await self._run()

        patched.scan_firmware.assert_called_once()

    async def test_rehashes_an_entry_with_no_stored_hash(self, patched):
        patched.db_firmware.get_firmware_by_filename.return_value = self._stored(md5="")

        await self._run()

        patched.scan_firmware.assert_called_once()
        # The database row already rules out a skip, so the file is never stat'd.
        patched.get_file_size.assert_not_called()

    async def test_hashes_firmware_missing_from_the_database(self, patched):
        patched.db_firmware.get_firmware_by_filename.return_value = None

        assert await self._run() == 1

        patched.scan_firmware.assert_called_once()

    async def test_clears_the_missing_flag_without_rehashing(self, patched):
        patched.db_firmware.get_firmware_by_filename.return_value = self._stored(
            missing=True
        )

        await self._run()

        patched.scan_firmware.assert_not_called()
        patched.db_firmware.update_firmware.assert_called_once_with(
            7, {"missing_from_fs": False}
        )

    async def test_leaves_an_unchanged_row_untouched(self, patched):
        await self._run()

        patched.db_firmware.update_firmware.assert_not_called()

    async def test_stats_the_file_where_it_was_enumerated(self, patched):
        await self._run()

        patched.get_file_size.assert_awaited_once_with("bios/test/bios.bin")

    async def test_rebuilds_a_row_recorded_at_a_stale_path(self, patched):
        """A library layout change leaves the recorded path pointing nowhere.

        Statting it would raise FileNotFoundError out of the whole scan, so a
        row whose path no longer matches is rehashed, which refreshes it.
        """
        patched.db_firmware.get_firmware_by_filename.return_value = self._stored(
            file_path="test/bios"
        )

        await self._run()

        patched.scan_firmware.assert_called_once()
        patched.get_file_size.assert_not_called()


class TestScanSelectedRoms:
    """A ROM-id-scoped scan works off the database, not the platform folder."""

    @pytest.fixture
    def platform(self):
        platform = Platform(name="Test", slug="test", fs_slug="test")
        platform.id = 1
        return platform

    @pytest.fixture
    def rom(self, platform):
        rom = Rom(fs_name="Game.zip", fs_path="roms/test", platform_id=platform.id)
        rom.id = 7
        return rom

    async def test_scans_the_selected_rom_without_listing_the_platform(
        self, mocker, platform, rom
    ):
        mocker.patch.object(
            scan_module, "redis_client", Mock(get=Mock(return_value=None))
        )
        mocker.patch.object(fs_rom_handler, "file_exists", AsyncMock(return_value=True))
        get_roms = mocker.patch.object(
            fs_rom_handler, "get_roms", AsyncMock(return_value=[])
        )
        get_firmware = mocker.patch.object(
            fs_firmware_handler, "get_firmware", AsyncMock(return_value=[])
        )
        db_rom = mocker.patch.object(scan_module, "db_rom_handler")
        identify = mocker.patch.object(
            scan_module, "_identify_rom", side_effect=AsyncMock()
        )

        await _scan_selected_roms(
            platform=platform,
            roms=[rom],
            scan_type=ScanType.COMPLETE,
            roms_ids=[rom.id],
            metadata_sources=[],
            launchbox_remote_enabled=False,
            audience=_audience(AsyncMock()),
            scan_stats=AsyncMock(),
            scanned_rom_ids=set(),
        )

        identify.assert_called_once()
        assert identify.call_args.kwargs["rom"] is rom
        assert identify.call_args.kwargs["fs_rom"]["fs_name"] == "Game.zip"

        # None of the platform-wide reconciliation a library scan does applies.
        get_roms.assert_not_called()
        get_firmware.assert_not_called()
        db_rom.mark_missing_roms.assert_not_called()
        db_rom.get_missing_rom_ids.assert_not_called()
        db_rom.bulk_mark_present.assert_not_called()

    async def test_reads_only_the_selected_roms_gamelist_entries(
        self, mocker, platform, rom
    ):
        mocker.patch.object(
            scan_module, "redis_client", Mock(get=Mock(return_value=None))
        )
        mocker.patch.object(fs_rom_handler, "file_exists", AsyncMock(return_value=True))
        mocker.patch.object(scan_module, "db_rom_handler")
        mocker.patch.object(scan_module, "_identify_rom", side_effect=AsyncMock())
        populate_cache = mocker.patch.object(
            meta_gamelist_handler, "populate_cache", AsyncMock()
        )

        await _scan_selected_roms(
            platform=platform,
            roms=[rom],
            scan_type=ScanType.COMPLETE,
            roms_ids=[rom.id],
            metadata_sources=[MetadataSource.GAMELIST],
            launchbox_remote_enabled=False,
            audience=_audience(AsyncMock()),
            scan_stats=AsyncMock(),
            scanned_rom_ids=set(),
        )

        populate_cache.assert_awaited_once_with(platform, fs_names=["Game.zip"])

    async def test_a_rom_whose_file_is_gone_is_marked_missing_not_scanned(
        self, mocker, platform, rom
    ):
        """A library scan never reaches a missing entry, since it walks the
        filesystem. Scanning one here would clear its missing flag."""
        mocker.patch.object(
            scan_module, "redis_client", Mock(get=Mock(return_value=None))
        )
        mocker.patch.object(
            fs_rom_handler, "file_exists", AsyncMock(return_value=False)
        )
        mocker.patch.object(
            fs_rom_handler,
            "directory_exists",
            AsyncMock(return_value=False),
        )
        db_rom = mocker.patch.object(scan_module, "db_rom_handler")
        identify = mocker.patch.object(
            scan_module, "_identify_rom", side_effect=AsyncMock()
        )

        await _scan_selected_roms(
            platform=platform,
            roms=[rom],
            scan_type=ScanType.COMPLETE,
            roms_ids=[rom.id],
            metadata_sources=[],
            launchbox_remote_enabled=False,
            audience=_audience(AsyncMock()),
            scan_stats=AsyncMock(),
            scanned_rom_ids=set(),
        )

        identify.assert_not_called()
        db_rom.update_rom.assert_called_once_with(rom.id, {"missing_from_fs": True})

    @pytest.mark.parametrize(
        "fileless", [{"is_physical": True}, {"is_metadata_only": True}]
    )
    async def test_a_rom_without_a_file_by_design_is_scanned(
        self, mocker, platform, rom, fileless
    ):
        for key, value in fileless.items():
            setattr(rom, key, value)
        mocker.patch.object(
            scan_module, "redis_client", Mock(get=Mock(return_value=None))
        )
        file_exists = mocker.patch.object(fs_rom_handler, "file_exists", AsyncMock())
        db_rom = mocker.patch.object(scan_module, "db_rom_handler")
        identify = mocker.patch.object(
            scan_module, "_identify_rom", side_effect=AsyncMock()
        )

        await _scan_selected_roms(
            platform=platform,
            roms=[rom],
            scan_type=ScanType.COMPLETE,
            roms_ids=[rom.id],
            metadata_sources=[],
            launchbox_remote_enabled=False,
            audience=_audience(AsyncMock()),
            scan_stats=AsyncMock(),
            scanned_rom_ids=set(),
        )

        file_exists.assert_not_called()
        db_rom.update_rom.assert_not_called()
        identify.assert_called_once()

    async def test_a_multi_file_rom_is_reported_as_not_flat(
        self, mocker, platform, rom
    ):
        mocker.patch.object(
            scan_module, "redis_client", Mock(get=Mock(return_value=None))
        )
        mocker.patch.object(
            fs_rom_handler, "file_exists", AsyncMock(return_value=False)
        )
        mocker.patch.object(
            fs_rom_handler,
            "directory_exists",
            AsyncMock(return_value=True),
        )
        mocker.patch.object(scan_module, "db_rom_handler")
        identify = mocker.patch.object(
            scan_module, "_identify_rom", side_effect=AsyncMock()
        )

        await _scan_selected_roms(
            platform=platform,
            roms=[rom],
            scan_type=ScanType.COMPLETE,
            roms_ids=[rom.id],
            metadata_sources=[],
            launchbox_remote_enabled=False,
            audience=_audience(AsyncMock()),
            scan_stats=AsyncMock(),
            scanned_rom_ids=set(),
        )

        fs_rom = identify.call_args.kwargs["fs_rom"]
        assert fs_rom["flat"] is False
        assert fs_rom["flat"] is False

    async def test_a_scan_stopped_mid_flight_raises(self, mocker, platform, rom):
        """`_identify_rom` returns rather than raises on the stop flag, so a stop
        that lands after the run started has to be re-checked here or the scan
        falls through to its post-scan work and reports itself done."""
        # Unset when _scan_selected_roms starts, set by the time it finishes.
        mocker.patch.object(
            scan_module, "redis_client", Mock(get=Mock(side_effect=[None, "1"]))
        )
        mocker.patch.object(fs_rom_handler, "file_exists", AsyncMock(return_value=True))
        mocker.patch.object(scan_module, "db_rom_handler")
        mocker.patch.object(scan_module, "_identify_rom", side_effect=AsyncMock())

        with pytest.raises(ScanStoppedException):
            await _scan_selected_roms(
                platform=platform,
                roms=[rom],
                scan_type=ScanType.COMPLETE,
                roms_ids=[rom.id],
                metadata_sources=[],
                launchbox_remote_enabled=False,
                audience=_audience(AsyncMock()),
                scan_stats=AsyncMock(),
                scanned_rom_ids=set(),
            )


class TestScopedScanSkipsLibraryWork:
    """`scan_platforms` with `roms_ids` must not fall into the library pipeline."""

    @pytest.fixture
    def patched(self, mocker):
        mocker.patch.object(
            scan_module, "_get_socket_manager", return_value=AsyncMock()
        )
        mocker.patch.object(meta_gamelist_handler, "clear_cache")
        mocker.patch.object(db_rom_handler, "invalidate_filter_values_cache")
        config = MagicMock()
        config.GAMELIST_AUTO_EXPORT_ON_SCAN = False
        config.PEGASUS_AUTO_EXPORT_ON_SCAN = False
        mocker.patch.object(config_manager, "get_config", return_value=config)

        platform = MagicMock(id=1, fs_slug="test")
        mocker.patch.object(
            db_platform_handler, "get_platforms", return_value=[platform]
        )

        rom = MagicMock(id=7, platform_id=1)
        mocker.patch.object(db_rom_handler, "get_roms_by_ids", return_value=[rom])

        async def fake_scoped(**kwargs):
            return kwargs["scan_stats"]

        # Returning a real ScanStats: a bare AsyncMock's return value is another
        # AsyncMock, whose to_dict() would leak a coroutine out of finish().
        async def fake_identify(*, scan_stats: ScanStats, **_: object) -> ScanStats:
            return scan_stats

        return {
            "scoped": mocker.patch.object(
                scan_module, "_scan_selected_roms", side_effect=fake_scoped
            ),
            "identify_platform": mocker.patch.object(
                scan_module, "_identify_platform", side_effect=fake_identify
            ),
            "get_platforms": mocker.patch.object(
                fs_platform_handler, "get_platforms", AsyncMock()
            ),
            "count_roms": mocker.patch.object(
                fs_rom_handler, "count_roms", AsyncMock(return_value=100)
            ),
            "mark_missing_platforms": mocker.patch.object(
                db_platform_handler,
                "mark_missing_platforms",
                return_value=[],
            ),
            "refresh_all": mocker.patch.object(
                db_collection_handler, "refresh_smart_collections"
            ),
            "refresh_scoped": mocker.patch.object(
                db_collection_handler, "refresh_smart_collections_for_roms"
            ),
        }

    async def test_no_notification_for_a_finished_rescan(self, patched, mocker):
        notify_scan_end = mocker.patch.object(
            scan_module, "notify_scan_end", AsyncMock()
        )

        await scan_platforms(
            platform_ids=[1],
            metadata_sources=[],
            roms_ids=[7],
            started_by_user_id=3,
        )

        notify_scan_end.assert_not_awaited()

    async def test_platform_pipeline_is_skipped(self, patched):
        result = await scan_platforms(
            platform_ids=[1],
            metadata_sources=[],
            scan_type=ScanType.COMPLETE,
            roms_ids=[7],
        )

        patched["scoped"].assert_called_once()
        patched["identify_platform"].assert_not_called()
        patched["get_platforms"].assert_not_called()
        patched["count_roms"].assert_not_called()
        patched["mark_missing_platforms"].assert_not_called()

        # Totals come from the selection, not from counting the platform folder.
        assert result.total_platforms == 1
        assert result.total_roms == 1

    async def test_totals_exclude_roms_whose_platform_is_gone(self, patched, mocker):
        """A rom whose platform row vanished can't be scanned, so counting it
        would leave the tracker short of its own total forever."""
        mocker.patch.object(
            db_rom_handler,
            "get_roms_by_ids",
            return_value=[
                MagicMock(id=7, platform_id=1),
                MagicMock(id=8, platform_id=99),
            ],
        )

        result = await scan_platforms(
            platform_ids=[1],
            metadata_sources=[],
            scan_type=ScanType.COMPLETE,
            roms_ids=[7, 8],
        )

        # Only platform 1 exists, so only its rom is counted and scanned.
        assert result.total_platforms == 1
        assert result.total_roms == 1
        patched["scoped"].assert_called_once()
        assert [r.id for r in patched["scoped"].call_args.kwargs["roms"]] == [7]

    async def test_only_the_selected_roms_smart_collections_are_recounted(
        self, patched
    ):
        await scan_platforms(
            platform_ids=[1],
            metadata_sources=[],
            scan_type=ScanType.COMPLETE,
            roms_ids=[7],
        )

        patched["refresh_scoped"].assert_called_once_with([7])
        patched["refresh_all"].assert_not_called()

    @pytest.mark.parametrize("visible", [True, False])
    async def test_a_hidden_rom_or_platform_is_skipped_like_a_missing_one(
        self, patched, mocker, visible
    ):
        mocker.patch.object(db_user_handler, "get_user", return_value=MagicMock(id=3))
        permissions = mocker.patch.object(scan_module, "resolve_permissions")
        permissions.return_value.can_see_rom.return_value = visible
        permissions.return_value.can_see_platform.return_value = visible
        patched["get_platforms"].return_value = ["test"]

        for named in (
            {"platform_ids": [], "roms_ids": [7]},
            {"platform_ids": [1]},
            {"platform_ids": [], "platform_fs_slugs": ["test"]},
        ):
            await scan_platforms(
                metadata_sources=[],
                scan_type=ScanType.COMPLETE,
                started_by_user_id=3,
                **named,
            )

        assert patched["scoped"].await_count == int(visible)
        assert patched["identify_platform"].await_count == 2 * visible

    async def test_a_library_scan_still_recounts_everything(self, patched, mocker):
        mocker.patch.object(
            fs_platform_handler,
            "get_platforms",
            AsyncMock(return_value=["test"]),
        )

        await scan_platforms(
            platform_ids=[],
            metadata_sources=[],
            scan_type=ScanType.COMPLETE,
        )

        patched["refresh_all"].assert_called_once()
        patched["refresh_scoped"].assert_not_called()


class TestPostScanRecommendations:
    """Games scanned today get their edges now, not at the next nightly build."""

    async def test_the_scan_hands_over_the_roms_it_wrote(self, patched, mocker):
        top_up = mocker.patch.object(scan_module, "top_up_similarity")

        async def scan_two_roms(**kwargs):
            kwargs["scanned_rom_ids"].update({11, 12})
            return kwargs["scan_stats"]

        mocker.patch.object(
            scan_module, "_identify_platform", side_effect=scan_two_roms
        )

        await scan_platforms(platform_ids=[], metadata_sources=[])

        top_up.assert_called_once_with({11, 12})

    async def test_a_scan_that_wrote_nothing_still_calls_through(self, patched, mocker):
        """The empty case is the indexer's to short-circuit, not the scan's."""
        top_up = mocker.patch.object(scan_module, "top_up_similarity")

        await scan_platforms(platform_ids=[], metadata_sources=[])

        top_up.assert_called_once_with(set())

    async def test_a_failure_to_index_does_not_fail_the_scan(self, patched, mocker):
        mocker.patch.object(
            scan_module, "top_up_similarity", side_effect=RuntimeError("boom")
        )

        await scan_platforms(platform_ids=[], metadata_sources=[])

        emitted = patched.emit.await_args
        assert emitted is not None
        assert emitted.args[0] == "scan:done"
        assert emitted.kwargs["to"] == [user_room(VIEWER_ID)]


class TestPostScanIdentityKeyStatistics:
    """A fresh install samples `rom_identity_keys` while it is still empty, so
    the scan that fills it has to hand the optimizer a fresh sample."""

    async def test_a_completed_scan_resamples_the_identity_keys(self, patched, mocker):
        refresh = mocker.patch.object(db_rom_handler, "refresh_identity_key_statistics")

        await scan_platforms(platform_ids=[], metadata_sources=[])

        refresh.assert_called_once_with()

    async def test_a_failure_to_resample_does_not_fail_the_scan(self, patched, mocker):
        mocker.patch.object(
            db_rom_handler,
            "refresh_identity_key_statistics",
            side_effect=RuntimeError("boom"),
        )

        await scan_platforms(platform_ids=[], metadata_sources=[])

        assert patched.emit.await_args.args[0] == "scan:done"


class TestGetPico8CoverUrl:
    """Tests for the PICO-8 cover art URL helper on FSRomsHandler."""

    @pytest.fixture
    def handler(self):
        return FSRomsHandler()

    def test_returns_file_url_for_pico8_cartridge(self, handler: FSRomsHandler):
        url = handler.get_pico8_cover_url(
            platform_slug=UPS.PICO,
            fs_name="mygame.p8.png",
            fs_path="pico/roms",
        )
        expected = "file://pico/roms/mygame.p8.png"
        assert url == expected

    def test_returns_none_for_non_pico8_platform(self, handler: FSRomsHandler):
        url = handler.get_pico8_cover_url(
            platform_slug="snes",
            fs_name="mygame.p8.png",
            fs_path="snes/roms",
        )
        assert url is None

    def test_returns_none_for_plain_p8_text_file(self, handler: FSRomsHandler):
        """Plain .p8 files are text-only and have no embedded PNG image."""
        url = handler.get_pico8_cover_url(
            platform_slug=UPS.PICO,
            fs_name="mygame.p8",
            fs_path="pico/roms",
        )
        assert url is None

    def test_returns_none_for_unrelated_extension(self, handler: FSRomsHandler):
        url = handler.get_pico8_cover_url(
            platform_slug=UPS.PICO,
            fs_name="mygame.zip",
            fs_path="pico/roms",
        )
        assert url is None

    def test_url_starts_with_file_scheme(self, handler: FSRomsHandler):
        url = handler.get_pico8_cover_url(
            platform_slug=UPS.PICO,
            fs_name="cart.p8.png",
            fs_path="pico/roms",
        )
        assert url is not None
        assert url.startswith("file://")

    def test_url_contains_fs_path_and_name(self, handler: FSRomsHandler):
        fs_path = "pico/roms"
        fs_name = "celeste.p8.png"
        url = handler.get_pico8_cover_url(
            platform_slug=UPS.PICO,
            fs_name=fs_name,
            fs_path=fs_path,
        )
        assert url is not None
        assert fs_path in url
        assert fs_name in url


class TestScanConcurrency:
    """A scan already in flight must block another from being enqueued."""

    @pytest.fixture
    def emit(self, mocker):
        emit = AsyncMock()
        mocker.patch.object(socket_handler.socket_server, "emit", emit)
        return emit

    @pytest.fixture(autouse=True)
    def authorized(self, mocker):
        user = MagicMock()
        user.oauth_scopes = [Scope.TASKS_RUN]
        mocker.patch.object(
            scan_module, "get_authenticated_user", AsyncMock(return_value=user)
        )
        mocker.patch.object(scan_module, "DEV_MODE", False)
        return user

    async def test_enqueues_on_the_scan_queue_when_nothing_running(self, mocker, emit):
        # The scan queue has a worker of its own, so a scan cannot sit behind a
        # cleanup, nor hold one up for hours.
        patch_scan_jobs(mocker)
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_called_once()

    async def test_the_scan_remembers_who_started_it(self, mocker, emit, authorized):
        patch_scan_jobs(mocker)
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        assert enqueue.call_args.kwargs["started_by_user_id"] == authorized.id

    @pytest.mark.parametrize(
        ("options", "expected"),
        [({}, ["igdb", "ss"]), ({"apis": []}, []), ({"apis": ["moby"]}, ["moby"])],
        ids=["left-out", "none", "picked"],
    )
    async def test_a_scan_without_apis_uses_the_enabled_sources(
        self, mocker, emit, options, expected
    ):
        patch_scan_jobs(mocker)
        mocker.patch.object(
            scan_module, "get_enabled_metadata_sources", return_value=["igdb", "ss"]
        )
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick", **options})

        assert enqueue.call_args is not None
        assert enqueue.call_args.kwargs["metadata_sources"] == expected

    async def test_refuses_when_a_scan_is_running(self, mocker, emit):
        patch_scan_jobs(mocker, running=make_job(SCAN_PLATFORMS_FUNC))
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_not_called()
        emit.assert_awaited_once()
        assert emit.await_args.args[0] == "scan:done_ko"

    async def test_checks_again_once_another_request_has_queued_its_scan(
        self, mocker, emit
    ):
        # Two requests on different web workers must not both pass the check.
        queued: list[Job] = []
        patch_scan_jobs(mocker)
        mocker.patch.object(
            scan_module,
            "get_blocking_library_scans",
            side_effect=lambda workers: (None, list(queued)),
        )
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        async with redis_lock(scan_module.LIBRARY_SCAN_REQUEST_LOCK, timeout_seconds=5):
            request = asyncio.create_task(scan_handler("sid", {"type": "quick"}))
            # Without the lock the request would have queued its scan by now.
            await asyncio.sleep(0.2)
            queued.append(make_job(SCAN_PLATFORMS_FUNC))
        await request

        enqueue.assert_not_called()
        assert emit.await_args is not None
        assert emit.await_args.args[0] == "scan:done_ko"

    async def test_refuses_when_the_request_lock_stays_held(self, mocker, emit):
        patch_held_scan_request_lock(mocker)
        patch_scan_jobs(mocker)
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_not_called()
        assert emit.await_args is not None
        assert emit.await_args.args[0] == "scan:done_ko"

    async def test_a_timeout_past_the_lock_is_not_a_scan_in_flight(self, mocker):
        patch_scan_jobs(mocker)
        mocker.patch.object(scan_queue, "enqueue", side_effect=TimeoutError)

        with pytest.raises(TimeoutError):
            await scan_module.queue_scan(ScanPayload(apis=[]), started_by_user_id=1)

        assert not await async_cache.exists(scan_module.LIBRARY_SCAN_REQUEST_LOCK)

    async def test_releases_the_request_lock_once_queued(self, mocker, emit):
        patch_scan_jobs(mocker)
        mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        assert not await async_cache.exists(scan_module.LIBRARY_SCAN_REQUEST_LOCK)

    @pytest.mark.parametrize(
        "options",
        [
            {"type": "deep"},
            {"type": None},
            {"platform": [1]},
            {"apis": ["nope"]},
            {"platforms": [None]},
        ],
        ids=["unknown-type", "no-type", "misspelt-key", "unknown-source", "null-id"],
    )
    async def test_refuses_options_the_payload_does_not_take(
        self, mocker, emit, options
    ):
        patch_scan_jobs(mocker)
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", options)

        enqueue.assert_not_called()
        assert emit.await_args is not None
        assert emit.await_args.args[0] == "scan:done_ko"
        assert emit.await_args.args[1].startswith("Invalid scan options: ")

    async def test_refuses_when_no_scan_worker_listens(self, mocker, emit):
        patch_scan_jobs(mocker)
        mocker.patch.object(Worker, "all", return_value=[])
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick", "roms_ids": [7]})

        enqueue.assert_not_called()
        assert emit.await_args is not None
        assert emit.await_args.args[0] == "scan:done_ko"
        assert "worker" in emit.await_args.args[1]

    async def test_refuses_when_a_scan_is_queued(self, mocker, emit):
        patch_scan_jobs(mocker, scan_queued=[make_job(SCAN_PLATFORMS_FUNC)])
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_not_called()

    async def test_a_scheduled_watcher_scan_does_not_block(self, mocker, emit):
        # A delayed watcher scan only moves when the scheduler releases it, so
        # a scheduler that is down would refuse manual scans for good.
        patch_scan_jobs(
            mocker,
            scheduled=[make_job(SCAN_PLATFORMS_FUNC, status=JobStatus.SCHEDULED)],
        )
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_called_once()

    @pytest.mark.parametrize("queue", ["high_queued", "low_queued"])
    async def test_a_scan_left_on_an_older_queue_still_blocks(
        self, mocker, emit, queue
    ):
        # A scan enqueued by an older release sits on one of the other queues,
        # where a worker will still run it.
        patch_scan_jobs(mocker, **{queue: [make_job(SCAN_PLATFORMS_FUNC)]})
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_not_called()

    async def test_a_cancelled_queued_scan_does_not_block(self, mocker, emit):
        patch_scan_jobs(
            mocker,
            scan_queued=[make_job(SCAN_PLATFORMS_FUNC, status=JobStatus.CANCELED)],
        )
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_called_once()

    async def test_a_queued_scan_whose_status_is_gone_does_not_block(
        self, mocker, emit
    ):
        # RQ raises rather than reporting a status once the job hash expires.
        job = make_job(SCAN_PLATFORMS_FUNC)
        job.get_status.side_effect = InvalidJobOperation
        patch_scan_jobs(mocker, scan_queued=[job])
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_called_once()

    async def test_a_worker_holding_a_job_that_is_gone_does_not_block(
        self, mocker, emit
    ):
        patch_scan_jobs(mocker, worker_lost=True)
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_called_once()

    async def test_refusal_names_the_scan_in_the_way(self, mocker, emit):
        patch_scan_jobs(
            mocker,
            running=make_job(
                SCAN_PLATFORMS_FUNC, status=JobStatus.STARTED, task_name="Quick Scan"
            ),
        )
        mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        assert emit.await_args.args[1] == "Quick Scan is already running"

    async def test_refusal_says_a_stopping_scan_is_worth_retrying(self, mocker, emit):
        # A stopped scan holds the worker until it unwinds, which reads as a
        # scan in progress unless the client is told to come back.
        patch_scan_jobs(
            mocker,
            running=make_job(
                SCAN_PLATFORMS_FUNC, status=JobStatus.CANCELED, task_name="Quick Scan"
            ),
        )
        mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        assert "still stopping" in emit.await_args.args[1]

    async def test_refusal_reports_a_queued_scan_as_queued(self, mocker, emit):
        patch_scan_jobs(
            mocker, scan_queued=[make_job(SCAN_PLATFORMS_FUNC, task_name="Full Scan")]
        )
        mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        assert emit.await_args.args[1] == "Full Scan is already queued"

    async def test_a_rom_scan_is_accepted_while_a_library_scan_runs(self, mocker, emit):
        # The metadata refresh dialog fans a multi-platform selection into one
        # request per platform, so each one has to be accepted.
        patch_scan_jobs(mocker, running=make_job(SCAN_PLATFORMS_FUNC))
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick", "roms_ids": [7]})

        enqueue.assert_called_once()
        assert enqueue.call_args.kwargs["at_front"] is True

    async def test_a_library_scan_does_not_ask_to_jump_the_queue(self, mocker, emit):
        patch_scan_jobs(mocker)
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        assert enqueue.call_args.kwargs["at_front"] is False

    async def test_a_running_rom_scan_does_not_block_a_library_scan(self, mocker, emit):
        # It is done in seconds, so the library scan just queues behind it.
        patch_scan_jobs(mocker, running=make_scoped_job())
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_called_once()

    async def test_a_queued_rom_scan_does_not_block_a_library_scan(self, mocker, emit):
        patch_scan_jobs(mocker, scan_queued=[make_scoped_job()])
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_called_once()

    async def test_refuses_when_the_scheduled_rescan_is_running(self, mocker, emit):
        # Every task runs through the same runner, so the scheduled rescan is
        # only recognisable by the type its job carries.
        patch_scan_jobs(mocker, running=make_task_job())
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_not_called()

    async def test_ignores_unrelated_jobs(self, mocker, emit):
        # Only scans block scans; a cleanup or metadata task must not.
        patch_scan_jobs(
            mocker,
            running=make_job(NON_SCAN_FUNC),
            scan_queued=[make_job(NON_SCAN_FUNC)],
            low_queued=[make_job(NON_SCAN_FUNC)],
            scheduled=[make_job(NON_SCAN_FUNC, status=JobStatus.SCHEDULED)],
        )
        enqueue = mocker.patch.object(scan_queue, "enqueue")

        await scan_handler("sid", {"type": "quick"})

        enqueue.assert_called_once()


class TestStopFlagOwnership:
    """A starting scan must not erase a stop request aimed at another scan."""

    @pytest.fixture(autouse=True)
    def bail_out_early(self, mocker):
        """Return from scan_platforms right after the stop flag is handled."""
        mocker.patch.object(
            scan_module, "_get_socket_manager", return_value=AsyncMock()
        )
        mocker.patch.object(
            scan_module, "begin_ss_scan", new=AsyncMock(return_value=None)
        )
        mocker.patch.object(
            fs_platform_handler,
            "get_platforms",
            AsyncMock(side_effect=FolderStructureNotMatchException()),
        )

    @pytest.fixture
    def redis(self, mocker):
        return mocker.patch.object(scan_module, "redis_client")

    async def test_clears_a_stale_flag_when_no_scan_is_running(self, mocker, redis):
        patch_scan_jobs(mocker)
        mocker.patch.object(scan_module, "get_current_job", return_value=None)

        await scan_platforms(platform_ids=[], metadata_sources=[])

        redis.delete.assert_called_once_with(scan_module.STOP_SCAN_FLAG)

    async def test_clears_the_flag_set_against_itself(self, mocker, redis):
        own_job = make_job(SCAN_PLATFORMS_FUNC)
        patch_scan_jobs(mocker, running=own_job)
        mocker.patch.object(scan_module, "get_current_job", return_value=own_job)

        await scan_platforms(platform_ids=[], metadata_sources=[])

        redis.delete.assert_called_once_with(scan_module.STOP_SCAN_FLAG)

    async def test_leaves_another_running_scans_flag_alone(self, mocker, redis):
        # The other scan may not have polled the flag yet, and dropping it here
        # would let a scan the user stopped carry on to completion.
        patch_scan_jobs(mocker, running=make_job(SCAN_PLATFORMS_FUNC))
        mocker.patch.object(
            scan_module, "get_current_job", return_value=make_job(SCAN_PLATFORMS_FUNC)
        )

        await scan_platforms(platform_ids=[], metadata_sources=[])

        redis.delete.assert_not_called()


class TestStopScan:
    """Stopping must clear queued scans as well as the running one."""

    @pytest.fixture
    def emit(self, mocker):
        emit = AsyncMock()
        mocker.patch.object(socket_handler.socket_server, "emit", emit)
        return emit

    @pytest.fixture(autouse=True)
    def authorized(self, mocker):
        user = MagicMock()
        user.oauth_scopes = [Scope.TASKS_RUN]
        mocker.patch.object(
            scan_module, "get_authenticated_user", AsyncMock(return_value=user)
        )

    @pytest.fixture
    def redis(self, mocker):
        return mocker.patch.object(scan_module, "redis_client")

    async def test_sets_stop_flag_for_running_scan(self, mocker, emit, redis):
        running = make_job(SCAN_PLATFORMS_FUNC)
        patch_scan_jobs(mocker, running=running)

        await stop_scan_handler("sid")

        running.cancel.assert_called_once()
        redis.set.assert_called_once_with(scan_module.STOP_SCAN_FLAG, 1)

    async def test_sets_stop_flag_for_running_scheduled_rescan(
        self, mocker, emit, redis
    ):
        # The flag is the only channel an in-flight scan polls, so missing the
        # scheduled rescan here makes stopping it a silent no-op.
        running = make_task_job()
        patch_scan_jobs(mocker, running=running)

        await stop_scan_handler("sid")

        redis.set.assert_called_once_with(scan_module.STOP_SCAN_FLAG, 1)

    async def test_cancels_queued_scans(self, mocker, emit, redis):
        queued = [make_job(SCAN_PLATFORMS_FUNC), make_job(SCAN_PLATFORMS_FUNC)]
        patch_scan_jobs(
            mocker, running=make_job(SCAN_PLATFORMS_FUNC), scan_queued=queued
        )

        await stop_scan_handler("sid")

        for job in queued:
            job.cancel.assert_called_once()

    async def test_a_second_stop_on_an_unwinding_scan_is_not_an_error(
        self, mocker, emit, redis
    ):
        # The first Stop marks the job cancelled, but the worker still holds it
        # while it unwinds, so the second Stop reaches it again.
        running = make_job(SCAN_PLATFORMS_FUNC, status=JobStatus.CANCELED)
        running.cancel.side_effect = InvalidJobOperation
        patch_scan_jobs(mocker, running=running)

        await stop_scan_handler("sid")

        redis.set.assert_called_once_with(scan_module.STOP_SCAN_FLAG, 1)

    async def test_cancels_watcher_scans(self, mocker, emit, redis):
        # Cancelling only the high priority queue would hand the worker the
        # watcher's scan the moment the running one unwinds.
        low_queued = make_job(SCAN_PLATFORMS_FUNC)
        scheduled = make_job(SCAN_PLATFORMS_FUNC, status=JobStatus.SCHEDULED)
        patch_scan_jobs(mocker, low_queued=[low_queued], scheduled=[scheduled])

        await stop_scan_handler("sid")

        low_queued.cancel.assert_called_once()
        # Cancelling a delayed job takes it out of the scheduled registry too,
        # so nothing releases it once the delay is up.
        scheduled.cancel.assert_called_once()

    async def test_cancels_queued_scans_with_none_running(self, mocker, emit, redis):
        # Stopping a scan that has not been picked up yet must still drop it,
        # and must not leave a stop flag behind for the next scan to trip on.
        queued = [make_job(SCAN_PLATFORMS_FUNC)]
        patch_scan_jobs(mocker, scan_queued=queued)

        await stop_scan_handler("sid")

        queued[0].cancel.assert_called_once()
        redis.set.assert_not_called()

    async def test_no_scan_to_stop(self, mocker, emit, redis):
        patch_scan_jobs(mocker)

        await stop_scan_handler("sid")

        redis.set.assert_not_called()


class TestReportScanFailure:
    """A scan that could not report its own end is reported for it."""

    @pytest.fixture
    def emit(self, mocker):
        manager = AsyncMock()
        mocker.patch.object(scan_module, "_get_socket_manager", return_value=manager)
        return manager.emit

    def report(self, exc: type[BaseException], *, reported: bool = False):
        job = make_job(
            SCAN_PLATFORMS_FUNC,
            meta={scan_module.SCAN_REPORTED_META_KEY: True} if reported else None,
        )
        scan_module.report_scan_failure(job, MagicMock(), exc, exc("boom"), None)

    def test_reports_a_scan_its_worker_abandoned(self, emit):
        self.report(AbandonedJobError)

        emit.assert_awaited_once()
        assert emit.await_args.args[0] == "scan:done_ko"

    def test_reports_a_scan_the_job_timeout_killed(self, emit):
        # SIGALRM parked between coroutine steps unwinds the event loop, so
        # scan_platforms never runs its own exit paths and never flags the job.
        self.report(JobTimeoutException)

        emit.assert_awaited_once()
        assert emit.await_args.args[0] == "scan:done_ko"
        assert "SCAN_TIMEOUT" in emit.await_args.args[1]

    def test_reports_a_failure_that_never_reached_the_scans_own_handler(self, emit):
        # The setup before scan_platforms' try block has no exit path of its
        # own, so nothing but this tells the clients the scan is gone.
        self.report(RuntimeError)

        emit.assert_awaited_once()
        assert emit.await_args.args[0] == "scan:done_ko"

    def test_stays_quiet_for_a_failure_the_scan_already_reported(self, emit):
        # scan_platforms emits on its way out, so reporting here would double up.
        self.report(RuntimeError, reported=True)

        emit.assert_not_awaited()

    def test_stays_quiet_when_the_timeout_landed_inside_the_coroutine(self, emit):
        # SIGALRM raised in a scan_platforms frame is caught by its own
        # `except Exception`, which emits and re-raises.
        self.report(JobTimeoutException, reported=True)

        emit.assert_not_awaited()

    def test_notifies_whoever_started_the_scan(self, emit, mocker):
        notify_scan_end = mocker.patch.object(
            scan_module, "notify_scan_end", AsyncMock()
        )
        job = make_job(SCAN_PLATFORMS_FUNC)
        job.kwargs = {"started_by_user_id": 9}

        scan_module.report_scan_failure(
            job, MagicMock(), AbandonedJobError, AbandonedJobError("boom"), None
        )

        notify_scan_end.assert_awaited_once_with(
            9, "the worker running it stopped unexpectedly"
        )

    def test_reports_a_scan_whose_kwargs_can_no_longer_be_loaded(self, emit, mocker):
        # An abandoned scan pickled by an older release must not crash the
        # registry sweep that calls this.
        notify_scan_end = mocker.patch.object(
            scan_module, "notify_scan_end", AsyncMock()
        )
        job = make_job(SCAN_PLATFORMS_FUNC)
        type(job).kwargs = PropertyMock(side_effect=DeserializationError("stale"))

        scan_module.report_scan_failure(
            job, MagicMock(), AbandonedJobError, AbandonedJobError("boom"), None
        )

        emit.assert_awaited_once()
        notify_scan_end.assert_awaited_once_with(
            None, "the worker running it stopped unexpectedly"
        )

    def test_logs_the_files_the_scan_was_reading(self, emit, mocker):
        mock_log = mocker.patch.object(scan_module, "log")
        job = make_job(
            SCAN_PLATFORMS_FUNC,
            meta={scan_module.SCAN_IN_FLIGHT_META_KEY: ["ps2/A.chd", "ps2/B.chd"]},
        )

        scan_module.report_scan_failure(
            job, MagicMock(), AbandonedJobError, AbandonedJobError("boom"), None
        )

        logged = mock_log.warning.call_args.args[0]
        assert logged.endswith(
            "the worker running it stopped unexpectedly, "
            "while scanning ps2/A.chd, ps2/B.chd"
        )
        # The clients may not be allowed to see those ROMs.
        assert emit.await_args.args[1] == "the worker running it stopped unexpectedly"

    def test_swallows_a_report_that_cannot_be_sent(self, emit):
        # RQ re-raises out of the registry sweep that calls this, which would
        # leave the abandoned scans in the registry and stop the worker.
        emit.side_effect = ConnectionError("redis is gone")

        self.report(AbandonedJobError)

        emit.assert_called_once()


class TestScanningFile:
    """The job meta lists the files a scan is reading, for a killed worker's report."""

    def test_lists_each_file_until_its_scan_ends(self, scan_job):
        key = scan_module.SCAN_IN_FLIGHT_META_KEY
        with scan_module._scanning_file("ps2/A.chd"):
            with scan_module._scanning_file("ps2/B.chd"):
                assert scan_job.meta[key] == ["ps2/A.chd", "ps2/B.chd"]
            assert scan_job.meta[key] == ["ps2/A.chd"]

        assert scan_job.meta[key] == []

    def test_drops_a_file_whose_scan_raised(self, scan_job):
        with pytest.raises(RuntimeError):
            with scan_module._scanning_file("ps2/A.chd"):
                raise RuntimeError("boom")

        assert scan_job.meta[scan_module.SCAN_IN_FLIGHT_META_KEY] == []

    def test_does_nothing_outside_a_job(self, mocker):
        mocker.patch.object(scan_module, "get_current_job", return_value=None)
        update_job_meta = mocker.patch.object(scan_module, "update_job_meta")

        with scan_module._scanning_file("ps2/A.chd"):
            pass

        update_job_meta.assert_not_called()

    async def test_lists_a_rom_while_identifying_it(self, mocker, scan_job):
        _, platform = patch_identify_rom(
            mocker,
            parsed=ParsedRomFiles(
                rom_files=[], crc_hash="", md5_hash="", sha1_hash="", ra_hash=""
            ),
            roms_fs_structure="test/roms",
            name_with_no_tags="Broken",
            platform_slug="test",
        )
        seen: list[list[str]] = []

        async def fake_scan_rom(**kwargs):
            seen.append(list(scan_job.meta[scan_module.SCAN_IN_FLIGHT_META_KEY]))
            return MagicMock(is_identified=False)

        mocker.patch.object(scan_module, "scan_rom", side_effect=fake_scan_rom)

        await run_identify_rom(platform, make_fs_rom("Broken.chd"))

        assert seen == [["test/roms/Broken.chd"]]
        assert scan_job.meta[scan_module.SCAN_IN_FLIGHT_META_KEY] == []

    async def test_skips_a_quick_scan_of_a_known_rom(self, mocker, scan_job):
        _, platform = patch_identify_rom(
            mocker,
            parsed=ParsedRomFiles(
                rom_files=[], crc_hash="", md5_hash="", sha1_hash="", ra_hash=""
            ),
            roms_fs_structure="test/roms",
            name_with_no_tags="Game",
            platform_slug="test",
        )
        mocker.patch.object(
            scan_module,
            "refresh_rom_files",
            AsyncMock(return_value=MagicMock(changed=False, new_files=0)),
        )
        rom = Rom(fs_name="Game.zip", fs_path="test/roms", platform_id=1)
        rom.id = 7

        await _identify_rom(
            platform=platform,
            fs_rom=make_fs_rom("Game.zip"),
            rom=rom,
            scan_type=ScanType.QUICK,
            roms_ids=[],
            metadata_sources=[],
            launchbox_remote_enabled=False,
            audience=_audience(AsyncMock()),
            scan_stats=AsyncMock(),
            scanned_rom_ids=set(),
        )

        assert scan_module.SCAN_IN_FLIGHT_META_KEY not in scan_job.meta


def test_scan_stats_reports_file_counters():
    stats = ScanStats(updated_roms=2, new_files=5)

    assert stats.to_dict()["updated_roms"] == 2
    assert stats.to_dict()["new_files"] == 5


class TestQuickScanCoversRomFiles:
    def test_quick_scan_covers_new_and_existing_roms(self, rom: Rom):
        assert should_scan_rom(ScanType.QUICK, N64, None, [], []) is True
        assert should_scan_rom(ScanType.QUICK, N64, rom, [], []) is True

    def test_scoped_quick_scan_respects_roms_ids(self, rom: Rom):
        assert should_scan_rom(ScanType.QUICK, N64, None, [rom.id], []) is False
        assert should_scan_rom(ScanType.QUICK, N64, rom, [rom.id + 99], []) is False
        assert should_scan_rom(ScanType.QUICK, N64, rom, [rom.id], []) is True


class TestShouldHashIncrementally:
    def test_selected_metadata_scans_are_incremental(self, rom: Rom):
        assert _should_hash_incrementally(ScanType.UPDATE, rom, [rom.id]) is True
        assert _should_hash_incrementally(ScanType.UNMATCHED, rom, [rom.id]) is True
        assert _should_hash_incrementally(ScanType.UPDATE, rom, []) is False
        assert _should_hash_incrementally(ScanType.UPDATE, rom, [rom.id + 1]) is False

    @pytest.mark.parametrize("scan_type", [ScanType.COMPLETE, ScanType.HASHES])
    def test_full_rescans_read_every_file(self, rom: Rom, scan_type: ScanType):
        assert _should_hash_incrementally(scan_type, rom, [rom.id]) is False


@pytest.fixture
def identify_harness(mocker):
    """`_identify_rom` with every collaborator stubbed, so a scan type's
    control flow can be asserted without a database or a filesystem."""
    mocker.patch.object(scan_module, "redis_client", Mock(get=Mock(return_value=None)))

    fs = fs_rom_handler
    mocker.patch.object(
        fs,
        "parse_tags",
        return_value=ParsedTags(
            version="", revision="", regions=[], languages=[], other_tags=[]
        ),
    )
    mocker.patch.object(fs, "get_roms_fs_structure", return_value="test/roms")
    mocker.patch.object(fs, "get_file_name_with_no_tags", return_value="Game")
    get_rom_files = mocker.patch.object(
        fs,
        "get_rom_files",
        AsyncMock(
            return_value=ParsedRomFiles(
                rom_files=[], crc_hash="", md5_hash="", sha1_hash="", ra_hash=""
            )
        ),
    )

    config = MagicMock()
    config.SKIP_HASH_CALCULATION = False
    config.SKIP_TITLE_ID_EXTRACTION = False
    config.EMBED_SWITCH_TITLE_IDS = False
    get_config = mocker.patch.object(config_manager, "get_config", return_value=config)

    scan_rom = mocker.patch.object(
        scan_module, "scan_rom", AsyncMock(return_value=MagicMock(is_identified=False))
    )

    mocker.patch.object(scan_module, "download_rom_resources", new=AsyncMock())
    mocker.patch.object(scan_handler_module, "SimpleRomSchema", MagicMock())

    db = mocker.patch.object(scan_module, "db_rom_handler")
    mocker.patch.object(reassociation_module, "db_rom_handler", db)
    db.add_rom.return_value = MagicMock(
        is_identified=False, id=1, url_cover="", url_manual="", url_screenshots=[]
    )
    stub_new_rom_store(mocker, db, rom_id=1)
    db.get_matching_missing_rom.return_value = None
    db.sync_rom_files.return_value = SyncedRomFiles(files=[], orphaned_cover_paths=[])

    loaded_rom_files = mocker.patch.object(
        scan_module, "loaded_rom_files", return_value=["stored-row"]
    )
    refresh = mocker.patch.object(
        scan_module,
        "refresh_rom_files",
        AsyncMock(
            return_value=RomFilesRefresh(new_files=2, updated_files=0, removed_files=1)
        ),
    )

    def existing_rom() -> Rom:
        rom = Rom(platform_id=1, fs_name="Game", fs_path="test/roms")
        rom.id = 1
        return rom

    async def run(
        rom: Rom | None,
        scan_type: ScanType,
        roms_ids: list[int],
        audience: ScanAudience | None = None,
        scan_stats: AsyncMock | None = None,
        cnfg: MagicMock | None = None,
    ) -> None:
        fs_rom: FSRom = {
            "fs_name": "Game",
            "fs_path": "test/roms",
            "flat": False,
            "files": [],
            "crc_hash": "",
            "md5_hash": "",
            "sha1_hash": "",
            "ra_hash": "",
        }
        platform = Platform(name="Test", slug="test", fs_slug="test")
        platform.id = 1
        await _identify_rom(
            platform=platform,
            fs_rom=fs_rom,
            rom=rom,
            scan_type=scan_type,
            roms_ids=roms_ids,
            metadata_sources=[],
            launchbox_remote_enabled=False,
            audience=audience or _audience(AsyncMock()),
            scan_stats=scan_stats or AsyncMock(),
            scanned_rom_ids=set(),
            cnfg=cnfg,
        )

    return SimpleNamespace(
        config=config,
        get_config=get_config,
        db=db,
        scan_rom=scan_rom,
        get_rom_files=get_rom_files,
        loaded_rom_files=loaded_rom_files,
        refresh=refresh,
        existing_rom=existing_rom,
        run=run,
    )


class TestIdentifyRomFiles:
    """A quick scan hands an existing rom to `refresh_rom_files` and skips the
    metadata pipeline; a rom not yet in the database goes the regular way."""

    async def test_existing_rom_only_refreshes_its_files(self, identify_harness):
        rom = identify_harness.existing_rom()
        socket_manager = AsyncMock()
        audience = _audience(socket_manager)
        scan_stats = AsyncMock()

        await identify_harness.run(
            rom,
            ScanType.QUICK,
            [],
            audience=audience,
            scan_stats=scan_stats,
        )

        identify_harness.refresh.assert_awaited_once_with(rom, identify_harness.config)
        identify_harness.scan_rom.assert_not_called()
        identify_harness.db.add_rom.assert_not_called()
        scan_stats.increment.assert_awaited_once_with(
            audience=audience, scanned_roms=1, updated_roms=1, new_files=2
        )
        identify_harness.db.get_rom_simple.assert_called_once_with(rom.id)
        socket_manager.emit.assert_awaited_once()
        emitted = socket_manager.emit.await_args
        assert emitted is not None
        assert emitted.args[0] == "scan:scanning_rom"
        assert emitted.kwargs["to"] == [user_room(VIEWER_ID)]

    async def test_a_passed_config_is_not_reloaded(self, identify_harness):
        rom = identify_harness.existing_rom()
        cnfg = MagicMock()

        await identify_harness.run(rom, ScanType.QUICK, [], cnfg=cnfg)

        identify_harness.refresh.assert_awaited_once_with(rom, cnfg)
        identify_harness.get_config.assert_not_called()

    async def test_a_quick_scan_leaves_a_rom_without_a_file_alone(
        self, identify_harness
    ):
        rom = identify_harness.existing_rom()
        rom.is_metadata_only = True
        audience = _audience(AsyncMock())
        scan_stats = AsyncMock()

        await identify_harness.run(
            rom,
            ScanType.QUICK,
            [],
            audience=audience,
            scan_stats=scan_stats,
        )

        identify_harness.refresh.assert_not_called()
        identify_harness.scan_rom.assert_not_called()
        scan_stats.increment.assert_awaited_once_with(audience=audience, scanned_roms=1)

    @pytest.mark.parametrize(
        "fileless", [{"is_physical": True}, {"is_metadata_only": True}]
    )
    async def test_a_selected_rom_without_a_file_gets_metadata_without_reading_disk(
        self, identify_harness, fileless
    ):
        rom = identify_harness.existing_rom()
        for key, value in fileless.items():
            setattr(rom, key, value)

        await identify_harness.run(rom, ScanType.UNMATCHED, [rom.id])

        identify_harness.get_rom_files.assert_not_called()
        identify_harness.refresh.assert_not_called()
        identify_harness.db.sync_rom_files.assert_not_called()
        identify_harness.scan_rom.assert_awaited_once()

    async def test_unchanged_rom_emits_nothing(self, identify_harness):
        identify_harness.refresh.return_value = RomFilesRefresh(
            new_files=0, updated_files=0, removed_files=0
        )
        socket_manager = AsyncMock()
        audience = _audience(socket_manager)
        scan_stats = AsyncMock()

        await identify_harness.run(
            identify_harness.existing_rom(),
            ScanType.QUICK,
            [],
            audience=audience,
            scan_stats=scan_stats,
        )

        scan_stats.increment.assert_awaited_once_with(
            audience=audience, scanned_roms=1, updated_roms=0, new_files=0
        )
        identify_harness.db.get_rom_simple.assert_not_called()
        socket_manager.emit.assert_not_awaited()

    async def test_new_rom_takes_the_regular_path(self, identify_harness):
        await identify_harness.run(None, ScanType.QUICK, [])

        identify_harness.refresh.assert_not_called()
        identify_harness.scan_rom.assert_awaited_once()
        identify_harness.db.add_scanned_roms.assert_called_once()


class TestIdentifyRomEmitsNewFlag:
    """Clients bump live game counts off `is_new`, so a rescan of an existing
    rom must not report it as new."""

    @pytest.mark.parametrize(
        "case, is_new",
        [("new", True), ("existing", False), ("reassociated", False)],
    )
    async def test_scanning_rom_payload_flags_new_roms(
        self, mocker, identify_harness, case, is_new
    ):
        dumped = Mock(model_dump=Mock(side_effect=lambda **_: {"id": 1}))
        mocker.patch.object(
            scan_handler_module,
            "SimpleRomSchema",
            Mock(from_orm_with_factory=Mock(return_value=dumped)),
        )
        # Identified, so both the post-scan and the post-download emits fire.
        identify_harness.db.add_rom.return_value.is_identified = True
        if case == "reassociated":
            missing = identify_harness.existing_rom()
            identify_harness.db.get_matching_missing_rom.return_value = missing
            identify_harness.db.update_rom.return_value = missing
        socket_manager = AsyncMock()
        rom = identify_harness.existing_rom() if case == "existing" else None

        await identify_harness.run(
            rom, ScanType.COMPLETE, [], audience=_audience(socket_manager)
        )

        payloads = [
            call.args[1]
            for call in socket_manager.emit.await_args_list
            if call.args[0] == "scan:scanning_rom"
        ]
        assert [payload["is_new"] for payload in payloads] == [is_new, is_new]


class TestScanningRomFileFlags:
    """Every scan emit of a rom precedes the write of its file rows, so the file
    flags in its payload come from the files the scan read."""

    async def test_rebuilt_files_reach_every_emit(self, mocker, identify_harness):
        scanned = [
            RomFile(
                file_name="game.jsdos", file_path="test/roms/Game", file_size_bytes=1
            )
        ]
        identify_harness.get_rom_files.return_value = ParsedRomFiles(
            rom_files=scanned, crc_hash="", md5_hash="", sha1_hash="", ra_hash=""
        )
        identify_harness.db.add_rom.return_value.is_identified = True
        emit = mocker.patch.object(scan_module, "emit_scanning_rom", AsyncMock())

        await identify_harness.run(None, ScanType.COMPLETE, [])

        assert identify_harness.scan_rom.await_args.kwargs["scanned_files"] is scanned
        assert [call.kwargs["files"] for call in emit.await_args_list] == [
            scanned,
            scanned,
        ]

    async def test_payload_flags_follow_the_scanned_files(self, rom: Rom):
        loaded = db_rom_handler.get_rom(rom.id)
        assert loaded is not None
        files = [
            RomFile(
                file_name="game.jsdos",
                file_path=loaded.full_path,
                category=RomFileCategory.GAME,
            )
        ]
        socket_manager = AsyncMock()

        await scan_handler_module.emit_scanning_rom(
            _audience(socket_manager), loaded, is_new=True, files=files
        )

        payload = socket_manager.emit.await_args.args[1]
        assert payload["has_jsdos_bundle"] is True
        assert payload["has_nested_single_file"] is True


class TestIdentifyRomIncrementalHashing:
    """Selected-rom metadata scans hand the stored rows to the file rebuild so
    unchanged files keep their hashes; full rescans read every file."""

    async def test_selected_update_scan_passes_existing_files(self, identify_harness):
        rom = identify_harness.existing_rom()

        await identify_harness.run(rom, ScanType.UPDATE, [rom.id])

        identify_harness.loaded_rom_files.assert_called_once_with(rom)
        kwargs = identify_harness.get_rom_files.await_args.kwargs
        assert kwargs["existing_files"] == ["stored-row"]

    @pytest.mark.parametrize("scan_type", [ScanType.HASHES, ScanType.COMPLETE])
    async def test_full_rescans_rehash_everything(self, identify_harness, scan_type):
        rom = identify_harness.existing_rom()

        await identify_harness.run(rom, scan_type, [rom.id])

        kwargs = identify_harness.get_rom_files.await_args.kwargs
        assert kwargs["existing_files"] is None


class TestVisibilityWhileScanning:
    async def _scan(self, mocker, rom: Rom | None, scanned: Rom, **kwargs: Any) -> Mock:
        db, platform = patch_identify_rom(
            mocker,
            parsed=ParsedRomFiles(
                rom_files=[], crc_hash="", md5_hash="", sha1_hash="", ra_hash=""
            ),
            roms_fs_structure="gba/roms",
            name_with_no_tags="Game",
            platform_slug="gba",
        )
        db.add_rom.return_value = scanned
        mocker.patch.object(scan_module, "find_missing_rom", return_value=None)
        audience = Mock(emit_stats=AsyncMock(), emit_rom=AsyncMock())
        await _identify_rom(
            platform=platform,
            fs_rom=make_fs_rom("Game.gba", "gba/roms"),
            rom=rom,
            scan_type=ScanType.HASHES,
            roms_ids=[],
            metadata_sources=[],
            launchbox_remote_enabled=False,
            audience=audience,
            scan_stats=AsyncMock(),
            scanned_rom_ids=set(),
            **kwargs,
        )
        return audience

    @pytest.mark.parametrize(("min_age", "changed"), [(18, True), (12, False)])
    async def test_a_new_rating_is_noted(self, mocker, min_age: int, changed: bool):
        rom = Rom(fs_name="Game.gba", fs_path="gba/roms", platform_id=1, min_age=12)
        rom.id = 7
        changes = Mock()

        await self._scan(
            mocker,
            rom,
            MagicMock(is_identified=False, id=7, min_age=min_age),
            rating_changes=changes,
        )

        assert [c.args for c in changes.add.call_args_list] == [(7,)] * changed

    @pytest.mark.parametrize("hidden", [True, False])
    async def test_a_row_that_took_over_a_hide_is_not_announced(
        self, mocker, hidden: bool
    ):
        """The audience was read before the new row, and so before its hide."""
        mocker.patch.object(db_permission_handler, "is_rom_hidden", return_value=hidden)

        audience = await self._scan(
            mocker,
            None,
            MagicMock(is_identified=False, id=7, min_age=None),
            twin_platform_ids={2},
        )

        assert audience.reload.called is hidden

    async def test_a_scan_job_ends_only_once_its_ratings_are_checked(
        self, patched, mocker
    ):
        """A job's event loop stops with it, along with any check still waiting."""
        mocker.patch.object(scan_module, "get_current_job", return_value=Mock())
        mocker.patch.object(permission_events, "RATING_CHECK_DELAY_SECONDS", 0.01)
        close = mocker.patch.object(
            permission_events, "close_unplayable_games", AsyncMock()
        )

        async def rate_one(**kwargs: Any) -> ScanStats:
            kwargs["rating_changes"].add(7)
            return cast(ScanStats, kwargs["scan_stats"])

        mocker.patch.object(scan_module, "_identify_platform", side_effect=rate_one)

        await scan_platforms(platform_ids=[], metadata_sources=[])

        close.assert_awaited_once_with({7})
