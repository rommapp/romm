"""Authorization for the netplay socket namespace."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from tests.factories import make_device_token

from handler.auth.constants import Scope
from handler.auth.permission_events import (
    close_unplayable_games,
    emit_permissions_changed,
)
from handler.database import (
    db_client_token_handler,
    db_device_handler,
    db_rom_handler,
    db_user_handler,
)
from handler.redis_handler import as_text, async_cache, sync_cache
from handler.socket_handler import (
    close_client_token_sockets,
    netplay_socket_handler,
    netplay_token_sockets_key,
)
from islands.netplay.endpoints import sockets as netplay_module
from islands.netplay.endpoints.rooms import DEFAULT_MAX_PLAYERS
from islands.netplay.endpoints.sockets import (
    AUTH_USER_SESSION_KEY,
    CLIENT_TOKEN_HASH_SESSION_KEY,
    CLIENT_TOKEN_ID_SESSION_KEY,
    RoomData,
    RoomDataExtra,
    close_unplayable_rooms,
    connect,
    data_message,
    disconnect,
    join_room,
    leave_room,
    open_room,
    webrtc_signal,
)
from islands.netplay.room_store import NetplayPlayerInfo, NetplayRoom, netplay_handler
from models.device import Device
from models.permission import PermAction, PermEntity
from models.user import User

ROM_ID = 42
PLATFORM_ID = 7
VISIBLE_ROM = Mock(id=ROM_ID, platform_id=PLATFORM_ID)
ROOM_1 = netplay_module._socket_room("room-1")


def _grant(rooms: Mock, *actions: PermAction, own_only: bool = False) -> None:
    """Hold only these emulation grants, as library-wide or own-only ones."""

    def allows(entity: PermEntity, action: PermAction, *, owned: bool | None = None):
        held = entity == PermEntity.EMULATION and action in actions
        return held and (not own_only or owned is True)

    rooms.permissions.return_value.allows = Mock(side_effect=allows)


def _user(*scopes: Scope) -> Mock:
    user = Mock()
    user.id = 1
    user.enabled = True
    user.oauth_scopes = list(scopes)
    return user


def _identity(*scopes: Scope) -> tuple[Mock, set[str]]:
    return _user(*scopes), {str(scope) for scope in scopes}


def _player(socket_id: str, name: str, player_id: str) -> NetplayPlayerInfo:
    return NetplayPlayerInfo(
        socketId=socket_id,
        player_name=name,
        userid=player_id,
        playerId=player_id,
    )


def _room(
    *,
    password: str | None = None,
    players: dict[str, NetplayPlayerInfo] | None = None,
) -> NetplayRoom:
    return NetplayRoom(
        owner="sid-owner",
        players=players
        or {
            "owner": _player("sid-owner", "Owner", "owner"),
            "me": _player("sid", "Me", "me"),
        },
        peers=[],
        room_name="Room",
        game_id=str(ROM_ID),
        domain=None,
        password=password,
        max_players=4,
    )


@pytest.fixture
def server(mocker) -> Mock:
    """The netplay socket server, with the session store stubbed per socket."""
    sessions: dict[str, dict[str, Any]] = {}

    async def get_session(sid: str, namespace: str | None = None) -> dict[str, Any]:
        if sid not in sessions:
            raise KeyError(sid)
        return sessions[sid]

    async def save_session(sid: str, session: dict[str, Any]) -> None:
        sessions[sid] = session

    socket_server = netplay_socket_handler.socket_server
    mocker.patch.object(
        socket_server, "get_session", AsyncMock(side_effect=get_session)
    )
    mocker.patch.object(
        socket_server, "save_session", AsyncMock(side_effect=save_session)
    )
    enter_room = mocker.patch.object(socket_server, "enter_room", AsyncMock())
    leave_room_event = mocker.patch.object(socket_server, "leave_room", AsyncMock())
    emit = mocker.patch.object(socket_server, "emit", AsyncMock())
    return Mock(
        sessions=sessions,
        enter_room=enter_room,
        leave_room=leave_room_event,
        emit=emit,
    )


@pytest.fixture
def rooms(mocker) -> Mock:
    """The room store, plus the ROM and permission lookups the gate uses."""
    store: dict[str, NetplayRoom] = {}
    handler = mocker.patch.object(
        netplay_module, "netplay_handler", lock=netplay_handler.lock
    )

    async def get(session_id: str) -> NetplayRoom | None:
        return store.get(session_id)

    async def set_(session_id: str, room: NetplayRoom) -> None:
        store[session_id] = room

    handler.get = AsyncMock(side_effect=get)
    handler.set = AsyncMock(side_effect=set_)
    handler.get_all = AsyncMock(side_effect=lambda: dict(store))
    handler.delete = AsyncMock()

    mocker.patch.object(db_rom_handler, "get_rom_visibility", return_value=VISIBLE_ROM)
    permissions = mocker.patch.object(netplay_module, "resolve_permissions")
    permissions.return_value.can_see_rom = Mock(return_value=True)
    permissions.return_value.allows = Mock(return_value=True)
    return Mock(store=store, handler=handler, permissions=permissions)


def _open(
    *,
    game_id: str | None = str(ROM_ID),
    session_id: str = "room-1",
    password: str | None = None,
) -> RoomData:
    extra = RoomDataExtra(sessionid=session_id, userid="me", playerId=None)
    if game_id is not None:
        extra["game_id"] = game_id
    data = RoomData(extra=extra)
    if password is not None:
        data["password"] = password
    return data


def _join(*, password: str | None = None, player_id: str = "guest") -> RoomData:
    extra = RoomDataExtra(sessionid="room-1", userid=player_id, playerId=None)
    data = RoomData(extra=extra)
    if password is not None:
        data["password"] = password
    return data


@pytest.fixture
def authorized(mocker) -> None:
    mocker.patch.object(
        netplay_module,
        "_authenticated_identity",
        AsyncMock(return_value=_identity(Scope.ROMS_READ)),
    )


class TestOpenRoomAuthorization:
    async def test_rejects_unauthenticated(self, mocker, server, rooms):
        mocker.patch.object(
            netplay_module, "_authenticated_identity", AsyncMock(return_value=None)
        )

        result = await open_room("sid", _open())

        assert result is not None and "Not authorized" in result
        rooms.handler.set.assert_not_awaited()
        server.enter_room.assert_not_awaited()

    async def test_rejects_missing_roms_read(self, mocker, server, rooms):
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity(Scope.ASSETS_READ)),
        )

        result = await open_room("sid", _open())

        assert result is not None and "Not authorized" in result
        rooms.handler.set.assert_not_awaited()

    async def test_rejects_a_user_disabled_after_connecting(
        self, mocker, server, rooms
    ):
        """The identity is reloaded per call, so a disable lands without a reconnect."""
        disabled = _user(Scope.ROMS_READ)
        disabled.enabled = False
        mocker.patch.object(db_user_handler, "get_user", return_value=disabled)
        server.sessions["sid"] = {AUTH_USER_SESSION_KEY: 1}

        result = await open_room("sid", _open())

        assert result is not None and "Not authorized" in result
        rooms.handler.set.assert_not_awaited()

    async def test_rejects_hidden_rom(self, mocker, server, rooms):
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity(Scope.ROMS_READ)),
        )
        rooms.permissions.return_value.can_see_rom = Mock(return_value=False)

        result = await open_room("sid", _open())

        assert result is not None and "Not authorized" in result
        rooms.handler.set.assert_not_awaited()

    async def test_rejects_unknown_rom(self, mocker, server, rooms):
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity(Scope.ROMS_READ)),
        )
        mocker.patch.object(db_rom_handler, "get_rom_visibility", return_value=None)

        result = await open_room("sid", _open())

        assert result is not None and "Not authorized" in result
        rooms.handler.set.assert_not_awaited()

    async def test_rejects_missing_game_id(self, mocker, server, rooms):
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity(Scope.ROMS_READ)),
        )

        result = await open_room("sid", _open(game_id=None))

        assert result is not None and "Not authorized" in result
        rooms.handler.set.assert_not_awaited()

    async def test_allows_visible_rom(self, mocker, server, rooms):
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity(Scope.ROMS_READ)),
        )

        assert await open_room("sid", _open()) is None

        assert "room-1" in rooms.store
        server.enter_room.assert_awaited_once_with("sid", ROOM_1)
        server.emit.assert_awaited_once()

    async def test_a_rom_hidden_while_the_room_is_stored_opens_none(
        self, server, rooms, authorized
    ):
        """A change that lists the rooms just before this one is stored misses it."""
        store = rooms.handler.set.side_effect

        async def hide_then_store(session_id: str, room: NetplayRoom) -> None:
            rooms.permissions.return_value.can_see_rom = Mock(return_value=False)
            await close_unplayable_rooms([1])
            await store(session_id, room)

        rooms.handler.set.side_effect = hide_then_store

        result = await open_room("sid", _open())

        assert result is not None and "Not authorized" in result
        rooms.handler.delete.assert_awaited_once_with(["room-1"])
        server.enter_room.assert_not_awaited()

    async def test_keeps_the_connect_identity_in_the_room_session(
        self, mocker, server, rooms
    ):
        """The room keys and the connect-time identity share one session dict."""
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity(Scope.ROMS_READ)),
        )
        server.sessions["sid"] = {AUTH_USER_SESSION_KEY: 1}

        await open_room("sid", _open())

        assert server.sessions["sid"][AUTH_USER_SESSION_KEY] == 1
        assert server.sessions["sid"]["session_id"] == "room-1"

    @pytest.mark.parametrize(
        "held",
        [(), (PermAction.READ,), (PermAction.WRITE,)],
        ids=["none", "read", "write"],
    )
    async def test_rejects_without_emulation_read_and_write(
        self, server, rooms, authorized, held
    ):
        _grant(rooms, *held)

        result = await open_room("sid", _open())

        assert result is not None and "Not authorized" in result
        rooms.handler.set.assert_not_awaited()

    async def test_an_own_only_grant_hosts(self, server, rooms, authorized):
        """The room is the host's own, so an "own items only" grant counts."""
        _grant(rooms, PermAction.READ, PermAction.WRITE, own_only=True)

        assert await open_room("sid", _open()) is None

        assert "room-1" in rooms.store


