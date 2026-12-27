"""What a client may send in one Socket.IO packet."""

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from config import MAX_SOCKET_MESSAGE_BYTES
from handler.socket_handler import netplay_socket_handler, socket_handler
from utils.socket_packet import (
    MAX_ATTACHMENTS,
    BoundedPacket,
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
