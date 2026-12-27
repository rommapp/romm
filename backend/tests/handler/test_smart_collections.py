from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fakeredis import FakeRedis
from rq import Queue
from rq.job import Job, JobStatus

from handler import smart_collections
from handler.smart_collections import (
    queue_smart_collections_refresh,
    refresh_smart_collections_of,
)


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> Iterator[Queue]:
    queue = Queue("default", connection=FakeRedis(version=7))
    monkeypatch.setattr(smart_collections, "default_queue", queue)
    yield queue


def _start(queue: Queue) -> Job:
    """Take the next job off the queue, as a worker does before running it."""
    job_id = queue.pop_job_id()
    assert job_id is not None
    job = queue.fetch_job(job_id)
    assert job is not None
    job.set_status(JobStatus.STARTED)
    return job


def test_a_refresh_of_the_same_users_waits_once(queue: Queue) -> None:
    for user_ids in ((1, 2), (2, 1), [1, 2, 2]):
        queue_smart_collections_refresh(user_ids)

    [job] = queue.jobs
    assert job.func is refresh_smart_collections_of
    assert job.args == [[1, 2]]


def test_other_users_get_a_refresh_of_their_own(queue: Queue) -> None:
    for user_ids in ((1,), (2,), (1, 2)):
        queue_smart_collections_refresh(user_ids)

    assert [job.args for job in queue.jobs] == [[[1]], [[2]], [[1, 2]]]


def test_a_change_during_a_refresh_queues_one_more(queue: Queue) -> None:
    queue_smart_collections_refresh([1])
    running = _start(queue)

    queue_smart_collections_refresh([1])
    queue_smart_collections_refresh([1])

    [waiting] = queue.jobs
    assert waiting.id != running.id


@pytest.mark.parametrize(
    "lose",
    [
        lambda queue: _start(queue).delete(),
        lambda queue: queue.jobs[0].cancel(),
        lambda queue: queue.jobs[0].delete(),
    ],
    ids=["finished", "canceled", "deleted"],
)
def test_a_refresh_that_will_not_run_holds_up_no_other(
    queue: Queue, lose: Callable[[Queue], object]
) -> None:
    queue_smart_collections_refresh([1])
    lose(queue)

    queue_smart_collections_refresh([1])

    assert len(queue.jobs) == 1


def test_a_refresh_queued_by_a_concurrent_request_is_enough(
    queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_job = queue.create_job

    def create_after_another_request(*args: Any, **kwargs: Any) -> Job:
        monkeypatch.setattr(queue, "create_job", create_job)
        queue_smart_collections_refresh([1])
        return create_job(*args, **kwargs)

    monkeypatch.setattr(queue, "create_job", create_after_another_request)

    queue_smart_collections_refresh([1])

    assert len(queue.jobs) == 1
