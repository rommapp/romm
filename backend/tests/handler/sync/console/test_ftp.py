import asyncio
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from handler.sync.console.ftp import (
    ConsoleFtp,
    FtpEntry,
    FtpFileTooLarge,
    is_reachable,
)


class TestConsoleFtp:
    def test_lists_entries_from_mlsd(self):
        ftp = MagicMock()
        ftp.mlsd.return_value = iter(
            [
                (".", {"type": "cdir"}),
                ("..", {"type": "pdir"}),
                (
                    "PARAM.SFO",
                    {"type": "file", "size": "2736", "modify": "20261011131218"},
                ),
                ("SUB", {"type": "dir", "sizd": "512", "modify": "garbage"}),
            ]
        )

        entries = ConsoleFtp(ftp).list("/dev_hdd0")

        assert entries == [
            FtpEntry(
                "PARAM.SFO",
                False,
                2736,
                datetime(2026, 10, 11, 13, 12, 18, tzinfo=timezone.utc),
            ),
            FtpEntry("SUB", True, 512, None),
        ]

    def test_read_stops_past_the_limit(self):
        ftp = MagicMock()
        ftp.retrbinary.side_effect = lambda _cmd, callback, blocksize: callback(
            b"x" * 11
        )

        with pytest.raises(FtpFileTooLarge):
            ConsoleFtp(ftp).read("/big", max_bytes=10)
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

        with pytest.raises(FtpFileTooLarge):
            ConsoleFtp(ftp).download("/big", lambda _: None, max_bytes=10)
        ftp.abort.assert_called_once()

    def test_display_name_decodes_utf8_sent_as_raw_bytes(self):
        wire = "Jak™".encode().decode("latin-1")
        assert FtpEntry(wire, False, 0, None).display_name == "Jak™"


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
