"""Rollback and link cable rooms, against real permissions and the shared room store."""

import asyncio
import time
from collections.abc import Iterator
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from tests.auth_helpers import hide, user_headers
from tests.factories import make_platform, make_rom

from handler.database.base_handler import sync_session
from handler.redis_handler import sync_cache
from handler.socket_handler import netplay_socket_handler
from islands.netplay.endpoints import sockets as netplay_module
from islands.netplay.endpoints.sockets import (
    AUTH_USER_SESSION_KEY,
    LINK_MAX_PLAYERS,
    MAX_RELAY_BYTES,
    REJOIN_GRACE_SECONDS,
    data_message,
    disconnect,
)
from islands.netplay.endpoints.sockets import input as relay_input
from islands.netplay.endpoints.sockets import join_room, leave_room, open_room
from islands.netplay.room_store import NetplayRoom, netplay_handler
from islands.netplay.tasks import CleanupNetplayTask
from models.permission import PermAction, PermEntity, UserPermissionOverride
from models.rom import Rom
from models.user import User

BUILD = "a" * 64
OTHER_BUILD = "b" * 64
ROOM = "room-1"
REFUSED = "Not authorized to join this room"


@pytest.fixture(autouse=True)
def clean_store() -> Iterator[None]:
    sync_cache.flushall()
    yield
    sync_cache.flushall()


@pytest.fixture(autouse=True)
def grace(mocker) -> Mock:
    """The timers that free held seats, recorded instead of run."""
    scheduled = Mock(calls=[])

    def record(coro: Any) -> None:
        scheduled.calls.append(coro.cr_frame.f_locals)
        coro.close()

    mocker.patch.object(netplay_module, "fire_and_forget", side_effect=record)
    return scheduled


@pytest.fixture
def server(mocker) -> Mock:
    sessions: dict[str, dict[str, Any]] = {}

    async def get_session(sid: str, namespace: str | None = None) -> dict[str, Any]:
        return sessions.setdefault(sid, {})

    async def save_session(sid: str, session: dict[str, Any]) -> None:
        sessions[sid] = session

    socket_server = netplay_socket_handler.socket_server
    mocker.patch.object(socket_server, "get_session", side_effect=get_session)
    mocker.patch.object(socket_server, "save_session", side_effect=save_session)
    mocks = {
        name: mocker.patch.object(socket_server, name, AsyncMock())
        for name in ("enter_room", "leave_room", "emit", "disconnect", "sleep")
    }
    return Mock(sessions=sessions, **mocks)


@pytest.fixture
def gb_rom() -> Rom:
    return make_rom(make_platform("gb"), "Red")


@pytest.fixture
def gbc_rom() -> Rom:
    return make_rom(make_platform("gbc"), "Gold")


def _sign_in(server: Mock, sid: str, user: User) -> None:
    server.sessions[sid] = {AUTH_USER_SESSION_KEY: user.id}


def _data(player_id: str, rom_id: int, /, **changes: Any) -> Any:
    """An open-room or join-room payload; `password` and `maxPlayers` sit beside `extra`."""
    data: dict[str, Any] = {
        key: changes.pop(key) for key in ("password", "maxPlayers") if key in changes
    }
    data["extra"] = {
        "sessionid": ROOM,
        "userid": player_id,
        "playerId": None,
        "game_id": str(rom_id),
        "mode": "rollback",
        "core": "fceumm",
        "build": BUILD,
    } | changes
    return data


def _link(player_id: str, rom_id: int, /, **changes: Any) -> Any:
    return _data(player_id, rom_id, core="gambatte_link", link=True, **changes)


async def _stored() -> NetplayRoom:
    room = await netplay_handler.get(ROOM)
    assert room is not None
    return room


def _joined(result: Any) -> dict[str, Any]:
    assert isinstance(result, tuple), result
    error, players = cast(tuple[None, dict[str, Any]], result)
    assert error is None
    return players


@pytest.fixture
async def hosted(server, admin_user, viewer_user, rom) -> None:
    """A rollback room opened by the admin, with the viewer signed in as `guest`."""
    _sign_in(server, "host", admin_user)
    _sign_in(server, "guest", viewer_user)
    assert await open_room("host", _data("p-host", rom.id)) is None


