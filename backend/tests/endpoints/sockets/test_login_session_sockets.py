"""A real handshake over each transport, against the app's own socket servers."""

import asyncio
import contextlib
import json
import socket
from collections.abc import AsyncIterator

import httpx2
import pytest
import uvicorn
from main import app
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed
from websockets.typing import Origin

from handler.auth.constants import SESSION_COOKIE_NAME
from handler.auth.middleware.redis_session_middleware import RedisSessionMiddleware
from handler.redis_handler import async_cache
from handler.socket_handler import (
    SocketHandler,
    netplay_socket_handler,
    socket_handler,
)
from models.user import User

# Engine.IO and Socket.IO packets, as they are on the wire.
CONNECT = "40"
DISCONNECT = "41"
NOOP = "6"
SEPARATOR = "\x1e"


@pytest.fixture
async def url() -> AsyncIterator[str]:
    # Listening already, so a request waits for the server to start.
    listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_config=None))
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    server.should_exit = True
    server.force_exit = True
    await serving


@pytest.fixture(
    params=[
        (socket_handler, "/ws/socket.io/"),
        (netplay_socket_handler, "/netplay/socket.io/"),
    ],
    ids=["ws", "netplay"],
)
def endpoint(request, monkeypatch) -> tuple[SocketHandler, str]:
    handler, path = request.param
    # Both would start a task on this test's loop, one of them to reach a broker.
    monkeypatch.setattr(handler.socket_server, "manager_initialized", True)
    monkeypatch.setattr(handler.socket_server.eio, "start_service_task", False)
    return handler, path


@pytest.fixture
async def browser(url: str, admin_user: User) -> AsyncIterator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient(
        base_url=url, headers={"Origin": url}, timeout=10, trust_env=False
    ) as client:
        login = await client.post(
            "/api/login", auth=(admin_user.username, "test_admin_password")
        )
        assert login.status_code == 200
        yield client


async def _poll(browser: httpx2.AsyncClient, path: str, sid: str) -> list[str]:
    response = await browser.get(
        path, params={"EIO": "4", "transport": "polling", "sid": sid}
    )
    return response.text.split(SEPARATOR) if response.status_code == 200 else []


async def _open_by_polling(browser: httpx2.AsyncClient, path: str) -> str:
    """The Engine.IO id of a connected socket."""
    params = {"EIO": "4", "transport": "polling"}
    opened = await browser.get(path, params=params)
    # An open packet: its type, then JSON.
    sid = str(json.loads(opened.text[1:])["sid"])
    await browser.post(path, params={**params, "sid": sid}, content=CONNECT)
    [connected] = await _poll(browser, path, sid)
    assert connected.startswith(CONNECT)
    return sid


async def _sockets_of_session(handler: SocketHandler, session_id: str) -> int:
    key = handler._login_session_sockets_key(session_id)
    return int(await async_cache.scard(key))


async def test_revoking_a_session_closes_a_socket_opened_by_polling(
    browser: httpx2.AsyncClient, endpoint: tuple[SocketHandler, str], admin_user: User
):
    handler, path = endpoint
    sid = await _open_by_polling(browser, path)
    session_id = browser.cookies[SESSION_COOKIE_NAME]
    assert await _sockets_of_session(handler, session_id) == 1

    await RedisSessionMiddleware.clear_user_sessions(admin_user.username)

    assert DISCONNECT in await _poll(browser, path, sid)
    assert not list(handler.socket_server.manager.get_participants("/", None))


async def test_revoking_a_session_closes_a_socket_upgraded_from_polling(
    browser: httpx2.AsyncClient, endpoint: tuple[SocketHandler, str], admin_user: User
):
    handler, path = endpoint
    sid = await _open_by_polling(browser, path)
    session_id = browser.cookies[SESSION_COOKIE_NAME]
    address = f"{browser.base_url}".replace("http", "ws", 1).rstrip("/")

    async with (
        asyncio.timeout(10),
        connect(
            f"{address}{path}?EIO=4&transport=websocket&sid={sid}",
            additional_headers={"Cookie": f"{SESSION_COOKIE_NAME}={session_id}"},
            origin=Origin(browser.headers["Origin"]),
            proxy=None,
        ) as websocket,
    ):
        await websocket.send("2probe")
        assert await websocket.recv() == "3probe"
        await websocket.send("5")
        # Answered over the websocket once the upgrade is done.
        await websocket.send("40/unknown,")
        assert await websocket.recv() == NOOP
        assert str(await websocket.recv()).startswith("44/unknown,")
        assert await _sockets_of_session(handler, session_id) == 1

        await RedisSessionMiddleware.clear_user_sessions(admin_user.username)

        received = []
        with contextlib.suppress(ConnectionClosed):
            while DISCONNECT not in received:
                received.append(await websocket.recv())
    assert DISCONNECT in received
