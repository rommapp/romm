import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any, Final

import socketio

from config import REDIS_URL, ROMM_CORS_ALLOWED_ORIGINS, SESSION_MAX_AGE_SECONDS
from handler.redis_handler import REDIS_CLIENT_OPTIONS, as_text, async_cache
from logger.logger import log
from utils import json_module
from utils.socket_packet import BoundedSocketServer

if TYPE_CHECKING:
    from handler.auth.constants import Scope
    from models.user import User

# Where a socket's own session records the login session that opened it.
LOGIN_SESSION_ID_KEY: Final = "login_session_id"
DEVICES_NAMESPACE: Final = "/devices"
# Gets the live server log.
ADMIN_ROOM: Final = "admin"


def is_allowed_origin(origin: str | None, environ: dict[str, Any]) -> bool:
    """Whether a handshake comes from this instance's own host or a configured origin."""
    # Browsers send the cookie on same-site handshakes from any origin, unchecked by CORS.
    if origin is None:
        return False
    if "*" in ROMM_CORS_ALLOWED_ORIGINS or origin in ROMM_CORS_ALLOWED_ORIGINS:
        return True
    host = environ.get("HTTP_X_FORWARDED_HOST") or environ.get("HTTP_HOST", "")
    scheme = environ.get("HTTP_X_FORWARDED_PROTO") or environ.get("wsgi.url_scheme")
    if not host or not scheme:
        return False
    own = f"{_first(scheme)}://{_first(host)}"
    return origin.lower() == own.lower()


def _first(header: str) -> str:
    """The first value of a header a chain of proxies may have appended to."""
    return header.split(",")[0].strip()


def client_token_sockets_key(token_id: int) -> str:
    return f"device_token_sockets:{token_id}"


def netplay_token_sockets_key(token_id: int) -> str:
    return f"netplay_token_sockets:{token_id}"


def raw_client_token(environ: dict[str, Any], auth: Any) -> str | None:
    """The token from the handshake's auth payload, or else from its bearer header."""
    token = auth.get("token") if isinstance(auth, dict) else None
    if isinstance(token, str):
        return token

    scheme, _, credentials = str(environ.get("HTTP_AUTHORIZATION", "")).partition(" ")
    if scheme.lower() == "bearer" and credentials:
        return credentials.strip()
    return None


def user_room(user_id: int) -> str:
    """The room every socket of the user joins on connect."""
    return f"user:{user_id}"


def device_room(device_id: str) -> str:
    """The ``/devices`` room of one device's sockets."""
    return f"device:{device_id}"


def device_scope_room(room: str, scope: "Scope") -> str:
    """The ``/devices`` room for a user's or a device's events that need ``scope`` over REST."""
    return f"{scope}:{room}"


async def emit_to_rooms(
    emitter: socketio.AsyncServer | socketio.AsyncRedisManager,
    event: str,
    payload: Any,
    rooms: list[str],
    namespace: str | None = None,
) -> None:
    # An empty `to` would broadcast to every socket.
    if rooms:
        await emitter.emit(event, payload, to=rooms, namespace=namespace)


