"""The file operations push-pull sync needs from a device, whatever protocol reaches it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import IO, Final, Protocol

# How long one sync may keep a device's connection. What it didn't get to is
# picked up by the next sync, as each save is stored on its own.
DEVICE_SYNC_SECONDS: Final = 10 * 60
# Far more than any save folder holds; bounds a hostile server's listing.
MAX_LIST_ENTRIES: Final = 10_000


class RemoteUnreachable(Exception):
    """The device does not answer: it is switched off, or stopped mid-sync."""


class RemoteNotFound(Exception):
    """The path does not exist on the device."""


class RemoteFileTooLarge(Exception):
    """A download or a listing passed its limit."""


@dataclass(frozen=True)
class RemoteEntry:
    """One entry of a directory listing."""

    name: str
    is_dir: bool
    size: int
    modified: datetime | None


class RemoteFs(Protocol):
    """A connection to a device's files, closed with `close`.

    Every call raises `RemoteUnreachable` once the device stops answering.
    """

    async def list(self, path: str) -> list[RemoteEntry]:
        """The files and folders in `path`, without `.` and `..`.

        Raises:
            RemoteFileTooLarge: It holds more than `MAX_LIST_ENTRIES`.
            RemoteNotFound: `path` is not a directory on the device.
        """
        ...

    async def stat(self, path: str) -> RemoteEntry | None:
        """The entry at `path`, or None when nothing is there."""
        ...

    async def download(
        self, path: str, write: Callable[[bytes], object], max_bytes: int
    ) -> int:
        """Stream a file to `write`, returning its size.

        Raises:
            RemoteFileTooLarge: The file is larger than `max_bytes`.
        """
        ...

    async def upload(self, path: str, source: IO[bytes]) -> None: ...

    async def mkdir(self, path: str) -> None: ...

    async def rename(self, source: str, target: str) -> None:
        """Move `source` to `target`, which must not exist."""
        ...

    async def remove(self, path: str) -> None: ...

    async def remove_tree(self, path: str) -> None: ...

    async def close(self) -> None: ...
