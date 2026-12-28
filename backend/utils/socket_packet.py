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

    max_binary_attachment_count = MAX_ATTACHMENTS

    def decode(self, encoded_packet: Any) -> int:
        try:
            count: int = super().decode(encoded_packet)
        except ValueError as e:
            raise InvalidPacketError(str(e)) from e
        if self.packet_type not in (BINARY_EVENT, BINARY_ACK):
            return count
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
    """A Socket.IO server that disconnects a client that sends an invalid packet, or
    that was told to disconnect while still connecting."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            serializer=BoundedPacket,
            max_http_buffer_size=MAX_SOCKET_MESSAGE_BYTES,
            **kwargs,
        )
        # Connections told to disconnect while their connect handler runs.
        self._closing: set[tuple[str, str]] = set()

    async def disconnect(
        self, sid: str, namespace: str | None = None, ignore_queue: bool = False
    ) -> None:
        namespace = namespace or "/"
        # The base class ignores a socket whose connect handler is still running.
        if self.manager.is_pre_connected(sid, namespace):
            eio_sid = self.manager.eio_sid_from_sid(sid, namespace)
            self._closing.add((eio_sid, namespace))
            return
        await super().disconnect(sid, namespace=namespace, ignore_queue=ignore_queue)

    async def _handle_connect(
        self, eio_sid: str, namespace: str | None, data: Any
    ) -> None:
        connection = (eio_sid, namespace or "/")
        try:
            await super()._handle_connect(eio_sid, namespace, data)
        finally:
            closing = connection in self._closing
            self._closing.discard(connection)
        sid = self.manager.sid_from_eio_sid(*connection)
        if closing and sid:
            await self.disconnect(sid, namespace=namespace)

    async def _handle_eio_message(self, eio_sid: str, data: Any) -> None:
        try:
            await super()._handle_eio_message(eio_sid, data)
        except InvalidPacketError as e:
            log.warning(f"Closing socket {eio_sid}: {e}")
            self._binary_packet.pop(eio_sid, None)
            await self.eio.disconnect(eio_sid)
