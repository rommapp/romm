from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from tests.auth_helpers import hide

from endpoints.sockets import activity
from handler.activity_handler import activity_handler
from handler.database import db_device_handler, db_rom_handler, db_user_handler
from handler.socket_handler import socket_handler
from models.permission import PermEntity
from models.rom import Rom
from models.user import Role, User

SID = "sid-1"


@pytest.fixture
def sessions(mocker) -> dict[str, dict[str, Any]]:
    stored: dict[str, dict[str, Any]] = {}

    async def get_session(sid: str) -> dict[str, Any]:
        if sid not in stored:
            raise KeyError(sid)
        return dict(stored[sid])

    async def save_session(sid: str, session: dict[str, Any]) -> None:
        stored[sid] = dict(session)

    mocker.patch.object(socket_handler.socket_server, "get_session", get_session)
    mocker.patch.object(socket_handler.socket_server, "save_session", save_session)
    return stored


@pytest.fixture
def entry() -> dict[str, Any]:
    return {"user_id": 7, "device_id": "deck", "rom_id": 42}


@pytest.fixture
def build_entry(mocker, entry: dict[str, Any]):
    return mocker.patch.object(
        activity_handler, "build_entry", AsyncMock(return_value=entry)
    )


@pytest.fixture
def publish_active(mocker):
    return mocker.patch.object(activity_handler, "publish_active", AsyncMock())


@pytest.fixture
def publish_clear(mocker):
    return mocker.patch.object(activity_handler, "publish_clear", AsyncMock())


@pytest.fixture
async def signed_in(sessions, mocker) -> None:
    """User 7, an admin who owns the "deck" device."""
    await activity.store_authenticated_user(SID, 7)
    mocker.patch.object(
        db_user_handler,
        "get_user",
        return_value=User(id=7, username="player", role=Role.ADMIN, enabled=True),
    )
    mocker.patch.object(
        db_device_handler,
        "get_device",
        side_effect=lambda device_id, user_id: device_id == "deck" or None,
    )
    mocker.patch.object(
        db_rom_handler,
        "get_rom_visibility",
        side_effect=lambda rom_id: MagicMock(id=rom_id),
    )


class TestStart:
    async def test_publishes_for_the_socket_user_not_the_payload(
        self, signed_in, build_entry, publish_active, entry, sessions
    ):
        await activity.activity_start(
            SID, {"rom_id": 42, "device_id": "deck", "user_id": 99}  # type: ignore[typeddict-unknown-key]
        )

        build_entry.assert_awaited_once_with(
            user_id=7, device_id="deck", rom_id=42, preserve_started_at=False
        )
        publish_active.assert_awaited_once_with(entry)
        assert sessions[SID]["activity_user_id"] == 7
        assert sessions[SID]["activity_device_id"] == "deck"

    async def test_an_unauthenticated_socket_is_ignored(
        self, sessions, build_entry, publish_active
    ):
        await activity.activity_start(SID, {"rom_id": 42, "device_id": "deck"})

        build_entry.assert_not_awaited()
        publish_active.assert_not_awaited()

    @pytest.mark.parametrize(
        "payload",
        [
            None,
            "rom 42",
            {"device_id": "deck"},
            {"rom_id": 42},
            {"rom_id": 42, "device_id": ""},
            {"rom_id": 42, "device_id": 5},
            {"rom_id": "forty-two", "device_id": "deck"},
            {"rom_id": [42], "device_id": "deck"},
            {"rom_id": 0, "device_id": "deck"},
            {"rom_id": 42, "device_id": "x" * 256},
            {"rom_id": 42, "device_id": "\ud800"},
            {"rom_id": 42, "device_id": "not-registered"},
        ],
        ids=[
            "none",
            "not_a_dict",
            "no_rom",
            "no_device",
            "empty_device",
            "non_string_device",
            "non_numeric_rom",
            "list_rom",
            "rom_out_of_range",
            "long_device",
            "surrogate_device",
            "unregistered_device",
        ],
    )
    async def test_an_invalid_payload_is_ignored(
        self, signed_in, build_entry, publish_active, payload: Any
    ):
        await activity.activity_start(SID, payload)

        build_entry.assert_not_awaited()
        publish_active.assert_not_awaited()

    @pytest.mark.parametrize(
        "handler", [activity.activity_start, activity.activity_heartbeat]
    )
    async def test_a_hidden_rom_answers_like_a_missing_one(
        self,
        sessions,
        build_entry,
        publish_active,
        handler,
        rom: Rom,
        viewer_user: User,
    ):
        hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
        await activity.store_authenticated_user(SID, viewer_user.id)

        await handler(SID, {"rom_id": rom.id, "device_id": "web"})

        publish_active.assert_not_awaited()

    async def test_a_browser_without_a_device_is_accepted(
        self, signed_in, build_entry, publish_active
    ):
        await activity.activity_start(SID, {"rom_id": 42, "device_id": "web"})

        publish_active.assert_awaited_once()

    async def test_a_numeric_string_rom_id_is_accepted(
        self, signed_in, build_entry, publish_active
    ):
        await activity.activity_start(SID, {"rom_id": "42", "device_id": "deck"})  # type: ignore[typeddict-item]

        call = build_entry.await_args
        assert call is not None
        assert call.kwargs["rom_id"] == 42

    async def test_a_missing_rom_or_user_publishes_nothing(
        self, signed_in, build_entry, publish_active, sessions
    ):
        build_entry.return_value = None

        await activity.activity_start(SID, {"rom_id": 42, "device_id": "deck"})

        publish_active.assert_not_awaited()
        assert "activity_device_id" not in sessions[SID]


