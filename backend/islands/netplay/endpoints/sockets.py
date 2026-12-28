"""Netplay rooms over Socket.IO, gated on the ROM being played.

A guest may bypass that gate with the owner's room password.
"""

from __future__ import annotations

import secrets
from collections.abc import Collection
from datetime import datetime, timezone
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    NamedTuple,
    NotRequired,
    TypedDict,
)

from pydantic import TypeAdapter

from config import SESSION_MAX_AGE_SECONDS
from handler.auth.constants import CLIENT_TOKEN_PREFIX, Scope
from handler.auth.hybrid_auth import resolve_client_token, resolve_client_token_id
from handler.auth.permissions import resolve_permissions
from handler.database import (
    db_client_token_handler,
    db_device_handler,
    db_rom_handler,
    db_user_handler,
)
from handler.socket_handler import (
    netplay_socket_handler,
    netplay_token_sockets_key,
    raw_client_token,
)
from islands.netplay.endpoints.rooms import DEFAULT_MAX_PLAYERS
from islands.netplay.room_store import NetplayPlayerInfo, NetplayRoom, netplay_handler
from logger.logger import log
from models.permission import PermAction, PermEntity
from utils.background_tasks import fire_and_forget
from utils.datetime import to_utc
from utils.rate_limit import count_in_window
from utils.socket_payload import SocketText, parse_payload

if TYPE_CHECKING:
    from models.user import User

# Session keys. The connect-time identity and the room membership share one
# server-side session dict, so every read goes through these names.
AUTH_USER_SESSION_KEY = "netplay_auth_user_id"
CLIENT_TOKEN_ID_SESSION_KEY: Final = "netplay_client_token_id"
CLIENT_TOKEN_HASH_SESSION_KEY: Final = "netplay_client_token_hash"
ROOM_SESSION_KEY = "session_id"
PLAYER_SESSION_KEY = "player_id"
TOKEN_TRACKING_REFRESH_SECONDS: Final = 60


MAX_PLAYERS: Final = 16
INVALID_ROOM_DATA: Final = "Invalid data"
# Attempts per room and address. The short window lets a guest who mistyped retry.
PASSWORD_ATTEMPT_LIMIT: Final = 20
PASSWORD_ATTEMPT_WINDOW_SECONDS: Final = 60


class RoomDataExtra(TypedDict):
    sessionid: NotRequired[SocketText | None]
    userid: NotRequired[SocketText | None]
    playerId: NotRequired[SocketText | None]
    room_name: NotRequired[SocketText | None]
    game_id: NotRequired[SocketText | None]
    domain: NotRequired[SocketText | None]
    player_name: NotRequired[SocketText | None]


class RoomData(TypedDict):
    extra: RoomDataExtra
    maxPlayers: NotRequired[Any]
    password: NotRequired[SocketText | None]


class WebRTCSignalData(TypedDict, total=False):
    target: SocketText
    candidate: Any
    offer: Any
    answer: Any
    requestRenegotiate: Any


_ROOM_DATA: Final = TypeAdapter(RoomData)
_SIGNAL_DATA: Final = TypeAdapter(WebRTCSignalData)


class RomAccess(NamedTuple):
    user_id: int
    rom_id: int


async def _save_session(sid: str, values: dict[str, Any]) -> None:
    session = await netplay_socket_handler.get_session(sid)
    session.update(values)
    await netplay_socket_handler.socket_server.save_session(sid, session)


async def _authenticated_identity(sid: str) -> tuple[User, set[str]] | None:
    """The connect-time user and its credential's scopes, reloaded per call so a disable, expiry or scope change lands without a reconnect."""
    session = await netplay_socket_handler.get_session(sid)
    token_id = session.get(CLIENT_TOKEN_ID_SESSION_KEY)
    if token_id is not None:
        identity = resolve_client_token_id(int(token_id))
        # Regenerating a token keeps its id, so the secret this socket sent is compared too.
        if identity is None or identity.token.hashed_token != session.get(
            CLIENT_TOKEN_HASH_SESSION_KEY
        ):
            return None
        return identity.user, set(identity.scopes)

    user_id = session.get(AUTH_USER_SESSION_KEY)
    if user_id is None:
        return None

    user = db_user_handler.get_user(int(user_id))
    if not user or not user.enabled:
        return None
    return user, {str(scope) for scope in user.oauth_scopes}