class TestJoinRoomAuthorization:
    async def test_rejects_guest_without_a_password(self, mocker, server, rooms):
        rooms.store["room-1"] = _room()
        mocker.patch.object(
            netplay_module, "_authenticated_identity", AsyncMock(return_value=None)
        )

        result = await join_room("sid", _join())

        assert "Not authorized" in result
        server.enter_room.assert_not_awaited()

    async def test_rejects_guest_with_the_wrong_password(self, mocker, server, rooms):
        rooms.store["room-1"] = _room(password="s3cret")
        mocker.patch.object(
            netplay_module, "_authenticated_identity", AsyncMock(return_value=None)
        )

        result = await join_room("sid", _join(password="guess"))

        assert result == "Incorrect password"
        server.enter_room.assert_not_awaited()

    async def test_allows_guest_with_the_correct_password(self, mocker, server, rooms):
        rooms.store["room-1"] = _room(password="s3cret")
        mocker.patch.object(
            netplay_module, "_authenticated_identity", AsyncMock(return_value=None)
        )

        assert await join_room("sid", _join(password="s3cret")) is not None

        server.enter_room.assert_awaited_once_with("sid", ROOM_1)

    async def test_rejects_user_who_cannot_see_the_rom(self, mocker, server, rooms):
        rooms.store["room-1"] = _room()
        rooms.permissions.return_value.can_see_rom = Mock(return_value=False)
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity(Scope.ROMS_READ)),
        )

        result = await join_room("sid", _join())

        assert "Not authorized" in result
        server.enter_room.assert_not_awaited()

    async def test_allows_a_password_invite_for_a_hidden_rom(
        self, mocker, server, rooms
    ):
        """The room password is the owner's invite and stands in for the ROM gate."""
        rooms.store["room-1"] = _room(password="s3cret")
        rooms.permissions.return_value.can_see_rom = Mock(return_value=False)
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity()),
        )

        assert await join_room("sid", _join(password="s3cret")) is not None

        server.enter_room.assert_awaited_once_with("sid", ROOM_1)

    async def test_allows_user_who_can_see_the_rom(self, mocker, server, rooms):
        rooms.store["room-1"] = _room()
        mocker.patch.object(
            netplay_module,
            "_authenticated_identity",
            AsyncMock(return_value=_identity(Scope.ROMS_READ)),
        )

        joined = await join_room("sid", _join())

        assert joined is not None
        server.enter_room.assert_awaited_once_with("sid", ROOM_1)

    async def test_rejects_user_without_emulation_read(self, server, rooms, authorized):
        rooms.store["room-1"] = _room()
        _grant(rooms, PermAction.WRITE)

        result = await join_room("sid", _join())

        assert "Not authorized" in result
        server.enter_room.assert_not_awaited()

    async def test_rejects_an_own_only_read(self, server, rooms, authorized):
        """The room is someone else's, so an "own items only" grant does not reach it."""
        rooms.store["room-1"] = _room()
        _grant(rooms, PermAction.READ, own_only=True)

        result = await join_room("sid", _join())

        assert "Not authorized" in result
        server.enter_room.assert_not_awaited()

    async def test_joins_with_emulation_read_alone(self, server, rooms, authorized):
        rooms.store["room-1"] = _room()
        _grant(rooms, PermAction.READ)

        assert await join_room("sid", _join()) is not None

        server.enter_room.assert_awaited_once_with("sid", ROOM_1)

    async def test_a_password_invite_needs_no_emulation_grant(
        self, server, rooms, authorized
    ):
        rooms.store["room-1"] = _room(password="s3cret")
        _grant(rooms)

        assert await join_room("sid", _join(password="s3cret")) is not None

        server.enter_room.assert_awaited_once_with("sid", ROOM_1)


