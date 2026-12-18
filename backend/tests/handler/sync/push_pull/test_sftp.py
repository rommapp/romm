import io
from datetime import datetime, timezone
from types import TracebackType
from typing import Any, Self, cast
from unittest.mock import AsyncMock, MagicMock

import asyncssh
import pytest

from handler.sync.push_pull.remote import (
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteNotFound,
)
from handler.sync.push_pull.sftp import SftpRemote

REGULAR = asyncssh.FILEXFER_TYPE_REGULAR
DIRECTORY = asyncssh.FILEXFER_TYPE_DIRECTORY
SYMLINK = asyncssh.FILEXFER_TYPE_SYMLINK


class _File:
    def __init__(self, sftp: "_FakeSFTP", path: str, data: bytes) -> None:
        self._sftp = sftp
        self._path = path
        self._data = io.BytesIO(data)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> bool:
        self._sftp.files[self._path] = self._data.getvalue()
        return False

    async def read(self, size: int = -1) -> bytes:
        return self._data.read(size)

    async def write(self, data: bytes) -> int:
        return self._data.write(data)


class _FakeSFTP:
    def __init__(self) -> None:
        self.listings: dict[str, list[asyncssh.SFTPName]] = {}
        self.attrs: dict[str, asyncssh.SFTPAttrs] = {}
        self.files: dict[str, bytes] = {}
        self.exited = False

    async def readdir(self, path: str) -> list[asyncssh.SFTPName]:
        if path not in self.listings:
            raise asyncssh.SFTPNoSuchFile(path)
        return self.listings[path]

    async def stat(self, path: str) -> asyncssh.SFTPAttrs:
        if path not in self.attrs:
            raise asyncssh.SFTPNoSuchFile(path)
        return self.attrs[path]

    def open(self, path: str, mode: str, **kwargs: Any) -> _File:
        return _File(self, path, b"" if "w" in mode else self.files[path])

    def exit(self) -> None:
        self.exited = True


def _name(name: str, type_: int, size: int = 0, mtime: int = 0) -> asyncssh.SFTPName:
    return asyncssh.SFTPName(
        name, attrs=asyncssh.SFTPAttrs(type=type_, size=size, mtime=mtime)
    )


@pytest.fixture
def sftp() -> _FakeSFTP:
    return _FakeSFTP()


@pytest.fixture
def conn() -> MagicMock:
    conn = MagicMock()
    conn.wait_closed = AsyncMock()
    return conn


@pytest.fixture
def remote(sftp: _FakeSFTP, conn: MagicMock) -> SftpRemote:
    return SftpRemote(conn, cast(asyncssh.SFTPClient, sftp))


class TestList:
    async def test_lists_files_and_folders_only(
        self, remote: SftpRemote, sftp: _FakeSFTP
    ):
        sftp.listings["/saves"] = [
            _name(".", DIRECTORY),
            _name("..", DIRECTORY),
            _name("zelda.srm", REGULAR, 512, 1_700_000_000),
            _name("PSP", DIRECTORY),
            _name("link", SYMLINK),
        ]

        entries = await remote.list("/saves")

        assert entries == [
            RemoteEntry(
                "zelda.srm",
                False,
                512,
                datetime.fromtimestamp(1_700_000_000, tz=timezone.utc),
            ),
            RemoteEntry("PSP", True, 0, datetime.fromtimestamp(0, tz=timezone.utc)),
        ]

    async def test_a_missing_directory_is_not_found(self, remote: SftpRemote):
        with pytest.raises(RemoteNotFound):
            await remote.list("/missing")


class TestStat:
    async def test_names_the_entry_after_the_path(
        self, remote: SftpRemote, sftp: _FakeSFTP
    ):
        sftp.attrs["/saves/zelda.srm"] = asyncssh.SFTPAttrs(type=REGULAR, size=3)

        entry = await remote.stat("/saves/zelda.srm")

        assert entry == RemoteEntry("zelda.srm", False, 3, None)

    async def test_nothing_there_is_none(self, remote: SftpRemote):
        assert await remote.stat("/saves/missing.srm") is None


class TestTransfers:
    async def test_downloads_in_chunks(self, remote: SftpRemote, sftp: _FakeSFTP):
        sftp.files["/saves/a.srm"] = b"x" * 100_000
        received = io.BytesIO()

        size = await remote.download("/saves/a.srm", received.write, 200_000)

        assert size == 100_000
        assert received.getvalue() == b"x" * 100_000

    async def test_stops_past_the_byte_limit(self, remote: SftpRemote, sftp: _FakeSFTP):
        sftp.files["/saves/a.srm"] = b"x" * 100_000

        with pytest.raises(RemoteFileTooLarge):
            await remote.download("/saves/a.srm", io.BytesIO().write, 1_000)

    async def test_uploads(self, remote: SftpRemote, sftp: _FakeSFTP):
        await remote.upload("/saves/a.srm", io.BytesIO(b"save"))

        assert sftp.files["/saves/a.srm"] == b"save"


async def test_close_ends_the_session_and_the_connection(
    remote: SftpRemote, sftp: _FakeSFTP, conn: MagicMock
):
    await remote.close()

    assert sftp.exited
    conn.close.assert_called_once()
    conn.wait_closed.assert_awaited_once()


async def test_open_closes_the_connection_when_sftp_fails(conn: MagicMock):
    conn.start_sftp_client = AsyncMock(side_effect=asyncssh.ChannelOpenError(1, "no"))

    with pytest.raises(asyncssh.ChannelOpenError):
        await SftpRemote.open(conn)

    conn.close.assert_called_once()
