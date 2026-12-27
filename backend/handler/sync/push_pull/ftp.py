"""`RemoteFs` over the FTP server a console homebrew runs, such as webMAN MOD's or GoldHEN's."""

from __future__ import annotations

import asyncio
import contextlib

# Consoles serve their files over plain FTP only, and only on the LAN.
import ftplib  # nosec B402
import socket
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import IO, TypeVar

from handler.sync.push_pull.remote import (
    MAX_LIST_ENTRIES,
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteNotFound,
    RemoteUnreachable,
)

FTP_TIMEOUT_SECONDS = 15
# Short enough for a person waiting on a connection test.
PROBE_TIMEOUT_SECONDS = 5
# How long a whole connection test may take, however the server paces its replies.
PROBE_DEADLINE_SECONDS = 15
_MLSD_FACTS = ("type", "size", "sizd", "modify")

# webMAN sends names as raw bytes; latin-1 round-trips any of them unchanged.
WIRE_ENCODING = "latin-1"
_CHUNK_BYTES = 64 * 1024

T = TypeVar("T")


def display_name(name: str) -> str:
    """A name as listed, decoded as the UTF-8 the console writes."""
    return name.encode(WIRE_ENCODING).decode("utf-8", errors="replace")


def _parse_modify(value: str | None) -> datetime | None:
    """An MLSD `modify` fact (``YYYYMMDDHHMMSS[.fff]``), which RFC 3659 puts in UTC."""
    if not value:
        return None
    try:
        return datetime.strptime(value[:14], "%Y%m%d%H%M%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def _parse_mlsd_line(line: str) -> tuple[str, dict[str, str]]:
    """A name and its facts, as `ftplib.FTP.mlsd` parses an MLSD line."""
    facts_found, _, name = line.rstrip("\r\n").partition(" ")
    facts = {}
    for fact in facts_found[:-1].split(";"):
        key, _, value = fact.partition("=")
        facts[key.lower()] = value
    return name, facts


def _parse_size(facts: dict[str, str]) -> int:
    try:
        return int(facts.get("size") or facts.get("sizd") or 0)
    except ValueError:
        return 0


class _DeadlineFtp(ftplib.FTP):  # nosec B321
    """An FTP client whose connections are cut at a deadline.

    A socket timeout starts over with every byte, so a server that sends one now
    and then would hold a blocking call for as long as it likes.
    """

    def __init__(self, socket_timeout: float, deadline: float | None) -> None:
        super().__init__(encoding=WIRE_ENCODING, timeout=socket_timeout)
        self._data: socket.socket | None = None
        self._timer: threading.Timer | None = None
        if deadline is not None:
            self._timer = threading.Timer(
                max(deadline - time.monotonic(), 0), self._cut
            )
            self._timer.daemon = True
            self._timer.start()

    def ntransfercmd(
        self, cmd: str, rest: int | str | None = None
    ) -> tuple[socket.socket, int | None]:
        self._data, size = super().ntransfercmd(cmd, rest)
        return self._data, size

    def _cut(self) -> None:
        for connection in (self._data, self.sock):
            if connection is not None:
                # Already closed when its transfer is over.
                with contextlib.suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        super().close()


class ConsoleFtp:
    """A blocking FTP session; `FtpRemote` runs it off the event loop."""

    def __init__(self, ftp: ftplib.FTP, deadline: float | None = None) -> None:
        self._ftp = ftp
        # A `time.monotonic()` past which listings and downloads give up.
        self._deadline = deadline

    @classmethod
    def connect(
        cls,
        host: str,
        port: int,
        socket_timeout: float = FTP_TIMEOUT_SECONDS,
        deadline: float | None = None,
    ) -> ConsoleFtp:
        ftp = _DeadlineFtp(socket_timeout, deadline)
        try:
            ftp.connect(host, port)
            # webMAN accepts any login, and anonymous is what other clients send.
            ftp.login()
            ftp.voidcmd("TYPE I")
        except BaseException:
            ftp.close()
            raise
        return cls(ftp, deadline)

    def _check_deadline(self) -> None:
        if self._deadline is not None and time.monotonic() > self._deadline:
            raise TimeoutError("The FTP session ran past its deadline")

    def _abort(self) -> None:
        try:
            self._ftp.abort()
        except ftplib.all_errors:
            pass

    def close(self) -> None:
        try:
            self._ftp.quit()
        except ftplib.all_errors:
            self._ftp.close()

    def list(self, path: str) -> list[RemoteEntry]:
        lines: list[str] = []

        def _collect(line: str) -> None:
            self._check_deadline()
            if len(lines) >= MAX_LIST_ENTRIES:
                raise RemoteFileTooLarge(
                    f"{path} holds over {MAX_LIST_ENTRIES} entries"
                )
            lines.append(line)

        try:
            self._ftp.sendcmd(f"OPTS MLST {';'.join(_MLSD_FACTS)};")
            self._ftp.retrlines(f"MLSD {path}", _collect)
        except (RemoteFileTooLarge, TimeoutError):
            self._abort()
            raise
        except ftplib.error_perm as exc:
            raise RemoteNotFound(path) from exc
        entries = []
        for name, facts in map(_parse_mlsd_line, lines):
            kind = facts.get("type", "").lower()
            if kind in ("cdir", "pdir") or name in (".", ".."):
                continue
            entries.append(
                RemoteEntry(
                    name=name,
                    is_dir=kind == "dir",
                    size=_parse_size(facts),
                    modified=_parse_modify(facts.get("modify")),
                )
            )
        return entries

    def stat(self, path: str) -> RemoteEntry | None:
        parent, _, name = path.rstrip("/").rpartition("/")
        try:
            entries = self.list(parent or "/")
        except RemoteNotFound:
            return None
        return next((entry for entry in entries if entry.name == name), None)

    def download(
        self, path: str, write: Callable[[bytes], object], max_bytes: int
    ) -> int:
        written = 0

        def _forward(chunk: bytes) -> None:
            nonlocal written
            self._check_deadline()
            written += len(chunk)
            if written > max_bytes:
                raise RemoteFileTooLarge(path)
            write(chunk)

        try:
            self._ftp.retrbinary(f"RETR {path}", _forward, blocksize=_CHUNK_BYTES)
        except (RemoteFileTooLarge, TimeoutError):
            self._abort()
            raise
        except ftplib.error_perm as exc:
            raise RemoteNotFound(path) from exc
        return written

    def upload(self, path: str, source: IO[bytes]) -> None:
        self._ftp.storbinary(f"STOR {path}", source, blocksize=_CHUNK_BYTES)

    def mkdir(self, path: str) -> None:
        self._ftp.mkd(path)

    def rename(self, source: str, target: str) -> None:
        self._ftp.rename(source, target)

    def remove(self, path: str) -> None:
        self._ftp.delete(path)

    def remove_tree(self, path: str) -> None:
        for entry in self.list(path):
            child = f"{path}/{entry.name}"
            if entry.is_dir:
                self.remove_tree(child)
            else:
                self._ftp.delete(child)
        self._ftp.rmd(path)


class FtpRemote:
    """`ConsoleFtp` with each call in a worker thread, one call at a time."""

    def __init__(self, ftp: ConsoleFtp) -> None:
        self._ftp = ftp
        self._lock = asyncio.Lock()

    @classmethod
    async def connect(
        cls,
        host: str,
        port: int,
        socket_timeout: float = FTP_TIMEOUT_SECONDS,
        deadline: float | None = None,
    ) -> FtpRemote:
        try:
            return cls(
                await asyncio.to_thread(
                    ConsoleFtp.connect, host, port, socket_timeout, deadline
                )
            )
        except ftplib.all_errors as exc:
            raise RemoteUnreachable(f"{host} port {port}: {exc}") from exc

    async def _run(self, func: Callable[[], T]) -> T:
        async with self._lock:
            try:
                return await asyncio.to_thread(func)
            except TimeoutError as exc:
                raise RemoteUnreachable("The console stopped answering") from exc

    async def list(self, path: str) -> list[RemoteEntry]:
        return await self._run(lambda: self._ftp.list(path))

    async def stat(self, path: str) -> RemoteEntry | None:
        return await self._run(lambda: self._ftp.stat(path))

    async def download(
        self, path: str, write: Callable[[bytes], object], max_bytes: int
    ) -> int:
        return await self._run(lambda: self._ftp.download(path, write, max_bytes))

    async def upload(self, path: str, source: IO[bytes]) -> None:
        await self._run(lambda: self._ftp.upload(path, source))

    async def mkdir(self, path: str) -> None:
        await self._run(lambda: self._ftp.mkdir(path))

    async def rename(self, source: str, target: str) -> None:
        await self._run(lambda: self._ftp.rename(source, target))

    async def remove(self, path: str) -> None:
        await self._run(lambda: self._ftp.remove(path))

    async def remove_tree(self, path: str) -> None:
        await self._run(lambda: self._ftp.remove_tree(path))

    async def close(self) -> None:
        await self._run(self._ftp.close)


async def is_reachable(host: str, port: int) -> bool:
    """Whether anything accepts a connection at the address."""
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), PROBE_TIMEOUT_SECONDS
        )
    except (OSError, TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return True
