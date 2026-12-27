"""Netplay rooms over Socket.IO, gated on the ROM being played.

A guest may bypass that gate with the owner's room password, except in a rollback
room, where every player loads the game from this server.
"""

from __future__ import annotations

import re
import secrets
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Final, NotRequired, TypedDict

from config import SESSION_MAX_AGE_SECONDS
from handler.auth.constants import CLIENT_TOKEN_PREFIX, Scope
from handler.auth.hybrid_auth import resolve_client_token, resolve_client_token_id
from handler.auth.permissions import ResolvedPermissions, resolve_permissions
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
from islands.netplay.endpoints.rooms import DEFAULT_MAX_PLAYERS, can_link
from islands.netplay.room_store import (
    NetplayPlayerInfo,
    NetplayRoom,
    NetplaySeat,
    drop_expired_seats,
    lowest_free_slot,
    netplay_handler,
    remove_player,
    room_mode,
)
from logger.logger import log
from models.permission import PermAction, PermEntity
from utils.background_tasks import fire_and_forget
from utils.datetime import to_utc

if TYPE_CHECKING:
    from models.user import User

# Session keys. The connect-time identity and the room membership share one
# server-side session dict, so every read goes through these names.
AUTH_USER_SESSION_KEY = "netplay_auth_user_id"
CLIENT_TOKEN_ID_SESSION_KEY: Final = "netplay_client_token_id"
CLIENT_TOKEN_HASH_SESSION_KEY: Final = "netplay_client_token_hash"
ROOM_SESSION_KEY = "session_id"
PLAYER_SESSION_KEY = "player_id"
ROLLBACK_SESSION_KEY: Final = "netplay_rollback"
TOKEN_TRACKING_REFRESH_SECONDS: Final = 60

# How long a rollback player who lost the connection keeps their seat.
REJOIN_GRACE_SECONDS: Final = 30
LINK_MAX_PLAYERS: Final = 2
# Far above an input packet, the only thing a rollback session relays often.
MAX_RELAY_BYTES: Final = 4096
MAX_FIELD_LENGTH: Final = 255
CORE_PATTERN: Final = re.compile(r"[a-z0-9_]{1,64}")
BUILD_PATTERN: Final = re.compile(r"[0-9a-f]{64}")

DIFFERENT_BUILD: Final = "Different emulator build"
NOT_AUTHORIZED_TO_JOIN: Final = "Not authorized to join this room"
ROOM_BUSY: Final = "Room is busy, try again"


class RoomDataExtra(TypedDict):
    sessionid: str | None
    userid: str | None
    playerId: str | None
    room_name: NotRequired[str]
    game_id: NotRequired[str]
    domain: NotRequired[str]
    player_name: NotRequired[str]
    mode: NotRequired[str]
    core: NotRequired[str]
    build: NotRequired[str]
    link: NotRequired[bool]


class RoomData(TypedDict):
    extra: RoomDataExtra
    maxPlayers: NotRequired[int]
    password: NotRequired[str]


class WebRTCSignalData(TypedDict, total=False):
    target: str
    candidate: Any
    offer: Any
    answer: Any
    requestRenegotiate: bool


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


async def _playable_rom_id(
    sid: str, game_id: Any, *actions: PermAction, owned: bool
) -> int | None:
    """The ROM id if the socket's user may play it in the browser, else None.

    Args:
        actions: the emulation grants needed besides the ROM gate.
        owned: whether the room is the user's own, where an "own items only" grant counts.
    """
    authenticated = await _authenticated_identity(sid)
    if authenticated is None:
        return None
    user, scopes = authenticated
    if Scope.ROMS_READ not in scopes:
        return None

    perms = resolve_permissions(user)
    if not all(perms.allows(PermEntity.EMULATION, a, owned=owned) for a in actions):
        return None
    return _visible_rom_id(perms, game_id)