@pytest.fixture
async def linked(server, admin_user, viewer_user, gb_rom) -> None:
    """A link room the admin opened with `gb_rom`, with the viewer signed in as `guest`."""
    _sign_in(server, "host", admin_user)
    _sign_in(server, "guest", viewer_user)
    assert await open_room("host", _link("p-host", gb_rom.id)) is None


class TestOpen:
    async def test_seats_the_opener_first(self, hosted, server, rom):
        room = await _stored()

        assert (room["mode"], room["core"], room["build"], room["link"]) == (
            "rollback",
            "fceumm",
            BUILD,
            False,
        )
        assert room["players"]["p-host"] == {
            "socketId": "host",
            "player_name": "Player p-host",
            "userid": "p-host",
            "playerId": None,
            "game_id": str(rom.id),
            "slot": 0,
            "connected": True,
        }

    async def test_peers_are_not_sent_account_ids(self, hosted, server):
        event, players = server.emit.await_args.args

        assert event == "users-updated"
        assert "user_id" not in players["p-host"]

    @pytest.mark.parametrize(
        "changes",
        [
            {"core": None},
            {"core": "../core"},
            {"core": ["fceumm"]},
            {"build": None},
            {"build": "A" * 64},
            {"build": "a" * 63},
            {"link": "yes"},
            {"player_name": "x" * 256},
            {"room_name": {"a": 1}},
            {"userid": 7},
            {"sessionid": "x" * 256},
            {"password": 1234},
        ],
        ids=str,
    )
    async def test_refuses_malformed_fields(self, server, admin_user, rom, changes):
        _sign_in(server, "host", admin_user)

        result = await open_room("host", _data("p-host", rom.id, **changes))

        assert result == "Invalid data: malformed rollback room"
        assert await netplay_handler.get_all() == {}

    async def test_a_stream_room_stores_no_rollback_fields(
        self, server, admin_user, rom
    ):
        _sign_in(server, "host", admin_user)
        data = _data("p-host", rom.id, mode="stream")

        assert await open_room("host", data) is None

        room = await _stored()
        assert set(room) == {
            "owner",
            "players",
            "peers",
            "room_name",
            "game_id",
            "domain",
            "password",
            "max_players",
        }
        assert set(room["players"]["p-host"]) == {
            "socketId",
            "player_name",
            "userid",
            "playerId",
        }


class TestJoin:
    async def test_takes_the_next_slot(self, hosted, rom):
        players = _joined(await join_room("guest", _data("p-guest", rom.id)))

        assert [players[p]["slot"] for p in ("p-host", "p-guest")] == [0, 1]
        assert players["p-guest"]["game_id"] == str(rom.id)

    async def test_reuses_the_lowest_free_slot(self, hosted, server, rom, editor_user):
        _joined(await join_room("guest", _data("p-guest", rom.id)))
        _sign_in(server, "third", editor_user)
        await leave_room("host")

        players = _joined(await join_room("third", _data("p-third", rom.id)))

        assert players["p-third"]["slot"] == 0
        assert (await _stored())["owner"] == "guest"

    @pytest.mark.parametrize(
        "changes",
        [
            {"build": OTHER_BUILD},
            {"core": "nestopia"},
            {"core": None, "build": None, "mode": None},
        ],
        ids=["build", "core", "stream-client"],
    )
    async def test_refuses_a_different_build(self, hosted, rom, changes):
        result = await join_room("guest", _data("p-guest", rom.id, **changes))

        assert result == "Different emulator build"
        assert list((await _stored())["players"]) == ["p-host"]

    async def test_a_rollback_client_cannot_join_a_stream_room(
        self, server, admin_user, viewer_user, rom
    ):
        _sign_in(server, "host", admin_user)
        _sign_in(server, "guest", viewer_user)
        await open_room("host", _data("p-host", rom.id, mode="stream"))

        result = await join_room("guest", _data("p-guest", rom.id))

        assert result == "Different emulator build"

    async def test_refuses_oversized_fields(self, hosted, rom):
        data = _data("p-guest", rom.id, player_name="x" * 256)

        result = await join_room("guest", data)

        assert result == "Invalid data: malformed rollback room"