class SocketHandler:
    def __init__(self, path: str, channel: str = "socketio") -> None:
        self.channel = channel
        self.socket_server = BoundedSocketServer(
            cors_allowed_origins=is_allowed_origin,
            async_mode="asgi",
            json=json_module,
            logger=False,
            engineio_logger=False,
            client_manager=socketio.AsyncRedisManager(
                REDIS_URL, channel=channel, redis_options=REDIS_CLIENT_OPTIONS
            ),
            ping_timeout=60,
            ping_interval=25,
            cors_credentials=True,
        )

        self.socket_app = socketio.ASGIApp(self.socket_server, socketio_path=path)

        self._write_manager: socketio.AsyncRedisManager | None = None
        self._write_manager_loop: asyncio.AbstractEventLoop | None = None

    def on[F: Callable[..., Awaitable[object]]](
        self, event: str, namespace: str | None = None
    ) -> Callable[[F], F]:
        """Register a socket event handler without changing its signature."""

        def register(handler: F) -> F:
            self.socket_server.on(event, handler, namespace=namespace)
            return handler

        return register

    def renew_host_id(self) -> None:
        """Give a forked process its own pub/sub host ID."""
        # A manager ignores messages stamped with its own host ID.
        self.socket_server.manager.host_id = uuid.uuid4().hex

    def _login_session_sockets_key(self, session_id: str) -> str:
        # Per channel, since a sid only means something to the server that issued it.
        return f"session_sockets:{self.channel}:{session_id}"

    def write_manager(self) -> socketio.AsyncRedisManager:
        """A publish-only manager on this server's channel, usable from an RQ worker."""
        # A Redis client is bound to the loop that made it, and a worker runs
        # each job in a new loop.
        loop = asyncio.get_running_loop()
        if self._write_manager is None or self._write_manager_loop is not loop:
            # Only a manager attached to a server inherits its JSON encoder.
            self._write_manager = socketio.AsyncRedisManager(
                REDIS_URL,
                channel=self.channel,
                write_only=True,
                json=json_module,
                redis_options=REDIS_CLIENT_OPTIONS,
            )
            self._write_manager_loop = loop
        return self._write_manager

    async def emit_to_user(
        self,
        user_id: int,
        event: str,
        payload: dict[str, Any],
        *,
        scope: "Scope",
        device_id: str | None = None,
    ) -> None:
        """Push an event to one user's open tabs and connected devices, logging a failure.

        Args:
            scope: what a device's token must hold to receive it, as over REST.
            device_id: the only device to receive it; every device of the user when None.
        """
        try:
            manager = self.write_manager()
            devices = (
                user_room(user_id) if device_id is None else device_room(device_id)
            )
            await manager.emit(event, payload, room=user_room(user_id))
            await manager.emit(
                event,
                payload,
                room=device_scope_room(devices, scope),
                namespace=DEVICES_NAMESPACE,
            )
        except Exception:  # noqa: BLE001
            log.warning(f"Failed to push {event} to user {user_id}", exc_info=True)

    async def get_session(
        self, sid: str, namespace: str | None = None
    ) -> dict[str, Any]:
        """The socket's server-side session, empty once the socket is gone."""
        try:
            return await self.socket_server.get_session(sid, namespace=namespace) or {}
        except KeyError:
            return {}

    def client_ip(self, sid: str) -> str:
        """The address a socket connected from."""
        environ = self.socket_server.get_environ(sid) or {}
        client = environ.get("asgi.scope", {}).get("client")
        return str(client[0]) if client else "unknown"

    async def authenticate(self, sid: str, environ: dict[str, Any]) -> "User | None":
        """The enabled user behind a handshake's login session, binding the socket to it."""
        # Deferred: both import the auth middleware, which imports this module.
        from handler.database import db_user_handler
        from utils.auth import get_session_from_environ

        session = await get_session_from_environ(environ)
        username = session.get("sub")
        if session.get("iss") != "romm:auth" or not username:
            return None

        user = db_user_handler.get_user_by_username(username)
        if not user or not user.enabled:
            return None

        # An unbound socket would outlive its login session, so it gets no user.
        session_id = session.get("session_id")
        if not session_id or not await self.bind_to_login_session(sid, session_id):
            return None
        return user

    async def track(
        self, key: str, sid: str, ttl_seconds: int, *, while_exists: str | None = None
    ) -> bool:
        """Add a socket to the set under ``key`` and restart its expiry.

        Returns:
            False when ``while_exists`` names a key that is gone, leaving nothing added
        """
        # One transaction, so a dropped connection cannot leave the set without its TTL.
        async with async_cache.pipeline() as pipe:
            await pipe.sadd(key, sid)
            await pipe.expire(key, ttl_seconds)
            if while_exists:
                await pipe.exists(while_exists)
            results = await pipe.execute()
        if while_exists and not results[-1]:
            await async_cache.srem(key, sid)
            return False
        return True

    async def untrack(self, key: str, sid: str) -> None:
        """Drop a socket from the set under ``key``, logging a failure."""
        try:
            await async_cache.srem(key, sid)
        except Exception:  # noqa: BLE001
            log.warning(f"Failed to forget socket {sid} under {key}", exc_info=True)

    async def close_tracked(self, key: str, namespace: str | None = None) -> None:
        """Disconnect every socket tracked under ``key`` on any worker, logging a failure."""
        try:
            # One transaction, so a socket tracked in between is not dropped from
            # the set without being disconnected.
            async with async_cache.pipeline() as pipe:
                await pipe.smembers(key)
                await pipe.delete(key)
                sids, _ = await pipe.execute()
        except Exception:  # noqa: BLE001
            log.warning(f"Failed to close the sockets under {key}", exc_info=True)
            return
        for sid in sids:
            try:
                # A socket on another worker is disconnected through the broker.
                await self.socket_server.disconnect(as_text(sid), namespace=namespace)
            except Exception:  # noqa: BLE001
                log.warning(f"Failed to close socket {as_text(sid)}", exc_info=True)

    async def bind_to_login_session(self, sid: str, session_id: str) -> bool:
        """Record which login session opened a socket, so revoking it closes the socket.

        Returns:
            False when the session was revoked first, leaving the socket unbound
        """
        # Revocation deletes the session before reading the set, so a session
        # still there after the add means revocation will see this socket.
        if not await self.track(
            self._login_session_sockets_key(session_id),
            sid,
            SESSION_MAX_AGE_SECONDS,
            while_exists=f"session:{session_id}",
        ):
            return False
        async with self.socket_server.session(sid) as session:
            session[LOGIN_SESSION_ID_KEY] = session_id
        return True

    async def unbind_from_login_session(self, sid: str) -> None:
        """Forget a disconnecting socket, logging a failure."""
        try:
            session_id = (await self.get_session(sid)).get(LOGIN_SESSION_ID_KEY)
            if session_id:
                await self.untrack(self._login_session_sockets_key(session_id), sid)
        except Exception:  # noqa: BLE001
            log.warning(f"Failed to unbind socket {sid}", exc_info=True)

    async def user_sids(self, username: str) -> list[str]:
        """The sockets the user's login sessions opened, on any worker."""
        session_ids = await async_cache.smembers(f"user_sessions:{username}")
        keys = [self._login_session_sockets_key(as_text(s)) for s in session_ids]
        if not keys:
            return []
        return [as_text(sid) for sid in await async_cache.sunion(keys)]

    async def set_user_room(self, username: str, room: str, *, joined: bool) -> None:
        """Put the user's open sockets in a room or take them out, on any worker, logging a failure."""
        server = self.socket_server
        try:
            for sid in await self.user_sids(username):
                if joined:
                    await server.enter_room(sid, room)
                else:
                    await server.leave_room(sid, room)
        except Exception:  # noqa: BLE001
            log.warning(f"Failed to update who is in room {room}", exc_info=True)

    async def close_login_sessions(self, session_ids: Iterable[str]) -> None:
        """Disconnect every socket the given login sessions opened, on any worker.

        A socket keeps the rooms its session earned at connect, so a revoked
        session would otherwise go on receiving its user's and the admins' events.
        """
        for session_id in session_ids:
            await self.close_tracked(self._login_session_sockets_key(session_id))


