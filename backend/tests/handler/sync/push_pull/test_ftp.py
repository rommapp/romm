import asyncio
import contextlib
import ftplib
import threading
import time
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from handler.sync.push_pull import ftp as ftp_module
from handler.sync.push_pull.ftp import (
    ConsoleFtp,
    FtpRemote,
    display_name,
    is_reachable,
)
from handler.sync.push_pull.remote import (
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteNotFound,
    RemoteUnreachable,
)


def serve_listing(ftp: MagicMock, lines: list[str]) -> None:
    """Make the mocked server answer MLSD with these lines."""

    def send(_cmd: str, callback: Callable[[str], object]) -> None:
        for line in lines:
            callback(line)

    ftp.retrlines.side_effect = send


class TestConsoleFtp:
    def test_lists_entries_from_mlsd(self):
        ftp = MagicMock()
        serve_listing(
            ftp,
            [
                "type=cdir; .",
                "type=pdir; ..",
                "type=file;size=2736;modify=20261011131218; PARAM.SFO",
                "type=dir;sizd=512;modify=garbage; SUB",
            ],
        )

        entries = ConsoleFtp(ftp).list("/dev_hdd0")

        assert entries == [
            RemoteEntry(
                "PARAM.SFO",
                False,
                2736,
                datetime(2026, 10, 11, 13, 12, 18, tzinfo=timezone.utc),
            ),
            RemoteEntry("SUB", True, 512, None),
        ]

    def test_a_missing_directory_is_not_found(self):
        ftp = MagicMock()
        ftp.retrlines.side_effect = ftplib.error_perm("550 not found")

        with pytest.raises(RemoteNotFound):
            ConsoleFtp(ftp).list("/missing")

    def test_stat_finds_the_entry_in_its_parent(self):
        ftp = MagicMock()
        serve_listing(ftp, ["type=dir; SAVE"])

        assert ConsoleFtp(ftp).stat("/savedata/SAVE") == RemoteEntry(
            "SAVE", True, 0, None
        )
        assert ftp.retrlines.call_args.args[0] == "MLSD /savedata"

    def test_stops_a_listing_past_the_entry_cap(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(ftp_module, "MAX_LIST_ENTRIES", 2)
        ftp = MagicMock()
        serve_listing(ftp, [f"type=dir; SAVE{i}" for i in range(3)])

        with pytest.raises(RemoteFileTooLarge):
            ConsoleFtp(ftp).list("/savedata")
        ftp.abort.assert_called_once()

    def test_stops_a_listing_past_the_deadline(self):
        ftp = MagicMock()
        serve_listing(ftp, ["type=dir; SAVE"])

        with pytest.raises(TimeoutError):
            ConsoleFtp(ftp, deadline=time.monotonic() - 1).list("/savedata")
        ftp.abort.assert_called_once()

    def test_stops_a_download_past_the_deadline(self):
        ftp = MagicMock()
        ftp.retrbinary.side_effect = lambda _cmd, callback, blocksize: callback(b"x")

        with pytest.raises(TimeoutError):
            ConsoleFtp(ftp, deadline=time.monotonic() - 1).download(
                "/save", lambda _: None, max_bytes=10
            )
        ftp.abort.assert_called_once()

    def test_download_streams_each_chunk(self):
        ftp = MagicMock()

        def send(_cmd, callback, blocksize):
            callback(b"ab")
            callback(b"cd")

        ftp.retrbinary.side_effect = send
        chunks: list[bytes] = []

        assert ConsoleFtp(ftp).download("/save", chunks.append, max_bytes=4) == 4
        assert chunks == [b"ab", b"cd"]

    def test_download_stops_past_the_limit(self):
        ftp = MagicMock()
        ftp.retrbinary.side_effect = lambda _cmd, callback, blocksize: callback(
            b"x" * 11
        )

        with pytest.raises(RemoteFileTooLarge):
            ConsoleFtp(ftp).download("/big", lambda _: None, max_bytes=10)
        ftp.abort.assert_called_once()

    def test_display_name_decodes_utf8_sent_as_raw_bytes(self):
        assert display_name("Jak™".encode().decode("latin-1")) == "Jak™"


async def test_a_console_that_does_not_answer_is_unreachable():
    with patch.object(
        ConsoleFtp, "connect", side_effect=ConnectionRefusedError()
    ), pytest.raises(RemoteUnreachable):
        await FtpRemote.connect("192.168.1.115", 21)


# At one every 20 ms, eight seconds: longer than the tests wait, but not forever.
_TRICKLE_BYTES = 400


async def _serve_ftp(
    data_lines: AsyncIterator[bytes] | None,
) -> tuple[asyncio.Server, int]:
    """An FTP server that answers MLSD with these lines, or sends a login banner a byte at a time."""

    async def session(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        with contextlib.suppress(ConnectionError):
            if data_lines is None:
                for _ in range(_TRICKLE_BYTES):
                    writer.write(b"2")
                    await writer.drain()
                    await asyncio.sleep(0.02)
                writer.close()
                return
            listener: asyncio.Server | None = None
            connected: asyncio.Queue[asyncio.StreamWriter] = asyncio.Queue()
            writer.write(b"220 ready\r\n")
            while command := (await reader.readline()).decode().strip():
                verb = command.split()[0]
                if verb == "EPSV":
                    listener = await asyncio.start_server(
                        lambda _reader, data: connected.put_nowait(data), "127.0.0.1", 0
                    )
                    port = listener.sockets[0].getsockname()[1]
                    writer.write(f"229 ok (|||{port}|)\r\n".encode())
                elif verb == "PASV":
                    listener = await asyncio.start_server(
                        lambda _reader, data: connected.put_nowait(data), "127.0.0.1", 0
                    )
                    port = listener.sockets[0].getsockname()[1]
                    writer.write(
                        f"227 ok (127,0,0,1,{port >> 8},{port & 255})\r\n".encode()
                    )
                elif verb == "MLSD":
                    writer.write(b"150 listing\r\n")
                    data = await connected.get()
                    async for line in data_lines:
                        data.write(line)
                        await data.drain()
                    data.close()
                    writer.write(b"226 done\r\n")
                else:
                    writer.write(b"230 ok\r\n" if verb == "USER" else b"200 ok\r\n")
                await writer.drain()
        writer.close()

    server = await asyncio.start_server(session, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def _one_byte_now_and_then() -> AsyncIterator[bytes]:
    for _ in range(_TRICKLE_BYTES):
        yield b"x"
        await asyncio.sleep(0.02)


def _live_timers() -> list[threading.Timer]:
    return [t for t in threading.enumerate() if isinstance(t, threading.Timer)]


class TestDeadline:
    """A server that keeps sending a little never trips the socket timeout."""

    async def test_ends_a_login_that_never_finishes(self):
        server, port = await _serve_ftp(None)
        async with server, asyncio.timeout(5):
            with pytest.raises(RemoteUnreachable):
                await FtpRemote.connect(
                    "127.0.0.1", port, deadline=time.monotonic() + 0.3
                )

    async def test_ends_a_listing_that_never_finishes_a_line(self):
        server, port = await _serve_ftp(_one_byte_now_and_then())
        async with server, asyncio.timeout(5):
            remote = await FtpRemote.connect(
                "127.0.0.1", port, deadline=time.monotonic() + 0.5
            )
            try:
                with pytest.raises(ftplib.all_errors + (RemoteUnreachable,)):
                    await remote.list("/savedata")
            finally:
                await remote.close()

    async def test_leaves_a_session_that_ends_in_time_alone(self):
        async def listing() -> AsyncIterator[bytes]:
            yield b"type=dir; SAVE\r\n"

        earlier = set(_live_timers())
        server, port = await _serve_ftp(listing())
        async with server, asyncio.timeout(5):
            remote = await FtpRemote.connect(
                "127.0.0.1", port, deadline=time.monotonic() + 60
            )
            assert [entry.name for entry in await remote.list("/savedata")] == ["SAVE"]
            [timer] = set(_live_timers()) - earlier
            await remote.close()

        # A cancelled timer's thread still needs a moment to end.
        await asyncio.to_thread(timer.join, 5)
        assert not timer.is_alive()


async def test_a_console_that_stops_answering_is_unreachable():
    ftp = MagicMock()
    ftp.sendcmd.side_effect = TimeoutError()

    with pytest.raises(RemoteUnreachable):
        await FtpRemote(ConsoleFtp(ftp)).list("/savedata")


class TestIsReachable:
    async def test_a_listening_port_is_reachable(self):
        server = await asyncio.start_server(
            lambda reader, writer: writer.close(), "127.0.0.1", 0
        )
        port = server.sockets[0].getsockname()[1]
        try:
            assert await is_reachable("127.0.0.1", port)
        finally:
            server.close()
            await server.wait_closed()

    async def test_a_closed_port_is_unreachable(self):
        server = await asyncio.start_server(
            lambda reader, writer: writer.close(), "127.0.0.1", 0
        )
        port = server.sockets[0].getsockname()[1]
        server.close()
        await server.wait_closed()

        assert not await is_reachable("127.0.0.1", port)