async def _rom_access(
    sid: str, game_id: Any, *actions: PermAction, owned: bool
) -> RomAccess | None:
    """The socket's user and the ROM, or None if they may not play it in the browser.

    Args:
        actions: the emulation grants needed besides the ROM gate.
        owned: whether the room is the user's own, where an "own items only" grant counts.
    """
    authenticated = await _authenticated_identity(sid)
    if authenticated is None:
        return None
    user, scopes = authenticated
    rom_id = _playable_rom_id(user, scopes, game_id, *actions, owned=owned)
    return None if rom_id is None else RomAccess(user.id, rom_id)


def _playable_rom_id(
    user: User, scopes: set[str], game_id: Any, *actions: PermAction, owned: bool
) -> int | None:
    """The ROM id, or None if the user may not play it in the browser."""
    if Scope.ROMS_READ not in scopes:
        return None

    perms = resolve_permissions(user)
    if not all(perms.allows(PermEntity.EMULATION, a, owned=owned) for a in actions):
        return None

    try:
        rom_id = int(game_id)
    except TypeError, ValueError:
        return None

    rom = db_rom_handler.get_rom_visibility(rom_id)
    if rom is None or not perms.can_see_rom(rom):
        return None
    return rom.id


def _room_password(data: RoomData) -> str | None:
    """The room password, which EmulatorJS sends beside ``extra`` rather than in it."""
    return data.get("password") or None


def _password_matches(expected: str, supplied: str | None) -> bool:
    return supplied is not None and secrets.compare_digest(
        expected.encode(), supplied.encode()
    )


def _password_attempts_exhausted(sid: str, session_id: str) -> bool:
    """Count one password attempt, and say whether it is one too many."""
    ip = netplay_socket_handler.client_ip(sid)
    count = count_in_window(
        f"netplay-password-rate:{session_id}:{ip}", PASSWORD_ATTEMPT_WINDOW_SECONDS
    )
    return count > PASSWORD_ATTEMPT_LIMIT


def _socket_room(session_id: str) -> str:
    """Prefixed, so a client-chosen room id cannot name another socket's own room."""
    return f"netplay-room:{session_id}"


@netplay_socket_handler.on("connect")
async def connect(sid: str, environ: dict[str, Any], auth: Any = None) -> None:
    """Accept every socket, since guests join by password, and store its session or client token user."""
    try:
        user = await netplay_socket_handler.authenticate(sid, environ)
        if user is not None:
            await _save_session(sid, {AUTH_USER_SESSION_KEY: user.id})
            return

        raw_token = raw_client_token(environ, auth)
        if raw_token and raw_token.startswith(CLIENT_TOKEN_PREFIX):
            await _bind_client_token(sid, raw_token)
    except Exception:  # noqa: BLE001 - never let auth resolution refuse a socket
        log.exception("Failed to resolve user on netplay connect")


async def _keep_token_tracked(
    sid: str, token_id: int, expires_at: datetime | None
) -> None:
    """Refresh the socket's tracking while connected, closing it once its token expires."""
    server = netplay_socket_handler.socket_server
    while True:
        await server.sleep(TOKEN_TRACKING_REFRESH_SECONDS)
        if not server.manager.is_connected(sid, "/"):
            return
        if expires_at and expires_at <= datetime.now(timezone.utc):
            await server.disconnect(sid)
            return
        try:
            await netplay_socket_handler.track(
                netplay_token_sockets_key(token_id), sid, SESSION_MAX_AGE_SECONDS
            )
        except Exception:  # noqa: BLE001
            log.warning(
                f"Failed to refresh the tracking of netplay socket {sid}",
                exc_info=True,
            )


