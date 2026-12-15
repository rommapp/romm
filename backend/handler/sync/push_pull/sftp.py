"""`RemoteFs` over an SSH connection's SFTP subsystem."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import IO

import asyncssh

from handler.sync.push_pull.remote import (
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteNotFound,
)

_CHUNK_BYTES = 64 * 1024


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
            return cls(conn, await conn.start_sftp_client())
        except BaseException:
            conn.close()
            raise

    async def list(self, path: str) -> list[RemoteEntry]:
        try:
            names = await self._sftp.readdir(path)
        except asyncssh.SFTPNoSuchFile as exc:
            raise RemoteNotFound(path) from exc
        entries = []
        for item in names:
            name = (
                item.filename
                if isinstance(item.filename, str)
                else item.filename.decode("utf-8", errors="replace")
            )
            if name in (".", ".."):
                continue
            if entry := _entry(name, item.attrs):
                entries.append(entry)
        return entries

    async def stat(self, path: str) -> RemoteEntry | None:
        try:
            attrs = await self._sftp.stat(path)
        except asyncssh.SFTPNoSuchFile:
            return None
        return _entry(path.rstrip("/").rsplit("/", 1)[-1], attrs)

    async def download(
        self, path: str, write: Callable[[bytes], object], max_bytes: int
    ) -> int:
        written = 0
        async with self._sftp.open(path, "rb", encoding=None) as remote:
            while True:
                chunk: bytes = await remote.read(_CHUNK_BYTES)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise RemoteFileTooLarge(path)
                write(chunk)
        return written

    async def upload(self, path: str, source: IO[bytes]) -> None:
        async with self._sftp.open(path, "wb", encoding=None) as remote:
            while chunk := source.read(_CHUNK_BYTES):
                await remote.write(chunk)

    async def mkdir(self, path: str) -> None:
        await self._sftp.mkdir(path)

    async def rename(self, source: str, target: str) -> None:
        await self._sftp.rename(source, target)

    async def remove(self, path: str) -> None:
        await self._sftp.remove(path)

    async def remove_tree(self, path: str) -> None:
        await self._sftp.rmtree(path)

    async def close(self) -> None:
        self._sftp.exit()
        self._conn.close()
        await self._conn.wait_closed()