class TestPassword:
    @pytest.fixture
    async def locked(self, server, admin_user, viewer_user, rom) -> None:
        _sign_in(server, "host", admin_user)
        _sign_in(server, "guest", viewer_user)
        data = _data("p-host", rom.id, password="s3cret")
        assert await open_room("host", data) is None

    async def test_does_not_admit_a_guest_without_an_account(self, locked, rom):
        data = _data("p-guest", rom.id, password="s3cret")

        assert await join_room("anonymous", data) == REFUSED

    async def test_does_not_admit_a_user_the_rom_is_hidden_from(
        self, locked, rom, viewer_user
    ):
        hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
        data = _data("p-guest", rom.id, password="s3cret")

        assert await join_room("guest", data) == REFUSED

    async def test_is_still_needed_by_a_user_who_sees_the_rom(self, locked, rom):
        assert await join_room("guest", _data("p-guest", rom.id)) == (
            "Incorrect password"
        )
        data = _data("p-guest", rom.id, password="s3cret")
        _joined(await join_room("guest", data))


class TestLink:
    async def test_each_player_brings_their_own_game(self, linked, gb_rom, gbc_rom):
        players = _joined(await join_room("guest", _link("p-guest", gbc_rom.id)))

        assert players["p-host"]["game_id"] == str(gb_rom.id)
        assert players["p-guest"]["game_id"] == str(gbc_rom.id)

    async def test_holds_two_players(self, linked, gb_rom):
        assert (await _stored())["max_players"] == LINK_MAX_PLAYERS

    async def test_hidden_and_missing_games_answer_alike(
        self, linked, gb_rom, gbc_rom, viewer_user
    ):
        """Whichever of the two games is out of reach, the joiner is told the same."""
        assert await join_room("guest", _link("p-guest", 999999)) == REFUSED

        hide(PermEntity.ROMS, gbc_rom.id, user_id=viewer_user.id)
        assert await join_room("guest", _link("p-guest", gbc_rom.id)) == REFUSED

    async def test_the_joiner_must_see_the_hosts_game(
        self, linked, gb_rom, gbc_rom, viewer_user
    ):
        hide(PermEntity.ROMS, gb_rom.id, user_id=viewer_user.id)

        assert await join_room("guest", _link("p-guest", gbc_rom.id)) == REFUSED

    async def test_the_host_must_see_the_joiners_game(
        self, server, gb_rom, gbc_rom, admin_user, viewer_user
    ):
        _sign_in(server, "host", viewer_user)
        _sign_in(server, "guest", admin_user)
        with sync_session.begin() as session:
            for action in (PermAction.READ, PermAction.WRITE):
                session.add(
                    UserPermissionOverride(
                        user_id=viewer_user.id,
                        entity=PermEntity.EMULATION,
                        action=action,
                        granted=True,
                    )
                )
        assert await open_room("host", _link("p-host", gb_rom.id)) is None
        hide(PermEntity.ROMS, gbc_rom.id, user_id=viewer_user.id)

        assert await join_room("guest", _link("p-guest", gbc_rom.id)) == REFUSED

    async def test_only_games_the_core_can_link(self, linked, server, rom, admin_user):
        refusal = "This game cannot use a link cable"

        assert await join_room("guest", _link("p-guest", rom.id)) == refusal

        _sign_in(server, "other", admin_user)
        data = _link("p-other", rom.id, sessionid="room-2")
        assert await open_room("other", data) == refusal