def _visible_rom_id(perms: ResolvedPermissions, game_id: Any) -> int | None:
    try:
        rom_id = int(game_id)
    except TypeError, ValueError:
        return None

    rom = db_rom_handler.get_rom_visibility(rom_id)
    if rom is None or not perms.can_see_rom(rom):
        return None
    return rom.id


def _user_sees_rom(user_id: int, rom_id: int) -> bool:
    user = db_user_handler.get_user(user_id)
    return (
        user is not None
        and user.enabled
        and _visible_rom_id(resolve_permissions(user), rom_id) is not None
    )


def _room_password(data: RoomData) -> str | None:
    """The room password, which EmulatorJS sends beside ``extra`` rather than in it."""
    password = data.get("password")
    return password if isinstance(password, str) and password else None


def _password_matches(expected: str, supplied: str | None) -> bool:
    return supplied is not None and secrets.compare_digest(
        expected.encode(), supplied.encode()
    )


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
    values: dict[str, Any] = {
        ROOM_SESSION_KEY: session_id,
        PLAYER_SESSION_KEY: player_id,
    }
    if room_mode(room) == "rollback":
        values[ROLLBACK_SESSION_KEY] = True
    await _save_session(sid, values)
    await netplay_socket_handler.socket_server.emit(
        "users-updated", room["players"], room=_socket_room(session_id)
    )


def _is_short_text(value: Any, *, optional: bool = True) -> bool:
    if value is None:
        return optional
    return isinstance(value, str) and len(value) <= MAX_FIELD_LENGTH


def _rollback_fields_are_valid(data: RoomData, session_id: Any, player_id: Any) -> bool:
    """Whether what a rollback client sends has the types and sizes peers and Redis can take."""
    extra = data["extra"]
    return (
        _is_short_text(session_id, optional=False)
        and _is_short_text(player_id, optional=False)
        and all(
            _is_short_text(value)
            for value in (
                extra.get("userid"),
                extra.get("playerId"),
                extra.get("player_name"),
                extra.get("room_name"),
                extra.get("domain"),
                data.get("password"),
            )
        )
        and isinstance(extra.get("link", False), bool)
    )


def _is_build(core: Any, build: Any) -> bool:
    return (
        isinstance(core, str)
        and isinstance(build, str)
        and CORE_PATTERN.fullmatch(core) is not None
        and BUILD_PATTERN.fullmatch(build) is not None
    )


def _seat_player(
    room: NetplayRoom,
    sid: str,
    extra_data: RoomDataExtra,
    player_id: str,
    *,
    user_id: int,
    game_id: str,
    slot: int,
) -> None:
    player = _player_info(sid, extra_data, player_id)
    player["game_id"] = game_id
    player["slot"] = slot
    player["connected"] = True
    room["players"][player_id] = player
    room["seats"][player_id] = NetplaySeat(user_id=user_id, held_until=None)


@netplay_socket_handler.on("open-room")
async def open_room(sid: str, data: RoomData) -> str | None:
    extra_data = data["extra"]

    session_id = extra_data.get("sessionid")
    player_id = extra_data.get("userid") or extra_data.get("playerId")

    if not session_id or not player_id:
        return "Invalid data: sessionId and playerId required"

    rom_id = await _playable_rom_id(
        sid, extra_data.get("game_id"), PermAction.READ, PermAction.WRITE, owned=True
    )
    if rom_id is None:
        log.warning("Netplay room creation rejected: not authorized for this rom")
        return "Not authorized to open a room for this game"

    rollback = extra_data.get("mode") == "rollback"
    if rollback:
        refusal = _rollback_open_refusal(data, session_id, player_id, rom_id)
        if refusal is not None:
            return refusal

    await leave_room(sid)

    # A malformed value would break the room listing for everyone on this ROM.
    max_players = data.get("maxPlayers")
    if not isinstance(max_players, int) or max_players < 1:
        max_players = DEFAULT_MAX_PLAYERS

    new_room = NetplayRoom(
        owner=sid,
        players={player_id: _player_info(sid, extra_data, player_id)},
        peers=[],
        room_name=str(extra_data.get("room_name") or f"Room {session_id}"),
        game_id=str(rom_id),
        domain=extra_data.get("domain", None),
        password=_room_password(data),
        max_players=max_players,
    )
    if rollback and not await _make_rollback_room(sid, new_room, extra_data, player_id):
        return "Not authorized to open a room for this game"

    try:
        async with netplay_handler.lock(session_id):
            if await netplay_handler.get(session_id):
                return "Room already exists"
            await netplay_handler.set(session_id, new_room)
            await _enter_room(sid, session_id, player_id, new_room)
    except TimeoutError:
        return ROOM_BUSY
    return None


