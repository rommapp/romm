"""Fire-and-forget sync tasks, held so the event loop keeps them alive."""

import asyncio
from collections.abc import Coroutine
from typing import Any

from utils.background_tasks import fire_and_forget


def spawn_sync_task[T](coro: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
    return fire_and_forget(coro)
