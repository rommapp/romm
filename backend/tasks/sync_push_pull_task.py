"""Background task for Push-Pull sync mode: sync each push-pull device's saves both ways."""

import time
from collections import defaultdict
from typing import Any

from handler.database import db_device_handler
from handler.sync.push_pull.engine import sync_device
from handler.sync.push_pull.remote import DEVICE_SYNC_SECONDS
from logger.logger import log
from models.device import SyncMode
from tasks.registry import SYNC_PUSH_PULL_SPEC
from tasks.tasks import PeriodicTask


async def run_push_pull_sync(
    device_id: str | None = None,
    session_id: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Execute push-pull sync for one or all push_pull devices."""
    if not SYNC_PUSH_PULL_SPEC.enabled and not force:
        log.info("Push-pull sync not enabled, skipping")
        return {"status": "disabled"}

    if device_id:
        device = db_device_handler.get_device_by_id(device_id)
        if not device:
            return {"status": "error", "message": f"Device {device_id} not found"}
        devices = [device]
    else:
        devices = list(
            db_device_handler.get_all_devices_by_sync_mode(SyncMode.PUSH_PULL)
        )

    if not devices:
        log.info("No push_pull devices found")
        return {"status": "no_devices"}

    results = []
    # One user's slow devices share one device's time, so the rest get their turn.
    spent: defaultdict[int, float] = defaultdict(float)
    for device in devices:
        if not device.sync_enabled:
            continue
        if spent[device.user_id] >= DEVICE_SYNC_SECONDS:
            log.warning(f"Push-pull: no time left for device {device.id} in this run")
            results.append({"device_id": device.id, "status": "skipped"})
            continue
        started = time.monotonic()
        results.append(await sync_device(device, session_id=session_id))
        spent[device.user_id] += time.monotonic() - started
    return {"status": "completed", "device_results": results}


class SyncPushPullTask(PeriodicTask):
    """Periodic task to run push-pull sync for all configured devices."""

    def __init__(self) -> None:
        super().__init__(SYNC_PUSH_PULL_SPEC)

    async def run(self, *args: Any, **kwargs: Any) -> Any:
        return await run_push_pull_sync(**kwargs)


sync_push_pull_task = SyncPushPullTask()
