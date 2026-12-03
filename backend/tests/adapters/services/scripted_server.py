"""A transport that plays back scripted replies, for the API client tests."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final, Literal

import httpx2

from utils.context import ctx_httpx_client

# A float is a delay that outlasts the client's timeout; DISCONNECT drops the
# connection unanswered; bytes go out as-is.
DISCONNECT: Final = "disconnect"
Reply = tuple[int, Any] | float | Literal["disconnect"]

SCRIPTED_ORIGIN: Final = "http://scripted.test"


def status_error(
    code: int, headers: dict[str, str] | None = None, body: bytes = b""
) -> httpx2.HTTPStatusError:
    """The error `raise_for_status` raises for a `code` answer."""
    request = httpx2.Request("GET", f"{SCRIPTED_ORIGIN}/")
    response = httpx2.Response(code, headers=headers, content=body, request=request)
    return httpx2.HTTPStatusError(
        f"{code} error status", request=request, response=response
    )


class ScriptedServer:
    """Answers each request with the next reply scripted for its endpoint."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.replies: dict[str, list[Reply]] = {}
        self.requests: list[httpx2.Request] = []

    def endpoint(self, name: str) -> list[httpx2.Request]:
        return [r for r in self.requests if self._endpoint_of(r) == name]

    def _endpoint_of(self, request: httpx2.Request) -> str:
        return request.url.path.removeprefix(f"{self.prefix}/")

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        await request.aread()
        self.requests.append(request)
        reply = self.replies[self._endpoint_of(request)].pop(0)
        if reply == DISCONNECT:
            raise httpx2.RemoteProtocolError(
                "Server disconnected without sending a response.", request=request
            )
        if isinstance(reply, float):
            await asyncio.sleep(reply)
            return httpx2.Response(200, json={})
        status, body = reply
        if isinstance(body, bytes):
            return httpx2.Response(status, content=body)
        return httpx2.Response(status, json=body)


@asynccontextmanager
async def scripted_server(prefix: str) -> AsyncIterator[tuple[ScriptedServer, str]]:
    """Serve `{prefix}/{endpoint}` and route the shared client to it."""
    fake = ScriptedServer(prefix)
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(fake.handle)
    ) as client:
        token = ctx_httpx_client.set(client)
        try:
            yield fake, f"{SCRIPTED_ORIGIN}{prefix}"
        finally:
            ctx_httpx_client.reset(token)
