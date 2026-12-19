"""The file operations push-pull sync needs from a device, whatever protocol reaches it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import IO, Protocol


class RemoteUnreachable(Exception):
    """The device did not answer, as a device that is switched off does not."""


class RemoteNotFound(Exception):
    """The path does not exist on the device."""


class RemoteFileTooLarge(Exception):
    """A download passed the byte limit its caller set."""


@dataclass(frozen=True)
class RemoteEntry:
    """One entry of a directory listing."""

    name: str
    is_dir: bool
    size: int
    modified: datetime | None


class RemoteFs(Protocol):
    """A connection to a device's files, closed with `close`."""

    async def list(self, path: str) -> list[RemoteEntry]:
        """The files and folders in `path`, without `.` and `..`.

        Raises:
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