class TestWebRtcSignalRelay:
    async def test_drops_a_signal_to_a_non_peer(self, mocker, server, rooms):
        rooms.store["room-1"] = _room()
        server.sessions["sid"] = {"session_id": "room-1"}

        await webrtc_signal("sid", {"target": "sid-stranger", "offer": {"sdp": "x"}})

        server.emit.assert_not_awaited()

    async def test_relays_a_signal_to_a_peer(self, mocker, server, rooms):
        rooms.store["room-1"] = _room()
        rooms.store["room-1"]["players"]["guest"] = NetplayPlayerInfo(
            socketId="sid-peer",
            player_name="Guest",
            userid=None,
            playerId="guest",
        )
        server.sessions["sid"] = {"session_id": "room-1"}

        await webrtc_signal("sid", {"target": "sid-peer", "offer": {"sdp": "x"}})

        server.emit.assert_awaited_once()
        await_args = server.emit.await_args
        assert await_args is not None
        assert await_args.kwargs["to"] == "sid-peer"

    async def test_drops_a_signal_from_a_socket_with_no_room(
        self, mocker, server, rooms
    ):
        rooms.store["room-1"] = _room()

        await webrtc_signal("sid", {"target": "sid-owner", "offer": {"sdp": "x"}})

        server.emit.assert_not_awaited()

    async def test_drops_a_signal_from_a_socket_that_is_not_a_player(
        self, mocker, server, rooms
    ):
        """A room id in the session is not enough; the sender must still be a player."""
        rooms.store["room-1"] = _room(
            players={"owner": _player("sid-owner", "Owner", "owner")}
        )
        server.sessions["sid"] = {"session_id": "room-1"}

        await webrtc_signal("sid", {"target": "sid-owner", "offer": {"sdp": "x"}})

        server.emit.assert_not_awaited()


