"""Queueing the push-pull syncs users ask for."""

from collections.abc import Iterable
from typing import Final

from rq import Queue
from rq.exceptions import NoSuchJobError
from rq.job import Job, JobStatus
from rq.registry import StartedJobRegistry

from handler.database import db_sync_session_handler
from handler.redis_handler import (
    get_job_kwargs,
    get_job_status,
    has_live_worker,
    high_prio_queue,
    redis_client,
    redis_lock,
    sync_queue,
)
from handler.sync.push_pull.remote import DEVICE_SYNC_SECONDS
from logger.logger import log
from models.device import Device
from models.sync_session import SyncSession
from tasks.registry import SYNC_PUSH_PULL_SPEC

# The dotted path of the sync job, checked by a test because importing the
# function here would load the sync engine.
PUSH_PULL_FUNC: Final = "tasks.sync_push_pull_task.run_push_pull_sync"
# The syncs one user may have waiting or running, so theirs never fill the queue.
MAX_ACTIVE_SYNCS_PER_USER: Final = 3
_ENQUEUE_LOCK_SECONDS: Final = 5
_USER_META_KEY: Final = "sync_user_id"
# Where a sync can be waiting: see `_enqueue`.
_QUEUES: Final = (sync_queue, high_prio_queue)
_ACTIVE_STATUSES: Final = frozenset(
    (JobStatus.QUEUED, JobStatus.STARTED, JobStatus.DEFERRED, JobStatus.SCHEDULED)
)


class TooManySyncs(Exception):
    """The user already has as many syncs waiting or running as they may."""


def _job_id(device_id: str) -> str:
    return f"push-pull-{device_id}"


def _get_job(device_id: str) -> Job | None:
    try:
        return Job.fetch(_job_id(device_id), connection=redis_client)
    except NoSuchJobError:
        return None


def _count_active(user_id: int, queues: Iterable[Queue]) -> int:
    # Read from the queues rather than the user's devices, as a sync outlives a
    # device deleted under it.
    job_ids = {
        job_id
        for queue in queues
        for job_id in (
            *queue.get_job_ids(),
            *StartedJobRegistry(queue=queue).get_job_ids(cleanup=False),
        )
    }
    jobs = Job.fetch_many(job_ids, connection=redis_client)
    return sum(
        job is not None and job.meta.get(_USER_META_KEY) == user_id for job in jobs
    )


def _active_session(job: Job, user_id: int) -> SyncSession | None:
    session_id = (get_job_kwargs(job) or {}).get("session_id")
    if session_id is None:
        return None
    return db_sync_session_handler.get_session(session_id=session_id, user_id=user_id)


async def enqueue_push_pull(device: Device) -> SyncSession:
    """Queue a sync of one device, or return the one it is already waiting on.

    Raises:
        TooManySyncs: The device's owner has too many syncs of other devices open.
    """
    try:
        async with redis_lock(
            f"romm:push_pull:enqueue:{device.user_id}",
            timeout_seconds=_ENQUEUE_LOCK_SECONDS,
        ):
            return _enqueue(device)
    except TimeoutError as exc:
        raise TooManySyncs from exc


def _enqueue(device: Device) -> SyncSession:
    # The sync worker is optional, and a sync left on its queue never runs without it.
    queues = _QUEUES if has_live_worker(sync_queue) else (high_prio_queue,)
    job = _get_job(device.id)
    if job is not None:
        waiting = get_job_status(job) in _ACTIVE_STATUSES and job.origin in {
            queue.name for queue in queues
        }
        if waiting and (active := _active_session(job, device.user_id)):
            return active
        # The finished or stranded job holds the id the new one takes.
        job.delete()
    if _count_active(device.user_id, queues) >= MAX_ACTIVE_SYNCS_PER_USER:
        raise TooManySyncs

    sync_session = db_sync_session_handler.create_session(
        device_id=device.id, user_id=device.user_id
    )
    queues[0].enqueue(
        PUSH_PULL_FUNC,
        device_id=device.id,
        session_id=sync_session.id,
        force=True,
        job_id=_job_id(device.id),
        # The sync stops itself first, which leaves its session closed.
        job_timeout=DEVICE_SYNC_SECONDS + 2 * 60,
        meta={
            **SYNC_PUSH_PULL_SPEC.job_meta("sync_push_pull"),
            _USER_META_KEY: device.user_id,
        },
    )
    log.info(f"Enqueued push-pull sync for device {device.id}")
    return sync_session