def _rollback_open_refusal(
    data: RoomData, session_id: Any, player_id: Any, rom_id: int
) -> str | None:
    """Why a rollback room cannot be opened as asked, or None when it can."""
    extra_data = data["extra"]
    core = extra_data.get("core")
    if not _rollback_fields_are_valid(data, session_id, player_id) or not _is_build(
        core, extra_data.get("build")
    ):
        return "Invalid data: malformed rollback room"
    if extra_data.get("link") and not can_link(rom_id, str(core)):
        return "This game cannot use a link cable"
    return None


async def _make_rollback_room(
    sid: str, room: NetplayRoom, extra_data: RoomDataExtra, player_id: str
) -> bool:
    """Turn a new room into a rollback one, unless its opener is no longer signed in."""
    authenticated = await _authenticated_identity(sid)
    if authenticated is None:
        return False
    room["mode"] = "rollback"
    room["core"] = extra_data["core"]
    room["build"] = extra_data["build"]
    room["link"] = extra_data.get("link", False)
    room["seats"] = {}
    if room["link"]:
        room["max_players"] = LINK_MAX_PLAYERS
    _seat_player(
        room,
        sid,
        extra_data,
        player_id,
        user_id=authenticated[0].id,
        game_id=room["game_id"],
        slot=0,
    )
    return True


@netplay_socket_handler.on("join-room")
async def join_room(
    sid: str, data: RoomData
) -> str | tuple[None, dict[str, NetplayPlayerInfo]]:
    extra_data = data["extra"]

    session_id = extra_data.get("sessionid")
    player_id = extra_data.get("userid") or extra_data.get("playerId")

    if not session_id or not player_id:
        return "Invalid data: sessionId and playerId required"

    # Before the lookup, so rejoining the current room reads it without this socket.
    await leave_room(sid)

    replaced_sid: str | None = None
    try:
        async with netplay_handler.lock(session_id):
            current_room = await netplay_handler.get(session_id)
            if not current_room:
                return "Room not found"

            if room_mode(current_room) == "rollback":
                refusal, replaced_sid = await _join_rollback(
                    sid, data, session_id, player_id, current_room
                )
            else:
                refusal = await _join_stream(sid, data, player_id, current_room)
            if refusal is not None:
                return refusal

            await netplay_handler.set(session_id, current_room)
            await _enter_room(sid, session_id, player_id, current_room)
    except TimeoutError:
        return ROOM_BUSY

    # Outside the lock, since the old socket's disconnect takes it.
    if replaced_sid is not None:
        await netplay_socket_handler.socket_server.disconnect(replaced_sid)
    return None, current_room["players"]


async def _join_stream(
    sid: str, data: RoomData, player_id: str, room: NetplayRoom
) -> str | None:
    """Seat a guest who will be sent the host's video, or say why not."""
    extra_data = data["extra"]
    if extra_data.get("mode") == "rollback":
        return DIFFERENT_BUILD

    # A password room admits whoever has the password, any other needs the ROM
    # and a full emulation read, as the room is someone else's.
    if room["password"]:
        if not _password_matches(room["password"], _room_password(data)):
            return "Incorrect password"
    elif (
        await _playable_rom_id(sid, room["game_id"], PermAction.READ, owned=False)
        is None
    ):
        log.warning("Netplay join rejected: not authorized for this rom")
        return NOT_AUTHORIZED_TO_JOIN

    if player_id in room["players"]:
        return "Player already in room"

    if len(room["players"]) >= room["max_players"]:
        return "Room is full"

    room["players"][player_id] = _player_info(sid, extra_data, player_id)
    return None


