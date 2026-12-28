"""A real handshake over each transport, against the app's own socket servers."""

import asyncio
import contextlib
import json
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx2
import pytest
import uvicorn
from main import app
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed
from websockets.typing import Origin

from endpoints.sockets import activity
from handler.auth.constants import SESSION_COOKIE_NAME
from handler.auth.middleware.redis_session_middleware import RedisSessionMiddleware
from handler.database import db_user_handler
from handler.redis_handler import async_cache
from handler.socket_handler import (
    ADMIN_ROOM,
    SocketHandler,
    netplay_socket_handler,
    socket_handler,
    user_room,
)
from islands.netplay.endpoints import sockets as netplay_sockets
from models.user import Role, User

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


async def _handshake_by_polling(
    browser: httpx2.AsyncClient, path: str
) -> tuple[str, Callable[[], Awaitable[object]]]:
    """The Engine.IO id of an opened socket, and the call that connects it."""
    params = {"EIO": "4", "transport": "polling"}
    opened = await browser.get(path, params=params)
    # An open packet: its type, then JSON.
    sid = str(json.loads(opened.text[1:])["sid"])
    return sid, lambda: browser.post(
        path, params={**params, "sid": sid}, content=CONNECT
    )


async def _open_by_polling(browser: httpx2.AsyncClient, path: str) -> str:
    """The Engine.IO id of a connected socket."""
    sid, connect_socket = await _handshake_by_polling(browser, path)
    await connect_socket()
    [connected] = await _poll(browser, path, sid)
    assert connected.startswith(CONNECT)
    return sid


def _websocket(
    browser: httpx2.AsyncClient, path: str, sid: str | None = None
) -> connect:
    """A websocket with the browser's cookie, upgrading the socket ``sid`` if given."""
    address = f"{browser.base_url}".replace("http", "ws", 1).rstrip("/")
    upgrade = f"&sid={sid}" if sid else ""
    return connect(
        f"{address}{path}?EIO=4&transport=websocket{upgrade}",
        additional_headers={
            "Cookie": f"{SESSION_COOKIE_NAME}={browser.cookies[SESSION_COOKIE_NAME]}"
        },
        origin=Origin(browser.headers["Origin"]),
        proxy=None,
    )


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

    async with asyncio.timeout(10), _websocket(browser, path, sid) as websocket:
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


class _Pause:
    """Holds a socket's connect handler just before or after it is bound."""

    def __init__(self, handler: SocketHandler, when: str, monkeypatch) -> None:
        self.reached = asyncio.Event()
        self.over = asyncio.Event()
        self.connected = asyncio.Event()
        self.sid = ""
        bind = handler.bind_to_login_session
        handle_connect = handler.socket_server._handle_connect

        async def paused_bind(sid: str, session_id: str) -> bool:
            self.sid = sid
            if when == "before binding":
                await self._hold()
                return await bind(sid, session_id)
            bound = await bind(sid, session_id)
            await self._hold()
            return bound

        async def watched_connect(*args: Any) -> None:
            await handle_connect(*args)
            self.connected.set()

        monkeypatch.setattr(handler, "bind_to_login_session", paused_bind)
        monkeypatch.setattr(handler.socket_server, "_handle_connect", watched_connect)

    async def _hold(self) -> None:
        self.reached.set()
        await self.over.wait()


async def _change_account(
    change: str, browser: httpx2.AsyncClient, user: User, admin: tuple[str, str]
) -> None:
    if change == "logout":
        response = await browser.post("/api/logout")
    elif change == "delete":
        response = await _as_admin(browser, admin, "DELETE", user)
    else:
        fields = {
            "demotion": {"role": "user"},
            "disabling": {"enabled": "false"},
            "password change": {"password": "another_password"},
        }
        response = await _as_admin(browser, admin, "PUT", user, data=fields[change])
    assert response.status_code == 200, response.text


async def _as_admin(
    browser: httpx2.AsyncClient,
    admin: tuple[str, str],
    method: str,
    user: User,
    **kwargs: Any,
) -> httpx2.Response:
    # Without the browser's cookie, which would sign the request in as the user.
    async with httpx2.AsyncClient(
        base_url=browser.base_url, auth=admin, timeout=10, trust_env=False
    ) as client:
        return await client.request(method, f"/api/users/{user.id}", **kwargs)


@pytest.fixture
def other_admin(admin_user: User) -> tuple[str, str]:
    db_user_handler.add_user(
        User(
            username="other_admin",
            hashed_password=admin_user.hashed_password,
            role=Role.ADMIN,
        )
    )
    return "other_admin", "test_admin_password"


@pytest.mark.parametrize("when", ["before binding", "after binding"])
@pytest.mark.parametrize("transport", ["polling", "websocket"])
@pytest.mark.parametrize(
    "change", ["demotion", "disabling", "password change", "logout", "delete"]
)
async def test_a_change_made_while_a_socket_connects_reaches_it(
    browser: httpx2.AsyncClient,
    endpoint: tuple[SocketHandler, str],
    admin_user: User,
    other_admin: tuple[str, str],
    monkeypatch,
    change: str,
    transport: str,
    when: str,
):
    handler, path = endpoint
    manager = handler.socket_server.manager
    pause = _Pause(handler, when, monkeypatch)

    async with asyncio.timeout(20), contextlib.AsyncExitStack() as stack:
        if transport == "polling":
            _, connect_socket = await _handshake_by_polling(browser, path)
            connecting = asyncio.ensure_future(connect_socket())
        else:
            websocket = await stack.enter_async_context(_websocket(browser, path))
            connecting = asyncio.ensure_future(websocket.send(CONNECT))
        await pause.reached.wait()
        await _change_account(change, browser, admin_user, other_admin)
        pause.over.set()
        await pause.connected.wait()
        await connecting

        rooms = set(manager.get_rooms(pause.sid, "/") or [])
        session = await handler.get_session(pause.sid)
        connected = manager.is_connected(pause.sid, "/")

    assert ADMIN_ROOM not in rooms
    if change != "demotion":
        assert user_room(admin_user.id) not in rooms
        # A socket the change came too early to close stays, but as a guest's.
        assert not connected or not (
            {activity.AUTH_USER_SESSION_KEY, netplay_sockets.AUTH_USER_SESSION_KEY}
            & session.keys()
        )
