from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, status
from pytest_mock import MockerFixture
from starlette.requests import HTTPConnection

from handler.auth.constants import SESSION_COOKIE_NAME
from utils import auth, json_module
from utils.auth import get_session_from_environ, require_unbound_token


async def test_prefers_the_session_the_middleware_attached() -> None:
    session = {"sub": "admin", "session_id": "abc"}

    assert await get_session_from_environ({"asgi.scope": {"session": session}}) == (
        session
    )


async def test_reads_the_cookies_session_and_names_it(mocker: MockerFixture) -> None:
    cache = mocker.patch.object(auth, "async_cache")
    cache.get = AsyncMock(return_value=json_module.dumps({"sub": "admin"}))

    session = await get_session_from_environ(
        {"HTTP_COOKIE": f"{SESSION_COOKIE_NAME}=abc"}
    )

    cache.get.assert_awaited_once_with("session:abc")
    assert session == {"sub": "admin", "session_id": "abc"}


async def test_a_cookie_for_a_missing_session_is_no_session(
    mocker: MockerFixture,
) -> None:
    cache = mocker.patch.object(auth, "async_cache")
    cache.get = AsyncMock(return_value=None)

    assert (
        await get_session_from_environ({"HTTP_COOKIE": f"{SESSION_COOKIE_NAME}=abc"})
        == {}
    )


def _conn(device_id: str | None) -> HTTPConnection:
    conn = HTTPConnection({"type": "http", "headers": []})
    conn.state.device_id = device_id
    return conn


def test_require_unbound_token_refuses_a_device_bound_token() -> None:
    with pytest.raises(HTTPException) as exc_info:
        require_unbound_token(_conn("deck"), "create tokens")

    assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
    assert exc_info.value.detail == "A device-bound token can't create tokens"


def test_require_unbound_token_lets_an_unbound_caller_through() -> None:
    require_unbound_token(_conn(None), "create tokens")