class TestHeartbeat:
    async def test_keeps_the_original_start_time(
        self, signed_in, build_entry, publish_active, entry
    ):
        await activity.activity_heartbeat(SID, {"rom_id": 42, "device_id": "deck"})

        build_entry.assert_awaited_once_with(
            user_id=7, device_id="deck", rom_id=42, preserve_started_at=True
        )
        publish_active.assert_awaited_once_with(entry)

    async def test_an_unauthenticated_socket_is_ignored(
        self, sessions, build_entry, publish_active
    ):
        await activity.activity_heartbeat(SID, {"rom_id": 42, "device_id": "deck"})

        build_entry.assert_not_awaited()

    async def test_a_missing_rom_or_user_publishes_nothing(
        self, signed_in, build_entry, publish_active
    ):
        build_entry.return_value = None

        await activity.activity_heartbeat(SID, {"rom_id": 42, "device_id": "deck"})

        publish_active.assert_not_awaited()


class TestStop:
    async def test_clears_the_named_device(self, signed_in, publish_clear):
        await activity.activity_stop(SID, {"device_id": "deck"})

        publish_clear.assert_awaited_once_with(7, "deck")

    async def test_falls_back_to_the_device_it_started_on(
        self, signed_in, build_entry, publish_active, publish_clear
    ):
        await activity.activity_start(SID, {"rom_id": 42, "device_id": "deck"})

        await activity.activity_stop(SID)

        publish_clear.assert_awaited_once_with(7, "deck")

    async def test_without_any_device_does_nothing(self, signed_in, publish_clear):
        await activity.activity_stop(SID, {})

        publish_clear.assert_not_awaited()

    async def test_an_unauthenticated_socket_is_ignored(self, sessions, publish_clear):
        await activity.activity_stop(SID, {"device_id": "deck"})

        publish_clear.assert_not_awaited()


class TestDisconnect:
    async def test_clears_the_activity_the_socket_started(
        self, signed_in, build_entry, publish_active, publish_clear
    ):
        await activity.activity_start(SID, {"rom_id": 42, "device_id": "deck"})

        await activity.activity_on_disconnect(SID)

        publish_clear.assert_awaited_once_with(7, "deck")

    async def test_a_socket_that_never_played_clears_nothing(
        self, signed_in, publish_clear
    ):
        await activity.activity_on_disconnect(SID)

        publish_clear.assert_not_awaited()

    async def test_an_unknown_socket_clears_nothing(self, sessions, publish_clear):
        await activity.activity_on_disconnect("gone")

        publish_clear.assert_not_awaited()


async def test_the_authenticated_user_is_looked_up_from_the_session(signed_in, mocker):
    user = MagicMock(id=7)
    get_user = mocker.patch.object(db_user_handler, "get_user", return_value=user)

    assert await activity.get_authenticated_user(SID) is user
    get_user.assert_called_once_with(7)


async def test_an_unauthenticated_socket_has_no_user(sessions, mocker):
    get_user = mocker.patch.object(db_user_handler, "get_user")

    assert await activity.get_authenticated_user(SID) is None
    get_user.assert_not_called()


async def test_a_disabled_account_has_no_user(signed_in, mocker):
    mocker.patch.object(
        db_user_handler, "get_user", return_value=MagicMock(id=7, enabled=False)
    )

    assert await activity.get_authenticated_user(SID) is None


@pytest.mark.parametrize(
    "event", [activity.activity_start, activity.activity_heartbeat]
)
async def test_a_disabled_account_is_not_shown_as_playing(
    signed_in, build_entry, publish_active, mocker, event
):
    mocker.patch.object(
        db_user_handler, "get_user", return_value=MagicMock(id=7, enabled=False)
    )

    await event(SID, {"rom_id": 42, "device_id": "deck"})

    build_entry.assert_not_awaited()
    publish_active.assert_not_awaited()
