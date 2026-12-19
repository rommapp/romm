"""An in-memory device behind `RemoteFs`, and the files it holds."""

from collections.abc import Callable
from datetime import datetime, timezone
from typing import IO

from handler.sync.push_pull.remote import (
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteNotFound,
)

WRITTEN_AT = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


class FakeRemote:
    """A device filesystem behind the connection the code under test receives."""

    def __init__(self) -> None:
        self.files: dict[str, tuple[bytes, datetime]] = {}
        self.dirs: set[str] = {"/"}
        self.reads: list[str] = []
        self.writes: list[str] = []
        self.closed = False
        # What a test does when the code reads or writes a path, as a game saving.
        self.on_read: Callable[[str], None] | None = None
        self.on_write: Callable[[str], None] | None = None
        # Sizes listed instead of the real ones, as a hostile server would.
        self.listed_sizes: dict[str, int] = {}

    def add_dir(self, path: str) -> None:
        while path not in self.dirs:
            self.dirs.add(path)
            path = path.rsplit("/", 1)[0] or "/"

    def add_file(self, path: str, data: bytes, modified: datetime = WRITTEN_AT) -> None:
        self.add_dir(path.rsplit("/", 1)[0] or "/")
        self.files[path] = (data, modified)

    def add_folder(
        self, path: str, files: dict[str, bytes], modified: datetime = WRITTEN_AT
    ) -> None:
        self.add_dir(path)
        for name, data in files.items():
            self.add_file(f"{path}/{name}", data, modified)

    def folder(self, path: str) -> dict[str, bytes]:
        prefix = f"{path}/"
        return {
            p.removeprefix(prefix): data
            for p, (data, _) in self.files.items()
            if p.startswith(prefix) and "/" not in p.removeprefix(prefix)
        }

    def names(self, path: str) -> set[str]:
        return set(self._children(path))

    def _children(self, path: str) -> list[str]:
        prefix = path.rstrip("/") + "/"
        return sorted(
            {
                p.removeprefix(prefix).split("/", 1)[0]
                for p in [*self.dirs, *self.files]
                if p.startswith(prefix) and p != prefix
            }
        )

    def _entry(self, path: str) -> RemoteEntry | None:
        name = path.rsplit("/", 1)[-1]
        if path in self.files:
            data, modified = self.files[path]
            return RemoteEntry(
                name, False, self.listed_sizes.get(path, len(data)), modified
            )
        if path in self.dirs:
            return RemoteEntry(name, True, 0, WRITTEN_AT)
        return None

    async def list(self, path: str) -> list[RemoteEntry]:
        if path not in self.dirs:
            raise RemoteNotFound(path)
        base = path.rstrip("/")
        return [
            entry
            for name in self._children(path)
            if (entry := self._entry(f"{base}/{name}"))
        ]

    async def stat(self, path: str) -> RemoteEntry | None:
        return self._entry(path)

    async def download(
        self, path: str, write: Callable[[bytes], object], max_bytes: int
    ) -> int:
        self.reads.append(path)
        if path not in self.files:
            raise RemoteNotFound(path)
        data = self.files[path][0]
        if self.on_read:
            self.on_read(path)
        if len(data) > max_bytes:
            raise RemoteFileTooLarge(path)
        write(data)
        return len(data)

    async def upload(self, path: str, source: IO[bytes]) -> None:
        if path.rsplit("/", 1)[0] not in self.dirs:
            raise RemoteNotFound(path)
        self.writes.append(path)
        self.files[path] = (source.read(), datetime.now(timezone.utc))
        if self.on_write:
            self.on_write(path)

    async def mkdir(self, path: str) -> None:
        self.dirs.add(path)

    async def rename(self, source: str, target: str) -> None:
        assert self._entry(target) is None, f"{target} exists"
        for path in [p for p in self.dirs if p == source or p.startswith(f"{source}/")]:
            self.dirs.discard(path)
            self.dirs.add(target + path.removeprefix(source))
        for path in [
            p for p in self.files if p == source or p.startswith(f"{source}/")
        ]:
            self.files[target + path.removeprefix(source)] = self.files.pop(path)

    async def remove(self, path: str) -> None:
        del self.files[path]

    async def remove_tree(self, path: str) -> None:
        self.dirs = {p for p in self.dirs if p != path and not p.startswith(f"{path}/")}
        self.files = {
            p: v for p, v in self.files.items() if not p.startswith(f"{path}/")
        }

    async def close(self) -> None:
        self.closed = True
