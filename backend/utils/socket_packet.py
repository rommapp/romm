"""Bounds on the Socket.IO packets a client may send."""

from typing import Any, Final

import socketio
from socketio.packet import BINARY_ACK, BINARY_EVENT, Packet

from config import MAX_SOCKET_MESSAGE_BYTES
from logger.logger import log

MAX_ATTACHMENTS: Final = 16


class InvalidPacketError(ValueError):
    """A packet no Socket.IO client library would send."""


def _placeholder_numbers(data: Any) -> list[Any]:
    """The attachment numbers named anywhere in a decoded packet."""
    numbers: list[Any] = []
    pending = [data]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            if item.get("_placeholder") and "num" in item:
                numbers.append(item["num"])
            else:
                pending.extend(item.values())
    return numbers


class BoundedPacket(Packet):  # type: ignore[misc]
    """A packet whose attachments are few, bounded in total and each used once."""

    def decode(self, encoded_packet: Any) -> int:
        count = super().decode(encoded_packet) or 0
        if self.packet_type not in (BINARY_EVENT, BINARY_ACK):
            return count
        if count > MAX_ATTACHMENTS:
            raise InvalidPacketError(f"{count} attachments announced")
        # A number used twice would be sent on as that many copies.
        numbers = _placeholder_numbers(self.data)
        if any(type(n) is not int for n in numbers) or sorted(numbers) != list(
            range(count)
        ):
            raise InvalidPacketError("placeholders do not match the attachments")
        return count

    def add_attachment(self, attachment: Any) -> bool:
        if not isinstance(attachment, bytes):
            raise InvalidPacketError("an attachment is not binary")
        # Held until the last one arrives, so the total counts, not each frame.
        held = sum(len(a) for a in self.attachments)
        if held + len(attachment) > MAX_SOCKET_MESSAGE_BYTES:
            raise InvalidPacketError("attachments too large")
        return bool(super().add_attachment(attachment))


class BoundedSocketServer(socketio.AsyncServer):  # type: ignore[misc]
    """A Socket.IO server that disconnects a client sending an invalid packet."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            serializer=BoundedPacket,
            max_http_buffer_size=MAX_SOCKET_MESSAGE_BYTES,
            **kwargs,
        )

    async def _handle_eio_message(self, eio_sid: str, data: Any) -> None:
        try:
            await super()._handle_eio_message(eio_sid, data)
        except InvalidPacketError as e:
            log.warning(f"Closing socket {eio_sid}: {e}")
            self._binary_packet.pop(eio_sid, None)
            await self.eio.disconnect(eio_sid)
