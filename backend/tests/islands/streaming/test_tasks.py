import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tests.auth_helpers import hide
from tests.factories import make_rom
from tests.islands.streaming.stubs import exit_pulls_spawned_inline

from handler.auth.permission_events import emit_permissions_changed
from handler.redis_handler import STREAMING_QUEUE_NAME, async_cache
from islands.streaming import session_store
from islands.streaming.config import (
    HOLD_CEILING_SECONDS,
    ResolvedContainer,
    reset_cache,
    resolve_entry,
    streaming_enabled,
)
from islands.streaming.containers import commands
from islands.streaming.sessions import lifecycle
from islands.streaming.tasks import (
    ReapStreamingSessionsTask,
    reap_streaming_sessions_task,
)
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom
from models.user import User
from tasks.registry import REAP_STREAMING_SESSIONS_SPEC, SCHEDULED_TASKS
from tasks.tasks import run_task_by_name
from utils.background_tasks import wait_for_background_tasks

N64 = {
    "platform": "n64",
    "host": "http://192.168.1.10:3000",
    "broker_host": "http://192.168.1.10:8000",
}
PSX = {
    "platform": "psx",
    "host": "http://192.168.1.11:3000",
    "broker_host": "http://192.168.1.11:8000",
}


@pytest.fixture(autouse=True)
async def clear_streaming_sessions():
    await async_cache.flushall()


@pytest.fixture(autouse=True)
def exit_pull_queue():
    with exit_pulls_spawned_inline() as queue:
        yield queue


@contextmanager
def _streaming(*containers: dict[str, Any], enabled: bool = True) -> Iterator[None]:
    cfg = MagicMock()
    cfg.STREAMING_ENABLED = enabled
    cfg.STREAMING_CONTAINERS = list(containers)
    reset_cache()
    with patch("islands.streaming.config.cm.get_config", return_value=cfg):
        try:
            yield
        finally:
            reset_cache()


def _resolved(entry: dict[str, Any]) -> ResolvedContainer:
    container = resolve_entry(entry)
    assert container is not None
    return container


def _ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


async def _hold(
    entry: dict[str, Any], *, idle_seconds: int, **fields: Any
) -> dict[str, Any]:
    """Store a claim on `entry` whose heartbeat is `idle_seconds` old."""
    session = {
        "user_id": 1,
        "platform": entry["platform"],
        "claimed_at": _ago(idle_seconds + 600),
        "last_seen": _ago(idle_seconds),
        **fields,
    }
    await async_cache.set(
        session_store.session_redis_key(_resolved(entry).key), json.dumps(session)
    )
    return session


def _stub_teardown(teardown: Any = None) -> Any:
    return patch(
        "islands.streaming.sessions.lifecycle.teardown_abandoned_session",
        new=teardown or AsyncMock(return_value=True),
    )


async def _stored(entry: dict[str, Any]) -> session_store.StreamingSession | None:
    return await session_store.get_session(_resolved(entry).key)


STALE = session_store._STREAMING_SESSION_STALE_SECONDS + 60


def test_the_reaper_runs_every_minute():
    assert SCHEDULED_TASKS["reap_streaming_sessions"] is REAP_STREAMING_SESSIONS_SPEC
    assert reap_streaming_sessions_task.spec is REAP_STREAMING_SESSIONS_SPEC
    assert REAP_STREAMING_SESSIONS_SPEC.cron_string == "* * * * *"


def test_the_reaper_is_scheduled_only_with_streaming_on():
    assert REAP_STREAMING_SESSIONS_SPEC.enabled is streaming_enabled()


def test_the_job_outlives_a_slow_teardown():
    """RQ kills a job at its timeout, and a teardown may hold its marker right
    up to the ceiling."""
    assert reap_streaming_sessions_task.spec.timeout >= HOLD_CEILING_SECONDS


def test_the_reaper_has_a_worker_of_its_own():
    """A teardown can hold its job for minutes, and the shared worker would
    make every other task wait behind it."""
    assert reap_streaming_sessions_task.spec.queue_name == STREAMING_QUEUE_NAME


def test_a_run_keeps_no_job_history():
    """At one run a minute, a day of kept results would bury every other task."""
    assert reap_streaming_sessions_task.spec.result_ttl == 0


