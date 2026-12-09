"""A stand-in for RetroAchievements Connect `login2`, answering with RA's own reply shapes."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx2

RA_USER = "Alice_RA"
RA_TOKEN = "connect-tok-123"  # nosec B105
RA_PASSWORD = "hunter2-pw-secret"  # nosec B105

# The reply RAWeb gives for a wrong password, an unknown user, a banned or
# spam account and an account without a password alike.
INVALID_CREDENTIALS: dict[str, Any] = {
    "Success": False,
    "Status": 401,
    "Code": "invalid_credentials",
    "Error": "Invalid user/password combination. Please try again.",
}
UNVERIFIED_EMAIL: dict[str, Any] = {
    "Success": False,
    "Status": 403,
    "Code": "access_denied",
    "Error": "Access denied. Please verify your email address.",
}


def success(user: str = RA_USER, token: str = RA_TOKEN) -> dict[str, Any]:
    """A login2 success, with the fields RomM ignores filled in."""
    return {
        "Success": True,
        "User": user,
        "AvatarUrl": f"https://media.retroachievements.org/UserPic/{user}.png",
        "Token": token,
        "Score": 1234,
        "SoftcoreScore": 56,
        "Messages": 0,
        "Permissions": 1,
        "AccountType": "Registered",
        "AvatarUpdatedAt": None,
    }


class RAConnectStub:
    """Answers each request with the next of `replies`; keeps every request."""

    def __init__(self) -> None:
        self.replies: list[httpx2.Response | Exception] = []
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def form(self, index: int = 0) -> dict[str, list[str]]:
        """The form body of one request."""
        return parse_qs(self.requests[index].content.decode())


def json_reply(body: Any, status: int = 200) -> httpx2.Response:
    return httpx2.Response(status, json=body)


@contextmanager
def ra_connect(*replies: httpx2.Response | Exception) -> Iterator[RAConnectStub]:
    """Send `ra_login`'s requests to a stub RA answering `replies` in order.

    Patched on the handler, since a request through the app swaps the shared
    client's context var for its own.
    """
    stub = RAConnectStub()
    stub.replies = list(replies)
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(stub))
    with patch("adapters.services.provider_http.ctx_httpx_client") as ctx:
        ctx.get.return_value = client
        yield stub
