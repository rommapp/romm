"""Failure handling shared by the metadata providers' HTTP clients."""

import asyncio
import http
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Final

import httpx2
from fastapi import HTTPException, status

from logger.logger import log
from utils.context import ctx_httpx_client
from utils.datetime import to_utc

RATE_LIMIT_BACKOFF_SECONDS: Final[float] = 2
# Bounds a provider's Retry-After so one reply can't stall a request for long.
MAX_RETRY_AFTER_SECONDS: Final[float] = 60
# Methods safe to resend when the connection drops before an answer arrives.
RESENDABLE_METHODS: Final = frozenset({"GET", "HEAD"})


def unavailable(provider: str) -> HTTPException:
    """The error a provider raises when it can't be reached."""
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=f"Can't connect to {provider}, check your internet connection",
    )


async def send_request(
    method: str, url: str, *, request_timeout: float, **kwargs: Any
) -> httpx2.Response:
    """Send a request through the shared client as RomM, following redirects, with `request_timeout` bounding the whole exchange."""
    kwargs.setdefault("follow_redirects", True)
    client = ctx_httpx_client.get()
    try:
        # httpx2 times each phase on its own, so a server trickling bytes needs this outer bound.
        async with asyncio.timeout(request_timeout):
            try:
                return await client.request(
                    method, url, timeout=request_timeout, **kwargs
                )
            except (httpx2.RemoteProtocolError, httpx2.ReadError):
                if method.upper() not in RESENDABLE_METHODS:
                    raise
            # A kept-alive connection can close just as the request goes out.
            log.debug("Connection to URL=%s dropped. Resending...", url)
            return await client.request(method, url, timeout=request_timeout, **kwargs)
    except httpx2.TimeoutException as exc:
        raise TimeoutError(str(exc)) from exc


def _retry_after_seconds(value: str | None) -> float | None:
    """Seconds to wait from a Retry-After header, in seconds or HTTP-date form."""
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        return seconds if seconds >= 0 else None
    try:
        when = to_utc(parsedate_to_datetime(value))
    except ValueError:
        return None
    return max((when - datetime.now(UTC)).total_seconds(), 0)


def _rate_limit_delay(
    exc: httpx2.HTTPStatusError,
    backoff: float,
    rate_limits: int,
    body_retry_after: Callable[[httpx2.Response], float | None] | None,
) -> float:
    """The seconds to wait before retrying a 429: what the provider asks for in its Retry-After header or its body, or else a backoff that doubles each time."""
    seconds = _retry_after_seconds(exc.response.headers.get("Retry-After"))
    if seconds is None and body_retry_after is not None:
        seconds = body_retry_after(exc.response)
    if seconds is not None:
        return min(seconds, MAX_RETRY_AFTER_SECONDS)
    return backoff * 2.0 ** (rate_limits - 1)


async def send_with_retries[T](
    send: Callable[[], Awaitable[T]],
    *,
    provider: str,
    url: str,
    attempts: int = 2,
    rate_limit_attempts: int | None = None,
    backoff: float = RATE_LIMIT_BACKOFF_SECONDS,
    retry_on_status: Callable[[httpx2.HTTPStatusError], Awaitable[bool]] | None = None,
    on_rate_limit: Callable[[float], None] | None = None,
    body_retry_after: Callable[[httpx2.Response], float | None] | None = None,
) -> T:
    """Send a request, retrying a timeout or a 429 (after its Retry-After or a doubling backoff).

    Args:
        attempts: Sends allowed against timeouts and retried error statuses.
        rate_limit_attempts: Sends allowed against 429s, `attempts` by default.
        retry_on_status: Decides whether another error status earns a retry.
        on_rate_limit: Told how long a 429 waits before it is retried.
        body_retry_after: Reads the seconds to wait from a 429 without a Retry-After.

    Raises:
        HTTPException: A 503 when the provider can't be reached.
        TimeoutError: The last attempt timed out.
        httpx2.HTTPStatusError: An error status that earns no retry.
    """
    if attempts < 1:
        raise ValueError(f"attempts must be at least 1, got {attempts}")
    if rate_limit_attempts is None:
        rate_limit_attempts = attempts
    failures = rate_limits = 0
    while True:
        try:
            return await send()
        except TimeoutError:
            failures += 1
            if failures >= attempts:
                raise
            log.debug("Request to URL=%s timed out. Retrying...", url)
        except (httpx2.TransportError, httpx2.TooManyRedirects) as exc:
            log.critical(
                "Connection error: can't connect to %s", provider, exc_info=True
            )
            raise unavailable(provider) from exc
        except httpx2.HTTPStatusError as exc:
            if exc.response.status_code == http.HTTPStatus.TOO_MANY_REQUESTS:
                rate_limits += 1
                if rate_limits >= rate_limit_attempts:
                    raise
                delay = _rate_limit_delay(exc, backoff, rate_limits, body_retry_after)
                log.warning("%s: rate limit hit, retrying after %ss", provider, delay)
                if on_rate_limit is not None:
                    on_rate_limit(delay)
                await asyncio.sleep(delay)
                continue
            failures += 1
            if (
                failures >= attempts
                or retry_on_status is None
                or not await retry_on_status(exc)
            ):
                raise
