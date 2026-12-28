"""`RemoteFs` over an SSH connection's SFTP subsystem."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone
from typing import IO, Any, Final, cast

import asyncssh

from handler.sync.push_pull.remote import (
    MAX_LIST_ENTRIES,
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteNotFound,
    RemoteUnreachable,
)

# How long the device may take over any one request.
SFTP_TIMEOUT_SECONDS = 30
_CHUNK_BYTES = 64 * 1024
# Longer than any filesystem's names.
_MAX_NAME_LENGTH: Final = 1024


async def _answer[T](request: Awaitable[T]) -> T:
    """What the device answers, or `RemoteUnreachable` once it takes too long."""

    async def ask() -> T:
        return await request

    # A cancelled request asks the device to close its handle and waits for that too,
    # so it is left behind rather than awaited. Closing the connection ends it.
    asked = asyncio.create_task(ask())
    try:
        await asyncio.wait({asked}, timeout=SFTP_TIMEOUT_SECONDS)
        if not asked.done():
            raise RemoteUnreachable("The device stopped answering")
        return asked.result()
    finally:
        if not asked.done():
            asked.add_done_callback(_ignore_outcome)
            asked.cancel()


def _ignore_outcome(request: asyncio.Task[Any]) -> None:
    # Reading it keeps asyncio from logging an error nobody waits for.
    if not request.cancelled():
        request.exception()


def _entry(name: str, attrs: asyncssh.SFTPAttrs) -> RemoteEntry | None:
    """The entry for a file or folder; links and devices have none."""
    if attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY:
        is_dir = True
    elif attrs.type == asyncssh.FILEXFER_TYPE_REGULAR:
        is_dir = False
    else:
        return None
    return RemoteEntry(
        name=name,
        is_dir=is_dir,
        size=attrs.size or 0,
        modified=(
            datetime.fromtimestamp(attrs.mtime, tz=timezone.utc)
            if attrs.mtime is not None
            else None
        ),
    )


class SftpRemote:
    """A device's files through one SFTP session, which owns its SSH connection."""

    def __init__(
        self, conn: asyncssh.SSHClientConnection, sftp: asyncssh.SFTPClient
    ) -> None:
        self._conn = conn
        self._sftp = sftp

    @classmethod
    async def open(cls, conn: asyncssh.SSHClientConnection) -> SftpRemote:
        try:
            return cls(conn, await _answer(conn.start_sftp_client()))
        except BaseException:
            conn.close()
            raise

    async def _scan(self, path: str) -> AsyncIterator[tuple[str, asyncssh.SFTPAttrs]]:
        """Each name in a directory and what it is, up to `MAX_LIST_ENTRIES`."""
        listing = self._sftp.scandir(path)
        count = 0
        while (item := await _answer(anext(listing, None))) is not None:
            count += 1
            if count > MAX_LIST_ENTRIES:
                raise RemoteFileTooLarge(
                    f"{path} holds over {MAX_LIST_ENTRIES} entries"
                )
            raw = item.filename
            name = raw if isinstance(raw, str) else raw.decode(errors="replace")
            if name in (".", "..") or len(name) > _MAX_NAME_LENGTH:
                continue
            yield name, item.attrs

    async def list(self, path: str) -> list[RemoteEntry]:
        try:
            return [
                entry
                async for name, attrs in self._scan(path)
                if (entry := _entry(name, attrs))
            ]
        except asyncssh.SFTPNoSuchFile as exc:
            raise RemoteNotFound(path) from exc

    async def stat(self, path: str) -> RemoteEntry | None:
        try:
            attrs = await _answer(self._sftp.stat(path))
        except asyncssh.SFTPNoSuchFile:
            return None
        return _entry(path.rstrip("/").rsplit("/", 1)[-1], attrs)

    async def download(
        self, path: str, write: Callable[[bytes], object], max_bytes: int
    ) -> int:
        written = 0
        remote = await _answer(self._sftp.open(path, "rb", encoding=None))
        try:
            while chunk := await _answer(remote.read(_CHUNK_BYTES)):
                written += len(chunk)
                if written > max_bytes:
                    raise RemoteFileTooLarge(path)
                write(cast(bytes, chunk))
        finally:
            await _answer(remote.close())
        return written

    async def upload(self, path: str, source: IO[bytes]) -> None:
        remote = await _answer(self._sftp.open(path, "wb", encoding=None))
        try:
            while chunk := source.read(_CHUNK_BYTES):
                await _answer(remote.write(chunk))
        finally:
            await _answer(remote.close())

    async def mkdir(self, path: str) -> None:
        await _answer(self._sftp.mkdir(path))

    async def rename(self, source: str, target: str) -> None:
        await _answer(self._sftp.rename(source, target))

    async def remove(self, path: str) -> None:
        await _answer(self._sftp.remove(path))

    async def remove_tree(self, path: str) -> None:
        # Listed in full first, as deleting while listing makes some servers skip names.
        for name, attrs in [found async for found in self._scan(path)]:
            if "/" in name:
                raise ValueError(f"{path} lists the name {name!r}")
            child = f"{path}/{name}"
            if attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY:
                await self.remove_tree(child)
            else:
                await self.remove(child)
        await _answer(self._sftp.rmdir(path))

    async def close(self) -> None:
        self._sftp.exit()
        self._conn.close()
        try:
            await _answer(self._conn.wait_closed())
        except RemoteUnreachable:
            self._conn.abort()