class TestLeaveRoom:
    async def test_clears_the_room_session_keys(self, server, rooms):
        rooms.store["room-1"] = _room()
        server.sessions["sid"] = {"session_id": "room-1", "player_id": "me"}

        await leave_room("sid")

        assert "session_id" not in server.sessions["sid"]
        assert "player_id" not in server.sessions["sid"]

    async def test_stops_broadcasting_after_leaving(self, server, rooms):
        rooms.store["room-1"] = _room()
        server.sessions["sid"] = {"session_id": "room-1", "player_id": "me"}

        await leave_room("sid")
        server.emit.reset_mock()

        await data_message("sid", {"frame": 1})

        server.emit.assert_not_awaited()


class TestRoomPassword:
    """EmulatorJS sends the password beside ``extra``, not inside it."""

    async def test_open_room_stores_the_password(self, server, rooms, authorized):
        await open_room("sid", _open(password="s3cret"))

        assert rooms.store["room-1"]["password"] == "s3cret"

    async def test_join_accepts_the_password(self, mocker, server, rooms):
        rooms.store["room-1"] = _room(password="s3cret")
        mocker.patch.object(
            netplay_module, "_authenticated_identity", AsyncMock(return_value=None)
        )

        assert await join_room("sid", _join(password="s3cret")) is not None

        server.enter_room.assert_awaited_once_with("sid", ROOM_1)

    async def test_join_without_the_password_is_refused_even_with_rom_access(
        self, server, rooms, authorized
    ):
        rooms.store["room-1"] = _room(password="s3cret")

        assert await join_room("sid", _join()) == "Incorrect password"

        server.enter_room.assert_not_awaited()