async def _bind_client_token(sid: str, raw_token: str) -> None:
    """Store a live client token's id, tracking the socket so revoking the token closes it."""
    identity = resolve_client_token(raw_token)
    if identity is None:
        return

    token_id = identity.token.id
    tracking_key = netplay_token_sockets_key(token_id)
    await netplay_socket_handler.track(tracking_key, sid, SESSION_MAX_AGE_SECONDS)
    # A revocation that ran before the socket was tracked found nothing to close.
    refreshed = resolve_client_token(raw_token)
    if refreshed is None or refreshed.token.id != token_id:
        await netplay_socket_handler.untrack(tracking_key, sid)
        return

    db_client_token_handler.update_last_used(token_id)
    if refreshed.token.device_id:
        db_device_handler.update_last_seen_debounced(refreshed.token.device_id)
    await _save_session(
        sid,
        {
            CLIENT_TOKEN_ID_SESSION_KEY: token_id,
            CLIENT_TOKEN_HASH_SESSION_KEY: refreshed.token.hashed_token,
        },
    )
    expires_at = refreshed.token.expires_at
    fire_and_forget(
        _keep_token_tracked(sid, token_id, to_utc(expires_at) if expires_at else None)
    )


def _player_info(
    sid: str, extra_data: RoomDataExtra, player_id: str
) -> NetplayPlayerInfo:
    return NetplayPlayerInfo(
        socketId=sid,
        player_name=str(extra_data.get("player_name") or f"Player {player_id}"),
        userid=extra_data.get("userid"),
        playerId=extra_data.get("playerId"),
    )


async def _enter_room(
    sid: str, session_id: str, player_id: str, room: NetplayRoom
) -> None:
    await netplay_socket_handler.socket_server.enter_room(sid, _socket_room(session_id))
    await _save_session(
        sid, {ROOM_SESSION_KEY: session_id, PLAYER_SESSION_KEY: player_id}
    )
    await netplay_socket_handler.socket_server.emit(
        "users-updated", room["players"], room=_socket_room(session_id)
    )


@netplay_socket_handler.on("open-room")
async def open_room(sid: str, data: RoomData) -> str | None:
    parsed = parse_payload(_ROOM_DATA, data)
    if parsed is None:
        return INVALID_ROOM_DATA
    data = parsed
    extra_data = data["extra"]

    session_id = extra_data.get("sessionid")
    player_id = extra_data.get("userid") or extra_data.get("playerId")

    if not session_id or not player_id:
        return "Invalid data: sessionId and playerId required"

    access = await _rom_access(
        sid, extra_data.get("game_id"), PermAction.READ, PermAction.WRITE, owned=True
    )
    if access is None:
        log.warning("Netplay room creation rejected: not authorized for this rom")
        return "Not authorized to open a room for this game"

    await leave_room(sid)

    # A malformed value would break the room listing for everyone on this ROM.
    max_players = data.get("maxPlayers")
    if not isinstance(max_players, int) or max_players < 1:
        max_players = DEFAULT_MAX_PLAYERS
    max_players = min(max_players, MAX_PLAYERS)

    new_room = NetplayRoom(
        owner=sid,
        players={player_id: _player_info(sid, extra_data, player_id)},
        peers=[],
        room_name=str(extra_data.get("room_name") or f"Room {session_id}"),
        game_id=str(access.rom_id),
        domain=extra_data.get("domain", None),
        password=_room_password(data),
        max_players=max_players,
        accounts={sid: access.user_id},
        opened_by=sid,
    )
    async with netplay_handler.lock(session_id):
        if await netplay_handler.get(session_id):
            return "Room already exists"
        await netplay_handler.set(session_id, new_room)
        # A change that listed the rooms before this one was stored didn't check it.
        if (
            await _rom_access(
                sid, access.rom_id, PermAction.READ, PermAction.WRITE, owned=True
            )
            is None
        ):
            await netplay_handler.delete([session_id])
            return "Not authorized to open a room for this game"
        await _enter_room(sid, session_id, player_id, new_room)
    return None


