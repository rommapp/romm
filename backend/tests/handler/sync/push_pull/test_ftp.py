import asyncio
import ftplib
import time
from collections.abc import Callable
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
