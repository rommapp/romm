from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import NamedTuple

from adapters.services import arcadedb, screenscraper


class MediaSlot(NamedTuple):
    timeout: int
    report_status: Callable[[int], Awaitable[bool]]


@asynccontextmanager
async def media_download_slot(url: str) -> AsyncIterator[MediaSlot]:
    """Hold the request slot of the provider serving the URL, if it limits media downloads.

    Raises:
        ArcadeDBPausedError: Requests to Arcade Database are paused.
    """
    async with (
        arcadedb.media_download_slot(url) as report_status,
        screenscraper.media_download_slot(url) as timeout,
    ):
        yield MediaSlot(timeout, report_status)
