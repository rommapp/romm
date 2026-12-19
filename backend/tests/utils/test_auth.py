import pytest
from fastapi import HTTPException, status
from starlette.requests import HTTPConnection

from handler.redis_handler import async_cache
from utils import json_module
from utils.auth import (
    get_session_from_ticket,
    issue_socket_ticket,
    require_unbound_token,
)


async def _store_session(session_id: str, **session: str) -> None:
    await async_cache.set(f"session:{session_id}", json_module.dumps(session))


async def test_a_ticket_names_its_login_session():
    await _store_session("abc", iss="romm:auth", sub="admin")
    ticket = await issue_socket_ticket("abc")

    assert await get_session_from_ticket({"ticket": ticket}) == {
        "iss": "romm:auth",
        "sub": "admin",
        "session_id": "abc",
    }


async def test_a_ticket_works_once():
    await _store_session("abc", iss="romm:auth", sub="admin")
    ticket = await issue_socket_ticket("abc")

    await get_session_from_ticket({"ticket": ticket})

    assert await get_session_from_ticket({"ticket": ticket}) == {}


async def test_a_ticket_for_a_revoked_session_is_no_session():
    ticket = await issue_socket_ticket("gone")

    assert await get_session_from_ticket({"ticket": ticket}) == {}


@pytest.mark.parametrize(
    "auth_payload", [None, {}, {"ticket": ""}, {"ticket": 3}, {"ticket": "unknown"}]
)
async def test_a_handshake_without_a_valid_ticket_is_no_session(auth_payload):
    assert await get_session_from_ticket(auth_payload) == {}


def _conn(device_id: str | None) -> HTTPConnection:
    conn = HTTPConnection({"type": "http", "headers": []})
    conn.state.device_id = device_id
    return conn


def test_require_unbound_token_refuses_a_device_bound_token():
    with pytest.raises(HTTPException) as exc_info:
        require_unbound_token(_conn("deck"), "create tokens")

    assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
    assert exc_info.value.detail == "A device-bound token can't create tokens"


def test_require_unbound_token_lets_an_unbound_caller_through():
    require_unbound_token(_conn(None), "create tokens")