class TestPayloads:
    @pytest.mark.parametrize("value", ["\ud800", "x" * 256, ["a"], {"a": 1}])
    @pytest.mark.parametrize(
        "field", ["sessionid", "userid", "room_name", "player_name", "domain"]
    )
    async def test_a_malformed_text_field_opens_no_room(
        self, server, rooms, authorized, field, value
    ):
        data = cast(Any, _open())
        data["extra"][field] = value

        assert await open_room("sid", data) == "Invalid data"
        assert await join_room("sid", data) == "Invalid data"
        assert rooms.store == {}

    @pytest.mark.parametrize("data", [None, "room", {}, {"extra": None}])
    async def test_a_payload_without_extra_is_refused(self, server, rooms, data):
        assert await open_room("sid", data) == "Invalid data"

    async def test_a_numeric_player_id_is_the_same_player_as_its_text(
        self, server, rooms, authorized
    ):
        rooms.store["room-1"] = _room(players={"7": _player("sid-owner", "O", "7")})
        data = cast(Any, _join())
        data["extra"]["userid"] = 7

        assert await join_room("sid", data) == "Player already in room"

    async def test_the_player_count_is_capped(self, server, rooms, authorized):
        await open_room("sid", _open() | {"maxPlayers": 10**9})

        assert rooms.store["room-1"]["max_players"] == 16


class TestPasswordAttempts:
    @pytest.fixture(autouse=True)
    def addresses(self, mocker) -> dict[str, str]:
        sync_cache.flushall()
        known = {"sid": "10.0.0.1", "sid-other": "10.0.0.2"}
        mocker.patch.object(
            netplay_socket_handler.socket_server,
            "get_environ",
            lambda sid, namespace=None: {"asgi.scope": {"client": (known[sid], 1)}},
        )
        return known

    async def test_an_address_gets_a_limited_number_per_window(self, server, rooms):
        rooms.store["room-1"] = _room(password="hunter2")
        answers = [await join_room("sid", _join(password="no")) for _ in range(30)]
        assert answers[:5] == ["Incorrect password"] * 5

        # The right password is refused too, or the answer would still tell.
        refused = await join_room("sid", _join(password="hunter2"))
        assert isinstance(refused, str) and "Too many" in refused
        assert isinstance(
            await join_room("sid-other", _join(password="hunter2")), tuple
        )

    async def test_a_join_without_a_password_is_no_attempt(self, server, rooms):
        rooms.store["room-1"] = _room(password="hunter2")
        for _ in range(30):
            await join_room("sid", _join())

        assert isinstance(await join_room("sid", _join(password="hunter2")), tuple)


class TestPermissionChange:
    @pytest.fixture
    def close(self, mocker, server):
        mocker.patch.object(
            db_user_handler, "get_user", return_value=_user(Scope.ROMS_READ)
        )
        return mocker.patch.object(
            netplay_socket_handler.socket_server, "disconnect", AsyncMock()
        )

    async def _join_two(self, rooms: Mock, password: str | None = None) -> None:
        rooms.store["room-1"] = _room(
            password=password, players={"o": _player("sid-owner", "O", "o")}
        )
        await join_room("sid", _join(password=password))

    async def test_a_player_who_lost_the_rom_is_disconnected(
        self, server, rooms, authorized, close
    ):
        await self._join_two(rooms)
        rooms.permissions.return_value.can_see_rom = Mock(return_value=False)

        await emit_permissions_changed(1)

        close.assert_awaited_once_with("sid")

    async def test_other_users_and_players_who_kept_it_stay(
        self, server, rooms, authorized, close
    ):
        await self._join_two(rooms)

        await emit_permissions_changed(1)
        rooms.permissions.return_value.can_see_rom = Mock(return_value=False)
        await emit_permissions_changed(2)

        close.assert_not_awaited()

    async def test_a_new_rating_checks_every_player_of_that_game(
        self, server, rooms, authorized, close
    ):
        await self._join_two(rooms)
        rooms.permissions.return_value.can_see_rom = Mock(return_value=False)

        await close_unplayable_games([ROM_ID + 1])
        close.assert_not_awaited()

        await close_unplayable_games([ROM_ID])
        close.assert_awaited_once_with("sid")

    async def test_a_password_guest_stays(self, server, rooms, authorized, close):
        await self._join_two(rooms, password="hunter2")
        rooms.permissions.return_value.can_see_rom = Mock(return_value=False)

        await emit_permissions_changed(1)

        close.assert_not_awaited()

    async def test_a_host_who_may_no_longer_open_rooms_is_disconnected(
        self, server, rooms, authorized, close
    ):
        await open_room("sid", _open())
        _grant(rooms, PermAction.READ)

        await emit_permissions_changed(1)

        close.assert_awaited_once_with("sid")

    async def test_a_player_needs_only_read_access_to_stay(
        self, server, rooms, authorized, close
    ):
        """Also once the host left, which makes a player the room's owner."""
        await open_room("sid-host", _open())
        await join_room("sid", _join())
        _grant(rooms, PermAction.READ)
        await leave_room("sid-host")
        assert rooms.store["room-1"]["owner"] == "sid"

        await emit_permissions_changed(1)

        close.assert_not_awaited()

    async def test_accounts_are_never_sent_to_the_players(
        self, server, rooms, authorized
    ):
        await open_room("sid", _open())

        assert rooms.store["room-1"]["accounts"] == {"sid": 1}
        assert all("accounts" not in str(c) for c in server.emit.await_args_list)


