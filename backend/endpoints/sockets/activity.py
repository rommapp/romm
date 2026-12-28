"""Socket.IO events for real-time user game activity.

Handles:
- activity:start     - client reports starting a game (emits activity:update)
- activity:heartbeat - client refreshes TTL while playing (emits activity:update)
- activity:stop      - client reports stopping (emits activity:clear)
- disconnect         - safety net: clears any activity registered for the socket

The acting user is never taken from the client payload — it is resolved from
the authenticated socket session (stored on connect, see ``endpoints.sockets``)
so a client cannot broadcast a "now playing" session on behalf of another user.
Only ``rom_id`` / ``device_id`` come from the client.

Events reach the `user:{id}` rooms of the users who can see the ROM.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, TypedDict

from pydantic import BaseModel, TypeAdapter

from endpoints.activity import ActivityDeviceId, DeviceHeartbeatPayload
from handler.activity_handler import ActivityEntry, activity_handler
from handler.auth.permissions import resolve_permissions
from handler.database import db_device_handler, db_rom_handler, db_user_handler
from handler.socket_handler import socket_handler
from logger.logger import log
from utils.socket_payload import parse_payload

if TYPE_CHECKING:
    from models.user import User

# Socket-session key holding the authenticated user id, written by the connect
# handler. Identity for every activity event is derived from this, not payload.
AUTH_USER_SESSION_KEY = "activity_auth_user_id"


# What a browser with no registered device reports itself as.
WEB_DEVICE_ID: Final = "web"


class ActivityStopPayload(BaseModel):
    device_id: ActivityDeviceId | None = None


_REPORT: Final = TypeAdapter(DeviceHeartbeatPayload)
_STOP: Final = TypeAdapter(ActivityStopPayload)


class ActivityEventPayload(TypedDict, total=False):
    rom_id: int
    device_id: str


async def _session(sid: str) -> dict[str, Any]:
    try:
        return await socket_handler.socket_server.get_session(sid) or {}
    except KeyError:
        return {}


async def store_authenticated_user(sid: str, user_id: int) -> None:
    """Record the authenticated user for a socket so activity events trust it.

    Called from the connect handler once the session has been resolved. Without
    this, activity events have no identity to act on and are ignored.
    """
    existing = await _session(sid)
    existing[AUTH_USER_SESSION_KEY] = user_id
    await socket_handler.socket_server.save_session(sid, existing)


async def _authenticated_user_id(sid: str) -> int | None:
    """Return the user id resolved at connect time, or ``None`` if unauthenticated."""
    user_id = (await _session(sid)).get(AUTH_USER_SESSION_KEY)
    return int(user_id) if user_id is not None else None


async def get_authenticated_user(sid: str) -> User | None:
    """Return the ``User`` resolved for this socket at connect time, or ``None``
    when there is none or the account is disabled.

    Identity comes from the server-resolved session stored on connect, never
    from the client, so socket event handlers can enforce authorization.
    """
    user_id = await _authenticated_user_id(sid)
    if user_id is None:
        return None
    user = db_user_handler.get_user(user_id)
    return user if user and user.enabled else None


async def _store_session(sid: str, user_id: int, device_id: str) -> None:
    """Remember the user/device associated with a socket for disconnect cleanup."""
    existing = await _session(sid)
    existing["activity_user_id"] = user_id
    existing["activity_device_id"] = device_id
    await socket_handler.socket_server.save_session(sid, existing)


async def _build_entry(
    sid: str, data: object, *, preserve_started_at: bool
) -> ActivityEntry | None:
    """The entry an event reports, or None when it is malformed or not the user's to report."""
    payload = parse_payload(_REPORT, data)
    user = await get_authenticated_user(sid)
    if payload is None or user is None:
        log.debug("activity event ignored (unauthenticated or invalid)")
        return None

    # Only the user's own devices, so each user holds a bounded number of sessions.
    if payload.device_id != WEB_DEVICE_ID and not db_device_handler.get_device(
        device_id=payload.device_id, user_id=user.id
    ):
        return None

    rom = db_rom_handler.get_rom_visibility(payload.rom_id)
    if rom is None or not resolve_permissions(user).can_see_rom(rom):
        return None

    return await activity_handler.build_entry(
        user_id=user.id,
        device_id=payload.device_id,
        rom_id=payload.rom_id,
        preserve_started_at=preserve_started_at,
    )


async def _report(sid: str, data: object, *, preserve_started_at: bool) -> None:
    entry = await _build_entry(sid, data, preserve_started_at=preserve_started_at)
    if entry is None:
        return
    await _store_session(sid, entry["user_id"], entry["device_id"])
    await activity_handler.publish_active(entry)


@socket_handler.on("activity:start")
async def activity_start(sid: str, data: ActivityEventPayload) -> None:
    await _report(sid, data, preserve_started_at=False)


@socket_handler.on("activity:heartbeat")
async def activity_heartbeat(sid: str, data: ActivityEventPayload) -> None:
    await _report(sid, data, preserve_started_at=True)


@socket_handler.on("activity:stop")
async def activity_stop(sid: str, data: ActivityEventPayload | None = None) -> None:
    user_id = await _authenticated_user_id(sid)

    device_id: str | None = None
    if data:
        payload = parse_payload(_STOP, data)
        device_id = payload.device_id if payload else None

    # Fall back to the device stored at start time if the payload omits it.
    if not device_id:
        device_id = (await _session(sid)).get("activity_device_id")

    if user_id is None or not device_id:
        return

    await activity_handler.publish_clear(int(user_id), device_id)


async def activity_on_disconnect(sid: str) -> None:
    """Safety net: clear any activity tied to a disconnecting socket.

    Called from the server's one ``disconnect`` handler, in ``endpoints.sockets.logs``.
    """
    session = await _session(sid)
    user_id = session.get("activity_user_id")
    device_id = session.get("activity_device_id")
    if user_id is None or not device_id:
        return

    await activity_handler.publish_clear(int(user_id), device_id)