class TestReconnect:
    @pytest.fixture
    async def dropped(self, hosted, server, rom) -> None:
        _joined(await join_room("guest", _data("p-guest", rom.id)))
        await disconnect("guest")

    async def test_a_dropped_player_keeps_the_seat(self, dropped, server, grace):
        players = server.emit.await_args.args[1]

        assert players["p-guest"]["connected"] is False
        assert players["p-guest"]["slot"] == 1
        assert [call["sid"] for call in grace.calls] == ["guest"]

    @pytest.mark.parametrize("player_id", ["p-guest", "p-reloaded"])
    async def test_comes_back_to_the_same_slot(
        self, dropped, server, rom, viewer_user, editor_user, player_id
    ):
        _sign_in(server, "third", editor_user)
        assert (
            _joined(await join_room("third", _data("p-third", rom.id)))["p-third"][
                "slot"
            ]
            == 2
        )
        _sign_in(server, "guest-2", viewer_user)

        players = _joined(await join_room("guest-2", _data(player_id, rom.id)))

        assert len(players) == 3
        assert players[player_id]["slot"] == 1
        assert players[player_id]["connected"] is True
        server.disconnect.assert_not_awaited()

    async def test_the_grace_period_spares_a_player_who_returned(
        self, dropped, server, rom, viewer_user
    ):
        _sign_in(server, "guest-2", viewer_user)
        await join_room("guest-2", _data("p-guest", rom.id))

        await netplay_module._free_held_seat("guest", ROOM, "p-guest")

        assert "p-guest" in (await _stored())["players"]

    async def test_the_grace_period_frees_the_seat(self, dropped, server):
        await netplay_module._free_held_seat("guest", ROOM, "p-guest")

        server.sleep.assert_awaited_once_with(REJOIN_GRACE_SECONDS)
        assert list((await _stored())["players"]) == ["p-host"]
        assert list(server.emit.await_args.args[1]) == ["p-host"]

    async def test_another_user_cannot_take_the_seat(
        self, dropped, server, rom, editor_user
    ):
        _sign_in(server, "third", editor_user)

        result = await join_room("third", _data("p-guest", rom.id))

        assert result == "Player already in room"

    async def test_replaces_a_socket_not_yet_known_to_be_dead(
        self, hosted, server, rom, admin_user
    ):
        _sign_in(server, "host-2", admin_user)

        players = _joined(await join_room("host-2", _data("p-host", rom.id)))
        await disconnect("host")

        assert players["p-host"]["slot"] == 0
        server.disconnect.assert_awaited_once_with("host")
        room = await _stored()
        assert room["owner"] == "host-2"
        assert room["players"]["p-host"]["connected"] is True

    async def test_leaving_on_purpose_frees_the_seat(self, hosted, rom, grace):
        _joined(await join_room("guest", _data("p-guest", rom.id)))

        await leave_room("guest")

        assert list((await _stored())["players"]) == ["p-host"]
        assert grace.calls == []

    async def test_a_dropped_stream_player_leaves_at_once(
        self, server, admin_user, rom, grace
    ):
        _sign_in(server, "host", admin_user)
        await open_room("host", _data("p-host", rom.id, mode="stream"))

        await disconnect("host")

        assert await netplay_handler.get(ROOM) is None
        assert grace.calls == []

    async def test_cleanup_frees_seats_no_worker_was_left_to_free(self, hosted, mocker):
        await disconnect("host")
        await CleanupNetplayTask().run()
        assert await netplay_handler.get(ROOM) is not None

        later = time.time() + REJOIN_GRACE_SECONDS + 1
        mocker.patch("islands.netplay.tasks.time.time", return_value=later)
        await CleanupNetplayTask().run()

        assert await netplay_handler.get(ROOM) is None


