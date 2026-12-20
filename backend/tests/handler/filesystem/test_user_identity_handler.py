import asyncio
import threading

import pytest

import handler.filesystem.user_identity_handler as identity_fs


@pytest.mark.asyncio
async def test_cancelled_lock_acquisition_closes_the_late_file_descriptor(
    admin_user, platform, tmp_path, monkeypatch
):
    original_acquire = identity_fs._acquire_identity_lock
    calls = 0
    started = threading.Event()
    release = threading.Event()
    acquired_late = threading.Event()

    def controlled_acquire(lock_path):
        nonlocal calls
        calls += 1
        if calls == 1:
            return original_acquire(lock_path)
        started.set()
        if not release.wait(2):
            raise TimeoutError("Timed out waiting to release the test lock")
        fd = original_acquire(lock_path)
        acquired_late.set()
        return fd

    monkeypatch.setattr(identity_fs, "_acquire_identity_lock", controlled_acquire)

    def handler():
        instance = identity_fs.FSUserIdentityHandler()
        instance.base_path = tmp_path
        return instance

    first = handler()
    second = handler()
    third = handler()

    async with first.identity_lock(admin_user, platform):
        waiting = asyncio.create_task(
            second.identity_lock(admin_user, platform).__aenter__()
        )
        assert await asyncio.to_thread(started.wait, 2)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        release.set()

    assert await asyncio.to_thread(acquired_late.wait, 2)

    third_lock = third.identity_lock(admin_user, platform)
    await asyncio.wait_for(third_lock.__aenter__(), timeout=1)
    await third_lock.__aexit__(None, None, None)
