"""Tests for startup-time auto-enqueue of the recompute task."""

from pathlib import Path

import pytest
import startup
from fakeredis import FakeRedis
from rq import Queue
from rq.exceptions import DuplicateJobError, NoSuchJobError
from rq.job import JOB_ID_PATTERN, Job, JobStatus, Retry
from rq.registry import StartedJobRegistry

from config.config_manager import config_manager
from handler.database import db_save_handler
from handler.jobs.worker import RomMWorker
from handler.lookup.dump_store import DumpStore
from handler.metadata.launchbox_handler.types import LAUNCHBOX_METADATA_STORE
from handler.redis_handler import (
    async_cache,
    default_queue,
    high_prio_queue,
    low_prio_queue,
)
from tasks.manual.recompute_name_sort_keys import articles_digest
from tasks.registry import enqueue_task as enqueue_registered_task
from tasks.registry import get_task
from tasks.scheduled.update_switch_titledb import SWITCH_TITLEDB_STORE


@pytest.fixture
def enqueue_task(mocker):
    return mocker.patch.object(startup, "enqueue_task")


def test_enqueue_recompute_skips_when_no_missing_hashes(mocker, enqueue_task):
    """Saves all have content_hash -> no enqueue."""
    mocker.patch.object(
        db_save_handler, "count_saves_missing_content_hash", return_value=0
    )

    startup._enqueue_recompute_save_hashes_if_needed()

    enqueue_task.assert_not_called()


def test_enqueue_recompute_fires_when_missing_hashes_present(mocker, enqueue_task):
    """At least one Save row has NULL content_hash -> enqueue exactly once."""
    mocker.patch.object(
        db_save_handler, "count_saves_missing_content_hash", return_value=42
    )

    startup._enqueue_recompute_save_hashes_if_needed()

    enqueue_task.assert_called_once_with(
        "recompute_save_content_hashes",
        job_id=startup.RECOMPUTE_SAVE_HASHES_JOB_ID,
        # RQ settles the duplicate check and the enqueue in one round trip
        unique=True,
        retry=startup.BACKFILL_RETRY,
    )


@pytest.mark.parametrize(
    ("applied", "queued"),
    [(("the", "a", "an"), False), (("the", "die"), True), (None, True)],
    ids=["unchanged", "changed", "unrecorded"],
)
def test_enqueue_recompute_name_sort_keys_when_the_articles_change(
    mocker, enqueue_task, applied, queued
):
    mocker.patch.object(startup, "applied_sort_articles", return_value=applied)
    mocker.patch.object(startup, "sort_articles", return_value=("the", "a", "an"))
    mocker.patch.object(startup, "_free_finished_job_id")

    startup._enqueue_recompute_name_sort_keys_if_needed()

    if queued:
        enqueue_task.assert_called_once_with(
            "recompute_name_sort_keys",
            job_id=(
                f"{startup.RECOMPUTE_NAME_SORT_KEYS_JOB_ID}_"
                f"{articles_digest(('the', 'a', 'an'))}"
            ),
            unique=True,
            retry=startup.BACKFILL_RETRY,
        )
    else:
        enqueue_task.assert_not_called()


@pytest.mark.parametrize(
    ("status", "freed"),
    [
        (JobStatus.FINISHED, True),
        (JobStatus.FAILED, True),
        (JobStatus.QUEUED, False),
        (JobStatus.STARTED, False),
    ],
)
def test_a_stopped_job_frees_its_id_and_a_live_one_keeps_it(mocker, status, freed):
    job = mocker.Mock(get_status=mocker.Mock(return_value=status))
    mocker.patch.object(Job, "fetch", return_value=job)

    startup._free_finished_job_id("recompute_name_sort_keys_bootstrap_abc")

    assert job.delete.called is freed


def test_a_missing_job_leaves_nothing_to_free(mocker):
    mocker.patch.object(Job, "fetch", side_effect=NoSuchJobError)

    startup._free_finished_job_id("recompute_name_sort_keys_bootstrap_abc")


def test_enqueue_convert_webp_fires_when_not_queued(mocker, enqueue_task):
    """With no bootstrap job in flight, any finished job is freed and one is enqueued."""
    free_id = mocker.patch.object(startup, "_free_finished_job_id")

    startup._enqueue_convert_images_to_webp()

    free_id.assert_called_once_with(startup.CONVERT_IMAGES_TO_WEBP_JOB_ID)
    enqueue_task.assert_called_once_with(
        "convert_images_to_webp",
        job_id=startup.CONVERT_IMAGES_TO_WEBP_JOB_ID,
        unique=True,
        retry=startup.BACKFILL_RETRY,
    )