socket_handler = SocketHandler(path="/ws/socket.io")
# Netplay clients may be anonymous guests and name their own rooms, so they must
# not share a channel where `user:{id}` and `admin` rooms are addressed.
netplay_socket_handler = SocketHandler(path="/netplay/socket.io", channel="netplay")


def _renew_host_ids() -> None:
    socket_handler.renew_host_id()
    netplay_socket_handler.renew_host_id()


# Gunicorn preloads the app, so every worker is forked with these managers.
os.register_at_fork(after_in_child=_renew_host_ids)


async def close_login_session_sockets(session_ids: Iterable[str]) -> None:
    """Disconnect the sockets the given login sessions opened, on every server."""
    ids = list(session_ids)
    await asyncio.gather(
        socket_handler.close_login_sessions(ids),
        netplay_socket_handler.close_login_sessions(ids),
    )


async def close_client_token_sockets(
    token_ids: Iterable[int], *, netplay: bool = True
) -> None:
    """Disconnect every device and netplay socket the given client tokens opened, on any worker.

    Args:
        netplay: False to leave netplay sockets open, since they re-check access on every event.
    """
    for token_id in token_ids:
        closes = [
            socket_handler.close_tracked(
                client_token_sockets_key(token_id), DEVICES_NAMESPACE
            )
        ]
        if netplay:
            closes.append(
                netplay_socket_handler.close_tracked(
                    netplay_token_sockets_key(token_id)
                )
            )
        await asyncio.gather(*closes)