async def test_a_stale_session_goes_through_the_abandoned_teardown():
    with _streaming(N64):
        session = await _hold(N64, idle_seconds=STALE)
        with _stub_teardown() as teardown:
            await ReapStreamingSessionsTask().run()

    teardown.assert_awaited_once_with(
        _resolved(N64), _resolved(N64).key, session, claimed_by=None
    )


async def test_fresh_sessions_and_drain_markers_are_left_alone():
    with _streaming(N64, PSX):
        await _hold(N64, idle_seconds=10)
        await async_cache.set(
            session_store.session_redis_key(_resolved(PSX).key),
            session_store.drain_marker("draining"),
        )
        with _stub_teardown() as teardown:
            await ReapStreamingSessionsTask().run()

    teardown.assert_not_awaited()


async def test_a_shared_container_tears_down_under_the_sessions_own_platform():
    """Records sharing a key differ in emulator and card sync, so the session's
    saves have to go out under the platform it was claimed for."""
    shared = {
        "host": N64["host"],
        "broker_host": N64["broker_host"],
        "platforms": {"n64": "mupen64plus", "psx": "duckstation"},
    }
    with _streaming(shared):
        await _hold(N64, idle_seconds=STALE, platform="psx")
        with _stub_teardown() as teardown:
            await ReapStreamingSessionsTask().run()

    teardown.assert_awaited_once()
    (record, _, _), _ = teardown.call_args
    assert record.platform == "psx"


async def test_one_failing_container_does_not_cut_the_others_short():
    """The job's event loop stops when the run returns, so a sibling teardown
    still in flight would be frozen partway."""
    finished: list[str] = []

    async def teardown(record: ResolvedContainer, *args: Any, **kwargs: Any) -> bool:
        if record.platform == "n64":
            raise ConnectionError("redis went away")
        await asyncio.sleep(0.05)
        finished.append(record.platform)
        return True

    with _streaming(N64, PSX):
        await _hold(N64, idle_seconds=STALE)
        await _hold(PSX, idle_seconds=STALE)
        with _stub_teardown(teardown):
            await ReapStreamingSessionsTask().run()

    assert finished == ["psx"]


async def test_nothing_runs_while_streaming_is_disabled():
    with _streaming(N64, enabled=False):
        await _hold(N64, idle_seconds=STALE)
        with _stub_teardown() as teardown:
            await ReapStreamingSessionsTask().run()

    teardown.assert_not_awaited()


async def test_nothing_is_reaped_right_after_a_backend_restart():
    """No heartbeat lands while the backend is down, though the stream plays on."""
    with _streaming(N64):
        await _hold(N64, idle_seconds=STALE)
        await session_store.start_restart_grace()
        with _stub_teardown() as teardown:
            await ReapStreamingSessionsTask().run()

    teardown.assert_not_awaited()


async def test_reaping_resumes_once_the_restart_grace_lapses():
    with _streaming(N64):
        await _hold(N64, idle_seconds=STALE)
        await session_store.start_restart_grace()
        await async_cache.delete(session_store._RESTART_GRACE_KEY)
        with _stub_teardown() as teardown:
            await ReapStreamingSessionsTask().run()

    teardown.assert_awaited_once()


async def test_the_restart_grace_lasts_one_stale_window():
    await session_store.start_restart_grace()

    ttl = await async_cache.ttl(session_store._RESTART_GRACE_KEY)
    assert 0 < ttl <= session_store._STREAMING_SESSION_STALE_SECONDS


async def test_a_reaped_session_frees_its_container_and_leaves_a_notice():
    with _streaming(N64):
        session = await _hold(N64, idle_seconds=STALE)
        with (
            patch(
                "islands.streaming.sessions.lifecycle.quiesce_container",
                new=AsyncMock(return_value=commands.StopOutcome()),
            ) as quiesce,
            patch("islands.streaming.sessions.lifecycle.record_play_session") as played,
        ):
            await ReapStreamingSessionsTask().run()

    quiesce.assert_awaited_once()
    played.assert_awaited_once_with(session)
    assert await _stored(N64) is None
    notice = await session_store.get_termination(_resolved(N64).key, 1)
    assert notice is not None and notice["reason"] == "abandoned"


