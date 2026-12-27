import asyncio

import pytest
from rq import Queue
from rq.job import JobStatus
from rq.utils import import_attribute
from tests.push_pull_stubs import stub_push_pull_queues

from handler.database import db_device_handler, db_sync_session_handler
from handler.jobs import push_pull
from handler.jobs.push_pull import (
    MAX_ACTIVE_SYNCS_PER_USER,
    PUSH_PULL_FUNC,
    TooManySyncs,
    enqueue_push_pull,
)
from models.device import Device, SyncMode
from models.user import User
from tasks.sync_push_pull_task import run_push_pull_sync


@pytest.fixture(autouse=True)
def queues(monkeypatch: pytest.MonkeyPatch) -> dict[str, Queue]:
    return stub_push_pull_queues(monkeypatch)


def _device(user: User, device_id: str) -> Device:
    return db_device_handler.add_device(
        Device(id=device_id, user_id=user.id, sync_mode=SyncMode.PUSH_PULL)
    )


def _session_ids(user: User) -> set[int]:
    return {s.id for s in db_sync_session_handler.get_sessions(user_id=user.id)}


def test_the_named_job_is_the_sync():
    assert import_attribute(PUSH_PULL_FUNC) is run_push_pull_sync


async def test_a_device_has_one_open_sync_at_a_time(
    admin_user: User, queues: dict[str, Queue]
):
    device = _device(admin_user, "deck")

    asked = await asyncio.gather(*(enqueue_push_pull(device) for _ in range(5)))

    assert len({session.id for session in asked}) == 1
    assert _session_ids(admin_user) == {asked[0].id}
    assert len(queues["sync"]) == 1


async def test_a_running_sync_is_returned_too(
    admin_user: User, queues: dict[str, Queue]
):
    device = _device(admin_user, "deck")
    running = await enqueue_push_pull(device)
    [job] = queues["sync"].get_jobs()
    queues["sync"].remove(job)
    job.set_status(JobStatus.STARTED)

    assert (await enqueue_push_pull(device)).id == running.id
    assert len(queues["sync"]) == 0


@pytest.mark.parametrize("ended", [JobStatus.FINISHED, JobStatus.FAILED])
async def test_a_device_syncs_again_once_its_sync_ended(
    admin_user: User, queues: dict[str, Queue], ended: JobStatus
):
    device = _device(admin_user, "deck")
    first = await enqueue_push_pull(device)
    [job] = queues["sync"].get_jobs()
    queues["sync"].remove(job)
    job.set_status(ended)

    second = await enqueue_push_pull(device)

    assert second.id != first.id
    assert len(queues["sync"]) == 1


async def test_a_user_has_a_few_open_syncs_at_most(
    admin_user: User, viewer_user: User, queues: dict[str, Queue]
):
    for index in range(MAX_ACTIVE_SYNCS_PER_USER):
        device = _device(admin_user, f"deck-{index}")
        await enqueue_push_pull(device)
        # A sync counts for as long as it is open, whatever became of its device.
        db_device_handler.delete_device(device.id, admin_user.id)

    with pytest.raises(TooManySyncs):
        await enqueue_push_pull(_device(admin_user, "one-more"))

    await enqueue_push_pull(_device(viewer_user, "handheld"))
    assert len(queues["sync"]) == MAX_ACTIVE_SYNCS_PER_USER + 1


async def test_without_a_sync_worker_the_general_one_takes_it(
    admin_user: User, queues: dict[str, Queue], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(push_pull, "has_live_worker", lambda _queue: False)

    await enqueue_push_pull(_device(admin_user, "deck"))

    assert (len(queues["sync"]), len(queues["high"])) == (0, 1)
