"""Refreshing users' smart collections after a change in what they can see."""

import hashlib
from collections.abc import Collection
from typing import Final

from redis.exceptions import WatchError
from rq.job import JobStatus

from handler.database import db_collection_handler
from handler.redis_handler import as_text, default_queue, get_job_status
from logger.logger import log

# Every collection of every member of a large group runs one query each.
REFRESH_TIMEOUT_SECONDS = 30 * 60

# Holds the id of the last refresh queued for a set of users.
_LAST_REFRESH_KEY_PREFIX: Final = "smart_collections:last_refresh:"
_LAST_REFRESH_TTL_SECONDS: Final = 24 * 60 * 60


def refresh_smart_collections_of(user_ids: Collection[int]) -> None:
    """Recompute the cached membership of these users' smart collections."""
    db_collection_handler.refresh_smart_collections(user_ids=user_ids)


def _is_waiting(job_id: bytes | str | None) -> bool:
    if job_id is None:
        return False
    job = default_queue.fetch_job(as_text(job_id))
    return job is not None and get_job_status(job, refresh=False) == JobStatus.QUEUED


def _queue_unless_waiting(user_ids: list[int]) -> None:
    digest = hashlib.sha256(repr(user_ids).encode()).hexdigest()
    key = f"{_LAST_REFRESH_KEY_PREFIX}{digest}"
    with default_queue.connection.pipeline() as pipe:
        while True:
            try:
                pipe.watch(key)
                # A job yet to start will see this change. A running one may
                # have read past it, so it doesn't count.
                if _is_waiting(pipe.get(key)):
                    return
                job = default_queue.create_job(
                    refresh_smart_collections_of,
                    args=[user_ids],
                    timeout=REFRESH_TIMEOUT_SECONDS,
                    result_ttl=0,
                    meta={"task_name": "Smart collections refresh"},
                )
                pipe.multi()
                pipe.set(key, job.id, ex=_LAST_REFRESH_TTL_SECONDS)
                default_queue.enqueue_job(job, pipeline=pipe)
                pipe.execute()
                return
            except WatchError:
                continue


def queue_smart_collections_refresh(user_ids: Collection[int]) -> None:
    """Refresh these users' smart collections in a job, as a group can have many.

    A refresh of the same users that is still waiting to run is left to do it.
    """
    try:
        _queue_unless_waiting(sorted(set(user_ids)))
    except Exception:  # noqa: BLE001 - the next scan refreshes every collection
        log.exception(f"Failed to queue a smart collections refresh for {user_ids}")
