import json
import time
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from endpoints.sockets import scan
from handler.auth.constants import SESSION_COOKIE_NAME
from models.user import User

SOCKET_URL = "/ws/socket.io/?EIO=4&transport=websocket"


@pytest.fixture
def queue_scan(mocker) -> AsyncMock:
    mocker.patch.object(scan, "DEV_MODE", False)
    return cast(AsyncMock, mocker.patch.object(scan, "queue_scan", AsyncMock()))


@pytest.fixture
def session_cookie(client: TestClient, admin_user: User) -> dict[str, str]:
    login = client.post("/api/login", auth=("test_admin", "test_admin_password"))
    return {"Cookie": f"{SESSION_COOKIE_NAME}={login.cookies[SESSION_COOKIE_NAME]}"}


def _receive_event(ws: WebSocketTestSession) -> list[Any]:
    while True:
        packet = ws.receive_text()
        if packet == "2":  # Engine.IO ping
            ws.send_text("3")
        elif packet.startswith("42"):
            return cast(list[Any], json.loads(packet[2:]))


def _scan(
    client: TestClient,
    headers: dict[str, str],
    auth: dict[str, str],
    queue_scan: AsyncMock,
) -> None:
    # Engine.IO refuses a websocket scope without the upgrade header.
    upgrade = {"upgrade": "websocket", "connection": "Upgrade"}
    with client.websocket_connect(SOCKET_URL, headers={**upgrade, **headers}) as ws:
        assert ws.receive_text().startswith("0")  # Engine.IO open
        ws.send_text("40" + json.dumps(auth))
        assert ws.receive_text().startswith("40")  # Socket.IO connected
        ws.send_text('42["scan",{}]')
        if not auth:
            assert _receive_event(ws) == [
                "scan:done_ko",
                "You are not authorized to run scans",
            ]
        else:
            # A queued scan sends nothing back, so wait for the handler while connected.
            deadline = time.monotonic() + 5
            while not queue_scan.await_count and time.monotonic() < deadline:
                time.sleep(0.05)


def test_the_session_cookie_alone_does_not_sign_a_socket_in(
    client: TestClient, session_cookie: dict[str, str], queue_scan: AsyncMock
):
    _scan(client, session_cookie, {}, queue_scan)

    queue_scan.assert_not_awaited()


def test_a_ticket_signs_a_socket_in_as_its_session(
    client: TestClient, session_cookie: dict[str, str], queue_scan: AsyncMock
):
    ticket = client.post("/api/auth/socket-ticket", headers=session_cookie).json()[
        "ticket"
    ]

    _scan(client, {}, {"ticket": ticket}, queue_scan)

    queue_scan.assert_awaited_once()
