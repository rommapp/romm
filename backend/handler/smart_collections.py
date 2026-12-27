"""Following a change in what users can see into their smart collections."""

from collections.abc import Collection

from handler.database import db_collection_handler
from handler.redis_handler import default_queue
from logger.logger import log

# Every collection of every member of a large group runs one query each.
REFRESH_TIMEOUT_SECONDS = 30 * 60


def refresh_smart_collections_of(user_ids: Collection[int]) -> None:
    """Recompute the cached membership of these users' smart collections."""
    db_collection_handler.refresh_smart_collections(user_ids=user_ids)


def queue_smart_collections_refresh(user_ids: Collection[int]) -> None:
    """Refresh these users' smart collections in a job, as a group can have many."""
    try:
        default_queue.enqueue(
            refresh_smart_collections_of,
            list(user_ids),
            job_timeout=REFRESH_TIMEOUT_SECONDS,
            result_ttl=0,
            meta={"task_name": "Smart collections refresh"},
        )
    except Exception:  # noqa: BLE001 - the next scan refreshes every collection
        log.exception(f"Failed to queue a smart collections refresh for {user_ids}")
