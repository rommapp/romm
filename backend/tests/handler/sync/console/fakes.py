"""An in-memory console behind `AsyncConsoleFtp`'s interface, and the files it holds."""

import ftplib
from collections.abc import Callable
from datetime import datetime, timezone
from typing import IO

from tests.handler.sync.retroarch.test_psp import _build_fake_sfo

from handler.sync.console.ftp import AsyncConsoleFtp, FtpEntry, FtpFileTooLarge

PS3_USER = "00000001"
PS3_SAVEDATA = f"/dev_hdd0/home/{PS3_USER}/savedata"
PS4_USER = "1cabafc9"
PS4_SAVEDATA = f"/user/home/{PS4_USER}/savedata"
WRITTEN_AT = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


def build_sfo(**fields: str) -> bytes:
    return _build_fake_sfo(dict(fields))


class FakeConsole(AsyncConsoleFtp):
    """A console filesystem behind the session the code under test receives."""

    def __init__(self, savedata: str = PS3_SAVEDATA) -> None:
        self.savedata = savedata
        self.files: dict[str, tuple[bytes, datetime]] = {}
        self.dirs: set[str] = {"/"}
        self.reads: list[str] = []
        self.writes: list[str] = []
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
        self.add_dir(path.rsplit("/", 1)[0])
        self.files[path] = (data, modified)

    def add_save(
        self, folder: str, files: dict[str, bytes], modified: datetime = WRITTEN_AT
    ) -> None:
        for name, data in files.items():
            self.add_file(f"{self.savedata}/{folder}/{name}", data, modified)

    def folder(self, path: str) -> dict[str, bytes]:
        prefix = f"{path}/"
        return {
            p.removeprefix(prefix): data
            for p, (data, _) in self.files.items()
            if p.startswith(prefix) and "/" not in p.removeprefix(prefix)
        }

    def _children(self, path: str) -> list[str]:
        prefix = path.rstrip("/") + "/"
        names = {
            p.removeprefix(prefix).split("/", 1)[0]
            for p in [*self.dirs, *self.files]
            if p.startswith(prefix) and p != prefix
        }
        return sorted(names)

    async def list(self, path: str) -> list[FtpEntry]:
        if path not in self.dirs:
            raise ftplib.error_perm(f"550 {path} not found")
        entries = []
        for name in self._children(path):
            child = f"{path.rstrip('/')}/{name}"
            if child in self.files:
                data, modified = self.files[child]
                size = self.listed_sizes.get(child, len(data))
                entries.append(FtpEntry(name, False, size, modified))
            else:
                entries.append(FtpEntry(name, True, 0, WRITTEN_AT))
        return entries

    async def exists(self, path: str) -> bool:
        return path in self.dirs or path in self.files

    async def download(
        self, path: str, write: Callable[[bytes], object], max_bytes: int
    ) -> int:
        data = await self.read(path, max_bytes)
        write(data)
        return len(data)

    async def read(self, path: str, max_bytes: int) -> bytes:
        self.reads.append(path)
        if path not in self.files:
            raise ftplib.error_perm(f"550 {path} not found")
        data = self.files[path][0]
        if self.on_read:
            self.on_read(path)
        if len(data) > max_bytes:
            raise FtpFileTooLarge(path)
        return data

    async def upload(self, path: str, source: IO[bytes]) -> None:
        if path.rsplit("/", 1)[0] not in self.dirs:
            raise ftplib.error_perm(f"550 no folder for {path}")
        self.writes.append(path)
        self.files[path] = (source.read(), datetime.now(timezone.utc))
        if self.on_write:
            self.on_write(path)

    async def mkdir(self, path: str) -> None:
        self.dirs.add(path)

    async def rename(self, source: str, target: str) -> None:
        for paths in (self.dirs, self.files):
            for path in [p for p in paths if p == source or p.startswith(f"{source}/")]:
                moved = target + path.removeprefix(source)
                if isinstance(paths, set):
                    paths.discard(path)
                    paths.add(moved)
                else:
                    paths[moved] = paths.pop(path)

    async def remove_tree(self, path: str) -> None:
        self.dirs = {p for p in self.dirs if p != path and not p.startswith(f"{path}/")}
        self.files = {
            p: v for p, v in self.files.items() if not p.startswith(f"{path}/")
        }

    async def close(self) -> None:
        pass
