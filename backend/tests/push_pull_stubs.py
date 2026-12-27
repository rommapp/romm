"""In-memory queues behind the push-pull sync trigger."""

import pytest
from fakeredis import FakeRedis
from rq import Queue

from handler.jobs import push_pull


def stub_push_pull_queues(monkeypatch: pytest.MonkeyPatch) -> dict[str, Queue]:
    """Point the trigger at queues of their own, named `sync` and `high`."""
    connection = FakeRedis(version=7)
    queues = {name: Queue(name, connection=connection) for name in ("sync", "high")}
    monkeypatch.setattr(push_pull, "redis_client", connection)
    monkeypatch.setattr(push_pull, "sync_queue", queues["sync"])
    monkeypatch.setattr(push_pull, "high_prio_queue", queues["high"])
    monkeypatch.setattr(push_pull, "_QUEUES", tuple(queues.values()))
    monkeypatch.setattr(push_pull, "has_live_worker", lambda _queue: True)
    return queues