@netplay_socket_handler.on("join-room")
async def join_room(
    sid: str, data: RoomData
) -> str | tuple[None, dict[str, NetplayPlayerInfo]]:
    parsed = parse_payload(_ROOM_DATA, data)
    if parsed is None:
        return INVALID_ROOM_DATA
    data = parsed
    extra_data = data["extra"]

    session_id = extra_data.get("sessionid")
    player_id = extra_data.get("userid") or extra_data.get("playerId")

    if not session_id or not player_id:
        return "Invalid data: sessionId and playerId required"

    # Before the lookup, so rejoining the current room reads it without this socket.
    await leave_room(sid)

    async with netplay_handler.lock(session_id):
        current_room = await netplay_handler.get(session_id)
        if not current_room:
            return "Room not found"

        # A password room admits whoever has the password, any other needs the ROM
        # and a full emulation read, as the room is someone else's.
        if current_room["password"]:
            password = _room_password(data)
            if password and _password_attempts_exhausted(sid, session_id):
                return "Too many password attempts, try again in a minute"
            if not _password_matches(current_room["password"], password):
                return "Incorrect password"
        else:
            access = await _rom_access(
                sid, current_room["game_id"], PermAction.READ, owned=False
            )
            if access is None:
                log.warning("Netplay join rejected: not authorized for this rom")
                return "Not authorized to join this room"
            current_room.setdefault("accounts", {})[sid] = access.user_id

        if player_id in current_room["players"]:
            return "Player already in room"

        if len(current_room["players"]) >= current_room["max_players"]:
            return "Room is full"

        current_room["players"][player_id] = _player_info(sid, extra_data, player_id)
        await netplay_handler.set(session_id, current_room)
        await _enter_room(sid, session_id, player_id, current_room)

    return None, current_room["players"]


async def close_unplayable_rooms(
    user_ids: Collection[int] | None = None, *, rom_ids: Collection[int] | None = None
) -> None:
    """Disconnect sockets from rooms whose ROM their user may no longer play.

    Relayed events carry no access check, so a change of access is applied here.

    Args:
        user_ids: Only these users' sockets, when given.
        rom_ids: Only the rooms on these ROMs, when given.
    """
    game_ids = None if rom_ids is None else {str(rom_id) for rom_id in rom_ids}
    try:
        session_ids = [
            session_id
            for session_id, room in (await netplay_handler.get_all()).items()
            if game_ids is None or room["game_id"] in game_ids
        ]
    except Exception:  # noqa: BLE001
        log.warning("Failed to list netplay rooms", exc_info=True)
        return
    for session_id in session_ids:
        try:
            await _close_unplayable_sockets(session_id, user_ids)
        except Exception:  # noqa: BLE001
            log.warning("Failed to close netplay sockets", exc_info=True)


async def _close_unplayable_sockets(
    session_id: str, user_ids: Collection[int] | None
) -> None:
    # Taking the lock waits for a join that read the permissions before they changed.
    async with netplay_handler.lock(session_id):
        room = await netplay_handler.get(session_id)
    if room is None:
        return
    for socket_id, user_id in room.get("accounts", {}).items():
        if user_ids is not None and user_id not in user_ids:
            continue
        user = db_user_handler.get_user(user_id)
        # The same grants the socket needed to open or join the room.
        actions = [PermAction.READ]
        if socket_id == room.get("opened_by"):
            actions.append(PermAction.WRITE)
        if user and _playable_rom_id(
            user,
            {str(scope) for scope in user.oauth_scopes},
            room["game_id"],
            *actions,
            owned=socket_id == room["owner"],
        ):
            continue
        await netplay_socket_handler.socket_server.disconnect(socket_id)