class TestSimultaneousChanges:
    """Every change to a room is kept when several arrive at once."""

    @pytest.fixture
    async def store(self, mocker, rooms, authorized):
        """The Redis room store, with every read slow enough for the others to overlap it."""
        read = netplay_handler.get

        async def slow_get(session_id: str) -> NetplayRoom | None:
            room = await read(session_id)
            await asyncio.sleep(0.02)
            return room

        mocker.patch.object(netplay_module, "netplay_handler", netplay_handler)
        mocker.patch.object(netplay_handler, "get", slow_get)
        room = _room(players={"owner": _player("sid-owner", "Owner", "owner")})
        await netplay_handler.set("room-1", room)
        yield netplay_handler
        await netplay_handler.delete(["room-1"])

    async def test_joins_keep_every_player_and_account(self, server, store):
        await asyncio.gather(
            *(join_room(f"sid-{n}", _join(player_id=f"p{n}")) for n in range(3))
        )

        room = await store.get("room-1")
        assert set(room["players"]) == {"owner", "p0", "p1", "p2"}
        assert set(room["accounts"]) == {"sid-0", "sid-1", "sid-2"}

    async def test_a_join_and_a_leave_both_land(self, server, store):
        await join_room("sid-1", _join(player_id="p1"))

        await asyncio.gather(
            leave_room("sid-1"), join_room("sid-2", _join(player_id="p2"))
        )

        room = await store.get("room-1")
        assert set(room["players"]) == {"owner", "p2"}
        assert set(room["accounts"]) == {"sid-2"}

    async def test_only_one_socket_opens_a_room_id(self, server, store):
        results = await asyncio.gather(
            *(open_room(f"sid-{n}", _open(session_id="room-2")) for n in range(3))
        )

        assert sorted(map(str, results)) == ["None"] + ["Room already exists"] * 2
        await store.delete(["room-2"])

    async def test_a_permission_change_reaches_a_join_under_way(
        self, mocker, server, rooms, store
    ):
        mocker.patch.object(
            db_user_handler, "get_user", return_value=_user(Scope.ROMS_READ)
        )
        close = mocker.patch.object(
            netplay_socket_handler.socket_server, "disconnect", AsyncMock()
        )
        save = netplay_handler.set

        async def slow_set(session_id: str, room: NetplayRoom) -> int:
            rooms.permissions.return_value.can_see_rom = Mock(return_value=False)
            closing.append(asyncio.create_task(close_unplayable_rooms([1])))
            await asyncio.sleep(0.05)
            return await save(session_id, room)

        closing: list[asyncio.Task[None]] = []
        mocker.patch.object(netplay_handler, "set", slow_set)

        assert not isinstance(await join_room("sid-1", _join(player_id="p1")), str)
        await asyncio.gather(*closing)

        close.assert_awaited_once_with("sid-1")