class TestRaces:
    @pytest.fixture(autouse=True)
    def slow_store(self, mocker) -> None:
        """Yield between each read and write, as a real Redis round trip does."""
        get, set_ = netplay_handler.get, netplay_handler.set

        async def slow_get(room_id: str) -> NetplayRoom | None:
            room = await get(room_id)
            await asyncio.sleep(0.01)
            return room

        async def slow_set(room_id: str, room: NetplayRoom) -> int:
            await asyncio.sleep(0.01)
            return await set_(room_id, room)

        mocker.patch.object(netplay_handler, "get", slow_get)
        mocker.patch.object(netplay_handler, "set", slow_set)

    async def test_simultaneous_joins_get_their_own_slots(
        self, hosted, server, rom, viewer_user
    ):
        sids = ["guest", "guest-2", "guest-3", "guest-4"]
        for sid in sids:
            _sign_in(server, sid, viewer_user)

        results = await asyncio.gather(
            *(join_room(sid, _data(f"p-{sid}", rom.id)) for sid in sids)
        )

        assert results.count("Room is full") == 1
        players = (await _stored())["players"]
        assert sorted(player["slot"] for player in players.values()) == [0, 1, 2, 3]

    async def test_a_join_survives_a_simultaneous_leave(self, hosted, rom):
        await asyncio.gather(
            join_room("guest", _data("p-guest", rom.id)), leave_room("host")
        )

        room = await netplay_handler.get(ROOM)
        assert room is None or list(room["players"]) == ["p-guest"]

    async def test_one_of_two_simultaneous_opens_wins(
        self, server, admin_user, editor_user, rom
    ):
        _sign_in(server, "a", admin_user)
        _sign_in(server, "b", editor_user)

        results = await asyncio.gather(
            open_room("a", _data("p-a", rom.id)), open_room("b", _data("p-b", rom.id))
        )

        assert sorted(results, key=str) == [None, "Room already exists"]
        assert len((await _stored())["players"]) == 1


class TestRelay:
    async def test_binary_input_passes_through(self, hosted, server):
        packet = bytes(range(256))

        await relay_input("host", packet)

        server.emit.assert_awaited_with(
            "input", packet, room=netplay_module._socket_room(ROOM), skip_sid="host"
        )

    @pytest.mark.parametrize(
        "payload",
        [
            b"x" * (MAX_RELAY_BYTES + 1),
            "x" * (MAX_RELAY_BYTES + 1),
            {"data": [b"x" * MAX_RELAY_BYTES]},
            [0] * (MAX_RELAY_BYTES + 1),
            {"x" * (MAX_RELAY_BYTES + 1): 1},
        ],
        ids=["binary", "text", "nested", "list", "key"],
    )
    @pytest.mark.parametrize("relay", [relay_input, data_message])
    async def test_drops_an_oversized_payload(self, hosted, server, relay, payload):
        server.emit.reset_mock()

        await relay("host", payload)

        server.emit.assert_not_awaited()

    async def test_a_stream_room_keeps_its_own_limit(self, server, admin_user, rom):
        _sign_in(server, "host", admin_user)
        await open_room("host", _data("p-host", rom.id, mode="stream"))
        payload = {"state": b"x" * (MAX_RELAY_BYTES + 1)}

        await data_message("host", payload)

        assert server.emit.await_args.args == ("data-message", payload)

    async def test_a_relay_reads_nothing_from_redis(self, hosted, server, mocker):
        get = mocker.patch.object(netplay_handler, "get", AsyncMock())

        await relay_input("host", b"x")

        get.assert_not_awaited()
        server.emit.assert_awaited()


class TestListing:
    def _rooms(self, client: Any, user: User, rom_id: int) -> dict[str, Any]:
        response = client.get(
            f"/api/netplay/list?game_id={rom_id}", headers=user_headers(user)
        )
        assert response.status_code == 200
        return cast(dict[str, Any], response.json())

    async def test_describes_a_rollback_room(self, hosted, client, viewer_user, rom):
        room = self._rooms(client, viewer_user, rom.id)[ROOM]

        assert (room["mode"], room["core"], room["link"]) == (
            "rollback",
            "fceumm",
            False,
        )

    async def test_leaves_out_a_room_everyone_dropped_from(
        self, hosted, client, viewer_user, rom
    ):
        await disconnect("host")

        assert self._rooms(client, viewer_user, rom.id) == {}

    async def test_offers_a_link_room_to_another_linkable_game(
        self, linked, client, viewer_user, gbc_rom, rom
    ):
        room = self._rooms(client, viewer_user, gbc_rom.id)[ROOM]

        assert (room["core"], room["link"]) == ("gambatte_link", True)
        assert self._rooms(client, viewer_user, rom.id) == {}

    async def test_hides_a_link_room_whose_game_is_hidden(
        self, linked, client, viewer_user, gb_rom, gbc_rom
    ):
        hide(PermEntity.ROMS, gb_rom.id, user_id=viewer_user.id)

        assert self._rooms(client, viewer_user, gbc_rom.id) == {}