def _seat_to_resume(room: NetplayRoom, player_id: str, user_id: int) -> str | None:
    """The player ID of the seat this user is coming back to, if any."""
    seats = room["seats"]
    if player_id in seats:
        # The server can take a while to notice that the old socket died.
        return player_id if seats[player_id]["user_id"] == user_id else None
    return next(
        (
            held_id
            for held_id, seat in seats.items()
            if seat["user_id"] == user_id and seat["held_until"] is not None
        ),
        None,
    )


def _games_are_shared(user: User, room: NetplayRoom, rom_id: int) -> bool:
    """Whether the joiner sees every game in the room and every player sees the joiner's, as each side runs them all."""
    others = {player["game_id"] for player in room["players"].values()} - {str(rom_id)}
    perms = resolve_permissions(user)
    return all(_visible_rom_id(perms, game) is not None for game in others) and all(
        _user_sees_rom(seat["user_id"], rom_id) for seat in room["seats"].values()
    )


async def _join_rollback(
    sid: str, data: RoomData, session_id: str, player_id: str, room: NetplayRoom
) -> tuple[str | None, str | None]:
    """Seat a player who will run the game too.

    Returns:
        why they were refused, and the still open socket their seat was taken over from
    """
    extra_data = data["extra"]
    if not _rollback_fields_are_valid(data, session_id, player_id):
        return "Invalid data: malformed rollback room", None

    drop_expired_seats(room, time.time())
    if not room["players"]:
        await netplay_handler.delete([session_id])
        return "Room not found", None

    authenticated = await _authenticated_identity(sid)
    if authenticated is None:
        return NOT_AUTHORIZED_TO_JOIN, None
    user = authenticated[0]

    resumed_id = _seat_to_resume(room, player_id, user.id)
    resumed = room["players"][resumed_id] if resumed_id is not None else None
    owned = resumed is not None and resumed["socketId"] == room["owner"]

    game_id = extra_data.get("game_id") if room["link"] else room["game_id"]
    own_rom_id = await _playable_rom_id(sid, game_id, PermAction.READ, owned=owned)
    if own_rom_id is None or not _games_are_shared(user, room, own_rom_id):
        log.warning("Netplay join rejected: not authorized for this rom")
        return NOT_AUTHORIZED_TO_JOIN, None

    if room["password"] and not _password_matches(
        room["password"], _room_password(data)
    ):
        return "Incorrect password", None

    if (extra_data.get("core"), extra_data.get("build")) != (
        room["core"],
        room["build"],
    ):
        return DIFFERENT_BUILD, None

    if room["link"] and not can_link(own_rom_id, room["core"]):
        return "This game cannot use a link cable", None

    replaced_sid = None
    if resumed is not None and resumed_id is not None:
        slot = resumed["slot"]
        if resumed["connected"]:
            replaced_sid = resumed["socketId"]
        del room["players"][resumed_id]
        del room["seats"][resumed_id]
        if owned:
            room["owner"] = sid
    elif player_id in room["players"]:
        return "Player already in room", None
    elif len(room["players"]) >= room["max_players"]:
        return "Room is full", None
    else:
        slot = lowest_free_slot(room)

    _seat_player(
        room,
        sid,
        extra_data,
        player_id,
        user_id=user.id,
        game_id=str(own_rom_id),
        slot=slot,
    )
    return None, replaced_sid


async def _is_room_peer(sid: str, target: str) -> bool:
    """Whether ``sid`` and ``target`` are both players in the caller's room."""
    session_id = (await netplay_socket_handler.get_session(sid)).get(ROOM_SESSION_KEY)
    room = await netplay_handler.get(session_id) if session_id else None
    if not room:
        return False

    peers = {player["socketId"] for player in room["players"].values()}
    return sid in peers and target in peers