class TestRoomIsolation:
    async def test_a_room_id_cannot_name_another_sockets_own_room(
        self, server, rooms, authorized
    ):
        await open_room("sid", _open(session_id="sid-victim"))

        server.enter_room.assert_awaited_once_with(
            "sid", netplay_module._socket_room("sid-victim")
        )

    async def test_join_refuses_a_player_id_already_seated(
        self, server, rooms, authorized
    ):
        rooms.store["room-1"] = _room()

        assert await join_room("sid-2", _join(player_id="owner")) == (
            "Player already in room"
        )

        assert rooms.store["room-1"]["players"]["owner"]["socketId"] == "sid-owner"
        server.enter_room.assert_not_awaited()

    async def test_joining_another_room_leaves_the_current_one(
        self, server, rooms, authorized
    ):
        rooms.store["room-0"] = _room()
        rooms.store["room-1"] = _room(
            players={"owner": _player("sid-owner", "Owner", "owner")}
        )
        server.sessions["sid"] = {"session_id": "room-0", "player_id": "me"}

        assert await join_room("sid", _join()) is not None

        assert "me" not in rooms.store["room-0"]["players"]
        server.leave_room.assert_awaited_once_with(
            "sid", netplay_module._socket_room("room-0")
        )

    async def test_a_malformed_max_players_falls_back_to_the_default(
        self, server, rooms, authorized
    ):
        data: Any = _open()
        data["maxPlayers"] = "lots"

        await open_room("sid", data)

        assert rooms.store["room-1"]["max_players"] == DEFAULT_MAX_PLAYERS

    async def test_stores_the_rom_id_the_gate_resolved(self, server, rooms, authorized):
        await open_room("sid", _open(game_id=f" {ROM_ID}"))

        assert rooms.store["room-1"]["game_id"] == str(ROM_ID)


class TestLoginSessionBinding:
    """Revoking a login session must close the netplay sockets it opened."""

    async def test_disconnect_forgets_the_binding(self, mocker, server, rooms):
        unbind = mocker.patch.object(
            netplay_socket_handler,
            "unbind_from_login_session",
            AsyncMock(),
        )

        await disconnect("sid")

        unbind.assert_awaited_once_with("sid")


class TestEventWiring:
    """The gates only hold if they are attached to the netplay server, not `/ws`."""

    def test_handlers_are_registered_on_the_netplay_server(self):
        handlers = netplay_socket_handler.socket_server.handlers["/"]

        assert handlers["connect"] is connect
        assert handlers["disconnect"] is disconnect
        for event in ("open-room", "join-room", "webrtc-signal"):
            assert event in handlers


class TestConnectIdentity:
    @pytest.fixture
    def authenticate(self, mocker) -> AsyncMock:
        return cast(
            AsyncMock,
            mocker.patch.object(netplay_socket_handler, "authenticate", AsyncMock()),
        )

    async def test_stores_identity_for_an_authenticated_session(
        self, server, authenticate
    ):
        user = _user(Scope.ROMS_READ)
        authenticate.return_value = user

        await connect("sid", {"HTTP_COOKIE": "c"})

        authenticate.assert_awaited_once_with("sid", {"HTTP_COOKIE": "c"})
        assert server.sessions["sid"][AUTH_USER_SESSION_KEY] == user.id

    async def test_leaves_an_anonymous_socket_unidentified(self, server, authenticate):
        authenticate.return_value = None

        await connect("sid", {})

        assert AUTH_USER_SESSION_KEY not in server.sessions.get("sid", {})

    async def test_never_refuses_the_connection(self, server, authenticate):
        authenticate.side_effect = RuntimeError("redis down")

        # socketio refuses the connection when the handler returns False.
        assert await connect("sid", {}) is None  # type: ignore[func-returns-value]


