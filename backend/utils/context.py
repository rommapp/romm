import ssl
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar, Token
from functools import partial
from typing import TYPE_CHECKING, TypeVar

import httpx2

from config import has_proxy_env
from utils import get_version
from utils.hltb_http import create_hltb_async_client
from utils.ssrf import (
    INTERNAL_ORIGIN_ALLOWLIST,
    install_async_ssrf_protection,
    install_sync_ssrf_protection,
    validate_url_for_http_request,
)

if TYPE_CHECKING:
    from fastapi import Request, Response

_T = TypeVar("_T")

ctx_httpx_client: ContextVar[httpx2.AsyncClient] = ContextVar("httpx_client")
ctx_hltb_client: ContextVar[httpx2.AsyncClient] = ContextVar("hltb_client")


def _validate_request_url_sync(request: httpx2.Request) -> None:
    validate_url_for_http_request(str(request.url))


async def _validate_request_url_async(
    request: httpx2.Request, allowlist: frozenset[tuple[str, int]]
) -> None:
    validate_url_for_http_request(str(request.url), allowlist=allowlist)


def _default_headers() -> dict[str, str]:
    """Name RomM to every server; a request's own User-Agent still wins."""
    return {"User-Agent": f"RomM/{get_version()}"}


def create_httpx_async_client(
    allowlist: frozenset[tuple[str, int]] = INTERNAL_ORIGIN_ALLOWLIST,
    verify: ssl.SSLContext | bool = True,
) -> httpx2.AsyncClient:
    """An SSRF-guarded client that lets only `allowlist` origins reach private addresses."""
    client = httpx2.AsyncClient(
        trust_env=has_proxy_env(),
        verify=verify,
        headers=_default_headers(),
        event_hooks={
            "request": [partial(_validate_request_url_async, allowlist=allowlist)]
        },
    )
    install_async_ssrf_protection(client, allowlist=allowlist)
    return client


def create_httpx_client() -> httpx2.Client:
    client = httpx2.Client(
        trust_env=has_proxy_env(),
        headers=_default_headers(),
        event_hooks={"request": [_validate_request_url_sync]},
    )
    install_sync_ssrf_protection(client)
    return client


@asynccontextmanager
async def set_context_var(var: ContextVar[_T], value: _T) -> AsyncGenerator[Token[_T]]:
    """Temporarily set a context variables."""
    token = var.set(value)
    try:
        yield token
    finally:
        var.reset(token)


@asynccontextmanager
async def initialize_context() -> AsyncGenerator[None]:
    """Initialize context variables."""
    async with (
        create_httpx_async_client() as httpx_client,
        set_context_var(ctx_httpx_client, httpx_client),
        create_hltb_async_client() as hltb_client,
        set_context_var(ctx_hltb_client, hltb_client),
    ):
        yield


async def set_context_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Initialize context variables in FastAPI request-response cycle.

    This middleware is needed because the context initialized during the lifespan
    process is not available in the request-response cycle.
    """
    async with (
        set_context_var(ctx_httpx_client, request.app.state.httpx_client),
        set_context_var(ctx_hltb_client, request.app.state.hltb_client),
    ):
        return await call_next(request)
