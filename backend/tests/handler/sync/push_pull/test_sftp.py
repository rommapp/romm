import asyncio
import io
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import asyncssh
import pytest

from handler.sync.push_pull import sftp as sftp_module
from handler.sync.push_pull.remote import (
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteNotFound,
    RemoteUnreachable,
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

    async def close(self) -> None:
        self._sftp.files[self._path] = self._data.getvalue()

    async def read(self, size: int = -1) -> bytes:
        return self._data.read(size)

    async def write(self, data: bytes) -> int:
        return self._data.write(data)


class _FakeSFTP:
    def __init__(self) -> None:
        self.listings: dict[str, list[asyncssh.SFTPName[str]]] = {}
        self.attrs: dict[str, asyncssh.SFTPAttrs] = {}
        self.files: dict[str, bytes] = {}
        self.removed: list[str] = []
        self.exited = False

    async def scandir(self, path: str) -> AsyncIterator[asyncssh.SFTPName[str]]:
        if path not in self.listings:
            raise asyncssh.SFTPNoSuchFile(path)
        for name in self.listings[path]:
            yield name

    async def remove(self, path: str) -> None:
        self.removed.append(path)

    async def rmdir(self, path: str) -> None:
        self.removed.append(path)

    async def stat(self, path: str) -> asyncssh.SFTPAttrs:
        if path not in self.attrs:
            raise asyncssh.SFTPNoSuchFile(path)
        return self.attrs[path]

    async def open(self, path: str, mode: str, **kwargs: Any) -> _File:
        return _File(self, path, b"" if "w" in mode else self.files[path])

    def exit(self) -> None:
        self.exited = True


def _name(
    name: str, type_: int, size: int = 0, mtime: int = 0
) -> asyncssh.SFTPName[str]:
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

    async def test_stops_a_listing_past_the_entry_cap(
        self,
        remote: SftpRemote,
        sftp: _FakeSFTP,
        monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.setattr(sftp_module, "MAX_LIST_ENTRIES", 2)
        sftp.listings["/saves"] = [_name(f"{i}.srm", REGULAR) for i in range(3)]

        with pytest.raises(RemoteFileTooLarge):
            await remote.list("/saves")


async def test_remove_tree_removes_links_without_entering_them(
    remote: SftpRemote, sftp: _FakeSFTP
):
    sftp.listings["/saves/PSP"] = [
        _name(".", DIRECTORY),
        _name("..", DIRECTORY),
        _name("link", SYMLINK),
        _name("DATA", DIRECTORY),
    ]
    sftp.listings["/saves/PSP/DATA"] = [_name("a.bin", REGULAR)]

    await remote.remove_tree("/saves/PSP")

    assert sftp.removed == [
        "/saves/PSP/link",
        "/saves/PSP/DATA/a.bin",
        "/saves/PSP/DATA",
        "/saves/PSP",
    ]


@pytest.mark.parametrize("type_", [REGULAR, DIRECTORY])
async def test_remove_tree_refuses_a_name_that_leaves_the_folder(
    remote: SftpRemote, sftp: _FakeSFTP, type_: int
):
    sftp.listings["/saves/PSP"] = [_name("../GBA", type_)]
    sftp.listings["/saves/PSP/../GBA"] = [_name("a.srm", REGULAR)]

    with pytest.raises(ValueError, match="lists the name"):
        await remote.remove_tree("/saves/PSP")

    assert sftp.removed == []


@pytest.mark.parametrize(
    "use",
    [
        lambda remote: remote.list("/saves"),
        lambda remote: remote.stat("/saves/a.srm"),
        lambda remote: remote.download("/saves/a.srm", io.BytesIO().write, 10),
        lambda remote: remote.upload("/saves/a.srm", io.BytesIO(b"save")),
        lambda remote: remote.mkdir("/saves/PSP"),
        lambda remote: remote.rename("/saves/a.srm", "/saves/b.srm"),
        lambda remote: remote.remove("/saves/a.srm"),
        lambda remote: remote.remove_tree("/saves/PSP"),
    ],
    ids=["list", "stat", "download", "upload", "mkdir", "rename", "remove", "tree"],
)
async def test_a_device_that_stops_answering_is_unreachable(
    conn: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    use: Callable[[SftpRemote], Awaitable[object]],
):
    gone = asyncio.Event()

    async def never_answers() -> None:
        try:
            await gone.wait()
        finally:
            # asyncssh closes a handle on its way out, which takes an answer as well.
            await gone.wait()

    class _Silent:
        def scandir(self, _path: str) -> AsyncIterator[asyncssh.SFTPName[str]]:
            async def never() -> AsyncIterator[asyncssh.SFTPName[str]]:
                await never_answers()
                yield _name("a.srm", REGULAR)

            return never()

        def __getattr__(self, _name: str) -> Callable[..., Awaitable[object]]:
            async def never(*_args: object, **_kwargs: object) -> None:
                await never_answers()

            return never

    monkeypatch.setattr(sftp_module, "SFTP_TIMEOUT_SECONDS", 0.01)
    remote = SftpRemote(conn, cast(asyncssh.SFTPClient, _Silent()))

    async with asyncio.timeout(5):
        with pytest.raises(RemoteUnreachable):
            await use(remote)
    gone.set()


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


async def test_close_drops_a_connection_that_does_not_end(
    remote: SftpRemote, conn: MagicMock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(sftp_module, "SFTP_TIMEOUT_SECONDS", 0.01)
    conn.wait_closed = asyncio.Event().wait

    await remote.close()

    conn.abort.assert_called_once()