class TestClientTokenIdentity:
    """A launcher holding a client token rather than a login session."""

    @pytest.fixture(autouse=True)
    def no_session(self, mocker) -> None:
        sync_cache.flushall()
        mocker.patch.object(
            netplay_socket_handler, "authenticate", AsyncMock(return_value=None)
        )

    @pytest.fixture(autouse=True)
    def keep_tracked(self, mocker) -> MagicMock:
        """The ``_keep_token_tracked`` a connect schedules, without running it."""
        keep_tracked = MagicMock()
        mocker.patch.object(netplay_module, "fire_and_forget")
        mocker.patch.object(netplay_module, "_keep_token_tracked", keep_tracked)
        return keep_tracked

    async def _tracked(self, token_id: int) -> set[str]:
        key = netplay_token_sockets_key(token_id)
        return {as_text(member) for member in await async_cache.smembers(key)}

    async def test_stores_the_token_and_tracks_the_socket(
        self, server, admin_user: User
    ):
        token, raw = make_device_token(admin_user, None)

        await connect("sid", {"HTTP_AUTHORIZATION": f"Bearer {raw}"})

        assert server.sessions["sid"] == {
            CLIENT_TOKEN_ID_SESSION_KEY: token.id,
            CLIENT_TOKEN_HASH_SESSION_KEY: token.hashed_token,
        }
        assert await self._tracked(token.id) == {"sid"}

    async def test_acts_within_the_tokens_scopes(self, server, admin_user: User):
        _, with_roms = make_device_token(admin_user, None, scopes="roms.read")
        _, without_roms = make_device_token(admin_user, None, scopes="me.read")

        await connect("sid-1", {}, {"token": with_roms})
        await connect("sid-2", {}, {"token": without_roms})

        for sid, scopes in (("sid-1", {"roms.read"}), ("sid-2", {"me.read"})):
            identity = await netplay_module._authenticated_identity(sid)
            assert identity is not None
            assert (identity[0].id, identity[1]) == (admin_user.id, scopes)

    async def test_a_deleted_token_stops_authorizing(self, server, admin_user: User):
        token, raw = make_device_token(admin_user, None)
        await connect("sid", {}, {"token": raw})

        db_client_token_handler.delete_token(token.id, admin_user.id)

        assert await netplay_module._authenticated_identity("sid") is None

    async def test_a_regenerated_token_stops_authorizing(
        self, server, admin_user: User
    ):
        token, raw = make_device_token(admin_user, None)
        await connect("sid", {}, {"token": raw})

        db_client_token_handler.update_hashed_token(token.id, "0" * 64)

        assert await netplay_module._authenticated_identity("sid") is None

    async def test_marks_a_bound_tokens_device_as_seen(
        self, mocker, server, admin_user: User
    ):
        device = db_device_handler.add_device(
            Device(id="dev-netplay", user_id=admin_user.id, name="Handheld")
        )
        _, raw = make_device_token(admin_user, device.id)
        seen = mocker.patch.object(db_device_handler, "update_last_seen_debounced")

        await connect("sid", {}, {"token": raw})

        seen.assert_called_once_with("dev-netplay")

    async def test_ignores_an_unknown_token(self, server):
        await connect("sid", {}, {"token": "rmm_unknown"})

        assert "sid" not in server.sessions

    async def test_revoking_the_token_closes_the_socket(
        self, mocker, server, admin_user: User
    ):
        token, raw = make_device_token(admin_user, None)
        await connect("sid", {}, {"token": raw})
        close = mocker.patch.object(
            netplay_socket_handler.socket_server, "disconnect", AsyncMock()
        )

        await close_client_token_sockets([token.id])

        close.assert_awaited_once_with("sid", namespace=None)

    async def test_disconnect_forgets_the_socket(self, server, rooms, admin_user: User):
        token, raw = make_device_token(admin_user, None)
        await connect("sid", {}, {"token": raw})

        await disconnect("sid")

        assert await self._tracked(token.id) == set()

    async def test_schedules_the_tracking_refresh(
        self, server, keep_tracked, admin_user: User
    ):
        token, raw = make_device_token(admin_user, None)

        await connect("sid", {}, {"token": raw})

        keep_tracked.assert_called_once_with("sid", token.id, None)


class TestKeepTokenTracked:
    TOKEN_ID = 42

    @pytest.fixture(autouse=True)
    def socket_server(self, mocker) -> Mock:
        sync_cache.flushall()
        server = netplay_socket_handler.socket_server
        mocker.patch.object(server, "sleep", AsyncMock())
        mocker.patch.object(server.manager, "is_connected", side_effect=[True, False])
        disconnect = mocker.patch.object(server, "disconnect", AsyncMock())
        return Mock(disconnect=disconnect)

    async def test_keeps_a_long_lived_socket_revocable(self, socket_server):
        key = netplay_token_sockets_key(self.TOKEN_ID)
        await async_cache.sadd(key, "sid")
        await async_cache.expire(key, 5)

        await netplay_module._keep_token_tracked("sid", self.TOKEN_ID, None)

        assert await async_cache.ttl(key) > 60
        socket_server.disconnect.assert_not_awaited()

    async def test_closes_the_socket_once_its_token_expires(self, socket_server):
        expired = datetime.now(timezone.utc) - timedelta(seconds=1)

        await netplay_module._keep_token_tracked("sid", self.TOKEN_ID, expired)

        socket_server.disconnect.assert_awaited_once_with("sid")