async def test_a_failure_before_the_stop_leaves_the_session_for_the_next_run():
    """Freeing the container then would let a claim launch over an emulator still
    running on a card nobody evacuated."""
    with _streaming(N64):
        session = await _hold(N64, idle_seconds=STALE)
        with (
            patch(
                "islands.streaming.sessions.lifecycle.mark_exit_saves_pending",
                side_effect=[ConnectionError("redis blinked"), None],
            ),
            patch(
                "islands.streaming.sessions.lifecycle.quiesce_container",
                new=AsyncMock(return_value=commands.StopOutcome()),
            ) as quiesce,
            patch("islands.streaming.sessions.lifecycle.record_play_session"),
        ):
            await ReapStreamingSessionsTask().run()
            quiesce.assert_not_awaited()
            assert await _stored(N64) == session

            await ReapStreamingSessionsTask().run()

    quiesce.assert_awaited_once()
    assert await _stored(N64) is None


async def test_a_reaped_session_queues_its_exit_save_pull(exit_pull_queue: MagicMock):
    exit_pull_queue.enqueue.side_effect = None
    with _streaming(N64):
        await _hold(N64, idle_seconds=STALE, rom_id=7)
        with (
            patch(
                "islands.streaming.sessions.lifecycle.quiesce_container",
                new=AsyncMock(return_value=commands.StopOutcome()),
            ),
            patch("islands.streaming.sessions.lifecycle.record_play_session"),
        ):
            await run_task_by_name("reap_streaming_sessions")

    exit_pull_queue.enqueue.assert_called_once()
    assert exit_pull_queue.enqueue.call_args.kwargs["kwargs"]["rom_id"] == 7


async def test_overlapping_runs_tear_a_session_down_once():
    """Two workers can both see the same stale session; the drain marker's
    compare-and-set lets only one of them stop the emulator."""
    stops = 0

    async def quiesce(*args: Any, **kwargs: Any) -> commands.StopOutcome:
        nonlocal stops
        stops += 1
        await asyncio.sleep(0.05)
        return commands.StopOutcome()

    # Both runs read the stale session before either marks it.
    both_read = asyncio.Barrier(2)

    async def read_together(key: str) -> session_store.StreamingSession | None:
        session = await session_store.get_abandoned_session(key)
        await both_read.wait()
        return session

    with _streaming(N64):
        await _hold(N64, idle_seconds=STALE)
        with (
            patch(
                "islands.streaming.tasks.get_abandoned_session",
                new=read_together,
            ),
            patch(
                "islands.streaming.sessions.lifecycle.quiesce_container", new=quiesce
            ),
            patch("islands.streaming.sessions.lifecycle.record_play_session"),
        ):
            await asyncio.gather(
                ReapStreamingSessionsTask().run(), ReapStreamingSessionsTask().run()
            )

    assert stops == 1
    assert await _stored(N64) is None


class TestEndHiddenSessions:
    """A permission change ends the stream of a game its player can no longer see."""

    @pytest.fixture
    def stop(self, mocker):
        return mocker.patch.object(lifecycle, "_stop_and_collect", AsyncMock())

    async def _change_permissions(self, user: User) -> None:
        await emit_permissions_changed(user.id)
        await wait_for_background_tasks()

    async def test_ends_the_stream_and_leaves_a_notice(
        self, stop, rom: Rom, viewer_user: User, editor_user: User
    ):
        with _streaming(N64, PSX):
            await _hold(N64, idle_seconds=0, rom_id=rom.id, user_id=viewer_user.id)
            await _hold(PSX, idle_seconds=0, rom_id=rom.id, user_id=editor_user.id)

            hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
            await self._change_permissions(viewer_user)

            assert await _stored(N64) is None
            assert await _stored(PSX) is not None
            stop.assert_awaited_once()
            assert await session_store.get_termination(
                _resolved(N64).key, viewer_user.id
            )

    async def test_a_visible_game_and_a_desktop_keep_running(
        self, stop, rom: Rom, viewer_user: User, platform: Platform
    ):
        hide(PermEntity.ROMS, make_rom(platform, "other").id, user_id=viewer_user.id)
        with _streaming(N64, PSX):
            await _hold(N64, idle_seconds=0, rom_id=rom.id, user_id=viewer_user.id)
            await _hold(PSX, idle_seconds=0, user_id=viewer_user.id)

            await self._change_permissions(viewer_user)

        stop.assert_not_awaited()