def _orphaned_backfill(retry: Retry | None) -> tuple[Queue, Job]:
    """A backfill left started, as when a restart kills its worker."""
    connection = FakeRedis(version=7)
    queue = Queue(low_prio_queue.name, connection=connection)
    job = enqueue_registered_task(
        "convert_images_to_webp",
        queue=queue,
        job_id=startup.CONVERT_IMAGES_TO_WEBP_JOB_ID,
        retry=retry,
    )
    queue.remove(job)
    worker = RomMWorker([queue], connection=connection)
    worker.prepare_execution(job)
    worker.prepare_job_execution(job)
    assert job.get_status() == JobStatus.STARTED
    return queue, job


@pytest.mark.parametrize(
    "retry", [startup.BACKFILL_RETRY, None], ids=["queued_with", "queued_without"]
)
def test_a_backfill_its_worker_died_on_is_queued_again(mocker, enqueue_task, retry):
    """The next start finds the id taken, and RQ's sweep must requeue the job."""
    queue, job = _orphaned_backfill(retry)
    mocker.patch.object(startup, "redis_client", queue.connection)
    enqueue_task.side_effect = DuplicateJobError("exists")

    startup._enqueue_convert_images_to_webp()

    StartedJobRegistry(queue=queue).cleanup(timestamp=2**40)

    assert job.get_status() == JobStatus.QUEUED
    assert queue.get_job_ids() == [job.id]


def test_a_backfill_out_of_retries_gets_no_more(mocker):
    """Otherwise a backfill that kills its worker would run again on every start."""
    queue, job = _orphaned_backfill(startup.BACKFILL_RETRY)
    job.retries_left = 0
    job.save()
    mocker.patch.object(startup, "redis_client", queue.connection)

    startup._allow_retries(job.id)

    assert Job.fetch(job.id, connection=queue.connection).retries_left == 0


def test_a_job_that_is_gone_is_not_recreated(mocker):
    connection = FakeRedis(version=7)
    mocker.patch.object(startup, "redis_client", connection)

    startup._allow_retries(startup.CONVERT_IMAGES_TO_WEBP_JOB_ID)

    assert connection.keys() == []


@pytest.mark.parametrize(
    "job_id",
    (startup.RECOMPUTE_SAVE_HASHES_JOB_ID, startup.CONVERT_IMAGES_TO_WEBP_JOB_ID),
)
def test_backfill_job_ids_are_valid_rq_ids(job_id):
    """RQ rejects any job_id not matching [A-Za-z0-9_-]+ (ValueError in set_id),
    which the broad except here would swallow -> backfill silently never
    enqueues. A colon was the original culprit."""
    assert JOB_ID_PATTERN.fullmatch(job_id)


def test_both_backfills_name_a_registered_task():
    """The name in the payload is all the runner gets, so it has to resolve."""
    assert get_task("recompute_save_content_hashes") is not None
    assert get_task("convert_images_to_webp") is not None


@pytest.mark.parametrize(
    "error", (DuplicateJobError("exists"), RuntimeError("redis gone"))
)
def test_a_failed_backfill_enqueue_does_not_crash_startup(mocker, error):
    """An in-flight job from a previous restart, or a Redis outage, is survivable."""
    mocker.patch.object(
        db_save_handler, "count_saves_missing_content_hash", return_value=10
    )
    mocker.patch.object(startup, "enqueue_task", side_effect=error)
    mocker.patch.object(startup, "redis_client", FakeRedis(version=7))

    startup._enqueue_recompute_save_hashes_if_needed()
    startup._enqueue_convert_images_to_webp()


def test_enqueue_recompute_swallows_count_error(mocker, enqueue_task):
    """A failed COUNT query must not crash startup."""
    mocker.patch.object(
        db_save_handler,
        "count_saves_missing_content_hash",
        side_effect=RuntimeError("db gone"),
    )

    startup._enqueue_recompute_save_hashes_if_needed()

    enqueue_task.assert_not_called()


class TestDropLegacySchedulerState:
    """The old scheduler's keys go on the first start after the migration."""

    @pytest.fixture
    def redis(self, mocker):
        redis = mocker.patch.object(startup, "redis_client")
        redis.scan_iter.return_value = []
        return redis

    def test_removes_the_scheduler_keys_with_no_jobs_left_behind(self, redis):
        redis.zrange.return_value = []

        startup._drop_legacy_scheduler_state()

        redis.delete.assert_called_once_with(*startup.LEGACY_SCHEDULER_KEYS)

    def test_deletes_orphaned_jobs_but_not_queued_ones(self, mocker, redis):
        redis.zrange.return_value = [b"orphan", b"queued"]
        for queue in (high_prio_queue, default_queue):
            mocker.patch.object(queue, "get_job_ids", return_value=[])
        mocker.patch.object(low_prio_queue, "get_job_ids", return_value=["queued"])

        startup._drop_legacy_scheduler_state()

        assert redis.delete.call_args_list[0].args == ("rq:job:orphan",)
        assert redis.delete.call_args_list[-1].args == startup.LEGACY_SCHEDULER_KEYS

    def test_survives_a_redis_failure(self, redis):
        redis.zrange.side_effect = RuntimeError("redis gone")

        startup._drop_legacy_scheduler_state()