async def _handle_leave(
    sid: str, session_id: str, player_id: str, *, hold_seat: bool = False
) -> None:
    """Take a player's socket out of its room.

    Args:
        hold_seat: keep a rollback player's seat for a while, as they may reconnect.
    """
    async with netplay_handler.lock(session_id):
        current_room = await netplay_handler.get(session_id)
        if not current_room:
            return

        player = current_room["players"].get(player_id)
        # The seat may already belong to the socket the player reconnected with.
        if player is None or player["socketId"] != sid:
            return

        if hold_seat and room_mode(current_room) == "rollback":
            player["connected"] = False
            current_room["seats"][player_id]["held_until"] = (
                time.time() + REJOIN_GRACE_SECONDS
            )
            fire_and_forget(_free_held_seat(sid, session_id, player_id))
        else:
            remove_player(current_room, player_id)

        if current_room["players"]:
            await netplay_handler.set(session_id, current_room)
        else:
            await netplay_handler.delete([session_id])
        await netplay_socket_handler.socket_server.emit(
            "users-updated", current_room["players"], room=_socket_room(session_id)
        )


async def _free_held_seat(sid: str, session_id: str, player_id: str) -> None:
    await netplay_socket_handler.socket_server.sleep(REJOIN_GRACE_SECONDS)
    await _handle_leave(sid, session_id, player_id)


async def _leave_current_room(sid: str, *, hold_seat: bool) -> None:
    session = await netplay_socket_handler.get_session(sid)
    session_id = session.pop(ROOM_SESSION_KEY, None)
    player_id = session.pop(PLAYER_SESSION_KEY, None)
    session.pop(ROLLBACK_SESSION_KEY, None)

    if session_id and player_id:
        await _handle_leave(sid, session_id, player_id, hold_seat=hold_seat)
        await netplay_socket_handler.socket_server.leave_room(
            sid, _socket_room(session_id)
        )
        await netplay_socket_handler.socket_server.save_session(sid, session)


@netplay_socket_handler.on("leave-room")
async def leave_room(sid: str) -> None:
    await _leave_current_room(sid, hold_seat=False)


@netplay_socket_handler.on("webrtc-signal")
async def webrtc_signal(sid: str, data: WebRTCSignalData) -> None:
    target = data.get("target")
    # Signals relay only between peers of one room, so a client cannot inject an
    # offer or answer into a session it never joined.
    if not target or not await _is_room_peer(sid, target):
        log.warning("Netplay signal to a non-peer rejected")
        return

    payload: dict[str, Any] = (
        {"sender": sid, "requestRenegotiate": True}
        if data.get("requestRenegotiate", False)
        else {
            "sender": sid,
            "candidate": data.get("candidate"),
            "offer": data.get("offer"),
            "answer": data.get("answer"),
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
    await _leave_current_room(sid, hold_seat=True)


def _fits_relay(data: Any) -> bool:
    """Whether a payload is within the relay limit, counting binary, text and structure."""
    budget = MAX_RELAY_BYTES
    pending = [data]
    while pending and budget >= 0:
        value = pending.pop()
        budget -= 1
        if isinstance(value, bytes):
            budget -= len(value)
        elif isinstance(value, str):
            budget -= len(value.encode())
        elif isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
        else:
            budget -= len(str(value))
    return budget >= 0


async def _broadcast_to_room(sid: str, event: str, data: Any) -> None:
    # The session lives in this worker's memory, so a relayed input costs one publish.
    session = await netplay_socket_handler.get_session(sid)
    if session.get(ROLLBACK_SESSION_KEY) and not _fits_relay(data):
        log.debug(f"Dropped an oversized netplay {event}")
        return
    session_id = session.get(ROOM_SESSION_KEY)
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