async def _is_room_peer(sid: str, target: str) -> bool:
    """Whether ``sid`` and ``target`` are both players in the caller's room."""
    session_id = (await netplay_socket_handler.get_session(sid)).get(ROOM_SESSION_KEY)
    room = await netplay_handler.get(session_id) if session_id else None
    if not room:
        return False

    peers = {player["socketId"] for player in room["players"].values()}
    return sid in peers and target in peers


async def _handle_leave(sid: str, session_id: str, player_id: str) -> None:
    async with netplay_handler.lock(session_id):
        current_room = await netplay_handler.get(session_id)
        if not current_room:
            return

        current_room["players"].pop(player_id, None)
        current_room.get("accounts", {}).pop(sid, None)

        if not current_room["players"]:
            await netplay_handler.delete([session_id])
            await netplay_socket_handler.socket_server.emit(
                "users-updated", {}, room=_socket_room(session_id)
            )
            return

        if sid == current_room["owner"]:
            current_room["owner"] = next(iter(current_room["players"].values()))[
                "socketId"
            ]

        await netplay_handler.set(session_id, current_room)
        await netplay_socket_handler.socket_server.emit(
            "users-updated", current_room["players"], room=_socket_room(session_id)
        )


@netplay_socket_handler.on("leave-room")
async def leave_room(sid: str) -> None:
    session = await netplay_socket_handler.get_session(sid)
    session_id = session.pop(ROOM_SESSION_KEY, None)
    player_id = session.pop(PLAYER_SESSION_KEY, None)

    if session_id and player_id:
        await _handle_leave(sid, session_id, player_id)
        await netplay_socket_handler.socket_server.leave_room(
            sid, _socket_room(session_id)
        )
        await netplay_socket_handler.socket_server.save_session(sid, session)


@netplay_socket_handler.on("webrtc-signal")
async def webrtc_signal(sid: str, data: WebRTCSignalData) -> None:
    signal = parse_payload(_SIGNAL_DATA, data) or WebRTCSignalData()
    target = signal.get("target")
    # Signals relay only between peers of one room, so a client cannot inject an
    # offer or answer into a session it never joined.
    if not target or not await _is_room_peer(sid, target):
        log.warning("Netplay signal to a non-peer rejected")
        return

    payload: dict[str, Any] = (
        {"sender": sid, "requestRenegotiate": True}
        if signal.get("requestRenegotiate", False)
        else {
            "sender": sid,
            "candidate": signal.get("candidate"),
            "offer": signal.get("offer"),
            "answer": signal.get("answer"),
        }
    )
    await netplay_socket_handler.socket_server.emit("webrtc-signal", payload, to=target)


@netplay_socket_handler.on("webrtc-signal-error")
async def webrtc_signal_error(_sid: str, _error: str, _data: Any) -> None:
    pass


@netplay_socket_handler.on("disconnect")
async def disconnect(sid: str) -> None:
    await netplay_socket_handler.unbind_from_login_session(sid)
    token_id = (await netplay_socket_handler.get_session(sid)).get(
        CLIENT_TOKEN_ID_SESSION_KEY
    )
    if token_id is not None:
        await netplay_socket_handler.untrack(netplay_token_sockets_key(token_id), sid)
    await leave_room(sid)


async def _broadcast_to_room(sid: str, event: str, data: Any) -> None:
    session_id = (await netplay_socket_handler.get_session(sid)).get(ROOM_SESSION_KEY)
    if session_id:
        await netplay_socket_handler.socket_server.emit(
            event, data, room=_socket_room(session_id), skip_sid=sid
        )


@netplay_socket_handler.on("data-message")
async def data_message(sid: str, data: Any) -> None:
    await _broadcast_to_room(sid, "data-message", data)


@netplay_socket_handler.on("snapshot")
async def snapshot(sid: str, data: Any) -> None:
    await _broadcast_to_room(sid, "snapshot", data)


@netplay_socket_handler.on("input")
async def input(sid: str, data: Any) -> None:
    await _broadcast_to_room(sid, "input", data)