class TestRebuildOutdatedMetadataStores:
    """A store an older release wrote is dropped, and its rebuild queued."""

    @staticmethod
    async def _seed_legacy_keys(*keys: str) -> None:
        for key in keys:
            await async_cache.set(key, "1")

    @staticmethod
    def _write_store_file(store: DumpStore, revision: str) -> Path:
        store.directory.mkdir(parents=True, exist_ok=True)
        path = store.directory / f"{store.name}.{revision}.sqlite"
        path.write_bytes(b"")
        return path

    async def test_launchbox_store_left_in_the_cache_is_dropped_and_rebuilt(
        self, enqueue_task
    ):
        await self._seed_legacy_keys(*startup.LEGACY_LAUNCHBOX_CACHE_KEYS)

        await startup._rebuild_outdated_metadata_stores()

        assert not await async_cache.exists(*startup.LEGACY_LAUNCHBOX_CACHE_KEYS)
        enqueue_task.assert_called_once_with(
            "update_launchbox_metadata",
            job_id=startup.UPDATE_LAUNCHBOX_METADATA_JOB_ID,
            unique=True,
            retry=startup.BACKFILL_RETRY,
        )

    async def test_launchbox_rebuild_waits_on_the_provider_being_enabled(
        self, mocker, enqueue_task
    ):
        """Dropping reclaims the memory; refilling it would serve nobody."""
        mocker.patch.object(
            startup,
            "METADATA_DUMP_STORES",
            (
                (
                    LAUNCHBOX_METADATA_STORE,
                    startup.LEGACY_LAUNCHBOX_CACHE_KEYS,
                    "update_launchbox_metadata",
                    startup.UPDATE_LAUNCHBOX_METADATA_JOB_ID,
                    False,
                ),
            ),
        )
        await self._seed_legacy_keys(*startup.LEGACY_LAUNCHBOX_CACHE_KEYS)

        await startup._rebuild_outdated_metadata_stores()

        assert not await async_cache.exists(*startup.LEGACY_LAUNCHBOX_CACHE_KEYS)
        enqueue_task.assert_not_called()

    async def test_switch_store_left_in_the_cache_is_dropped_and_rebuilt(
        self, enqueue_task
    ):
        await self._seed_legacy_keys(*startup.LEGACY_SWITCH_TITLEDB_CACHE_KEYS)

        await startup._rebuild_outdated_metadata_stores()

        enqueue_task.assert_called_once_with(
            "update_switch_titledb",
            job_id=startup.UPDATE_SWITCH_TITLEDB_JOB_ID,
            unique=True,
            retry=startup.BACKFILL_RETRY,
        )

    async def test_file_of_an_older_revision_is_deleted_and_rebuilt(self, enqueue_task):
        old_file = self._write_store_file(SWITCH_TITLEDB_STORE, "v0")

        await startup._rebuild_outdated_metadata_stores()

        assert not old_file.exists()
        enqueue_task.assert_called_once_with(
            "update_switch_titledb",
            job_id=startup.UPDATE_SWITCH_TITLEDB_JOB_ID,
            unique=True,
            retry=startup.BACKFILL_RETRY,
        )

    async def test_a_current_file_is_kept_and_not_rebuilt(self, enqueue_task):
        current = self._write_store_file(
            SWITCH_TITLEDB_STORE, SWITCH_TITLEDB_STORE.revision
        )
        await self._seed_legacy_keys(*startup.LEGACY_SWITCH_TITLEDB_CACHE_KEYS)

        await startup._rebuild_outdated_metadata_stores()

        assert current.exists()
        assert not await async_cache.exists(*startup.LEGACY_SWITCH_TITLEDB_CACHE_KEYS)
        enqueue_task.assert_not_called()

    async def test_fixture_indexes_are_dropped_from_the_cache(self, enqueue_task):
        await self._seed_legacy_keys(*startup.LEGACY_FIXTURE_CACHE_KEYS)

        await startup._rebuild_outdated_metadata_stores()

        assert not await async_cache.exists(*startup.LEGACY_FIXTURE_CACHE_KEYS)
        enqueue_task.assert_not_called()

    async def test_nothing_to_drop_queues_nothing(self, enqueue_task):
        await startup._rebuild_outdated_metadata_stores()

        enqueue_task.assert_not_called()


def test_warns_about_each_binding_to_an_unknown_platform(mocker):
    warnings = mocker.patch.object(
        startup, "unknown_binding_warnings", return_value=["first", "second"]
    )
    log = mocker.patch.object(startup, "log")

    startup._warn_about_unknown_platform_bindings()

    warnings.assert_called_once_with(config_manager.config)
    assert [call.args[0] for call in log.warning.call_args_list] == [
        "first",
        "second",
    ]
