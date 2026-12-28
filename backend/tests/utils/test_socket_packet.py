"""What a client may send in one Socket.IO packet."""

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from config import MAX_SOCKET_MESSAGE_BYTES
from handler.socket_handler import netplay_socket_handler, socket_handler
from utils.socket_packet import (
    MAX_ATTACHMENTS,
    BoundedPacket,
    BoundedSocketServer,
    InvalidPacketError,
)


def _slot(number: Any) -> dict[str, Any]:
    return {"_placeholder": True, "num": number}


def _packet(count: int, data: Any) -> BoundedPacket:
    return BoundedPacket(encoded_packet=f"45{count}-{json.dumps(data)}"[1:])


def test_a_message_with_a_binary_state_is_rebuilt():
    packet = _packet(2, ["snapshot", {"state": _slot(0), "extra": [_slot(1)]}])

    assert packet.add_attachment(b"a" * 900_000) is False
    assert packet.add_attachment(b"b") is True
    assert packet.data == ["snapshot", {"state": b"a" * 900_000, "extra": [b"b"]}]


def test_a_message_may_carry_the_most_attachments():
    slots = [_slot(n) for n in range(MAX_ATTACHMENTS)]

    assert _packet(MAX_ATTACHMENTS, ["x", *slots]).attachment_count == MAX_ATTACHMENTS


def test_malformed_data_is_an_invalid_packet():
    with pytest.raises(InvalidPacketError):
        BoundedPacket(encoded_packet="2[")


@pytest.mark.parametrize(
    "count, data",
    [
        (9_999_999, ["x"]),
        (MAX_ATTACHMENTS + 1, ["x", *(_slot(n) for n in range(MAX_ATTACHMENTS + 1))]),
        (1, ["x"]),
        (1, ["x", _slot(0), _slot(0)]),
        (1, ["x", _slot(-1)]),
        (1, ["x", _slot(1)]),
        (1, ["x", _slot("0")]),
        (2, ["x", _slot(0), {"a": [_slot(0)]}]),
    ],
)
def test_attachments_must_be_few_and_used_once_each(count, data):
    with pytest.raises(InvalidPacketError):
        _packet(count, data)


def test_the_attachments_are_bounded_together():
    packet = _packet(2, ["x", _slot(0), _slot(1)])
    packet.add_attachment(b"a" * (MAX_SOCKET_MESSAGE_BYTES - 1))

    with pytest.raises(InvalidPacketError):
        packet.add_attachment(b"bb")


@pytest.mark.parametrize("handler", [socket_handler, netplay_socket_handler])
async def test_a_server_drops_and_disconnects_an_invalid_packet(mocker, handler):
    server = handler.socket_server
    disconnect = mocker.patch.object(server.eio, "disconnect", AsyncMock())
    server._binary_packet["eio-1"] = _packet(1, ["x", _slot(0)])

    await server._handle_eio_message("eio-1", b"a" * (MAX_SOCKET_MESSAGE_BYTES + 1))

    disconnect.assert_awaited_once_with("eio-1")
    assert "eio-1" not in server._binary_packet


async def test_a_second_connect_packet_does_not_save_a_socket_told_to_go(mocker):
    server = BoundedSocketServer(async_mode="asgi")
    mocker.patch.object(server, "_send_packet", AsyncMock())
    told, proceed = asyncio.Event(), asyncio.Event()

    @server.on("connect")
    async def connect(sid: str, environ: dict[str, Any], auth: Any = None) -> None:
        await server.disconnect(sid)
        told.set()
        await proceed.wait()

    server.environ["eio"] = {}
    connecting = asyncio.create_task(server._handle_connect("eio", "/", None))
    await told.wait()
    await server._handle_connect("eio", "/", None)
    assert server.manager.sid_from_eio_sid("eio", "/")
    proceed.set()
    await connecting

    assert server.manager.sid_from_eio_sid("eio", "/") is None
    assert not server._closing
