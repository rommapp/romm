"""Client for the Arcade Database (adb.arcadeitalia.net) scraper API, by motoschifo.

The service asks for one request at a time per IP, and for clients to stop after
a 509 or 503 reply, so calls are serialized and pause after either.
"""

import http
import json
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Final
from urllib.parse import urlparse

import httpx2
import yarl

from adapters.services.arcadedb_types import ArcadeDBGame, ArcadeDBResponse
from adapters.services.provider_http import send_request, unavailable
from adapters.services.response_validation import parse_response
from handler.redis_handler import async_cache
from logger.logger import log
from utils.rate_limiter import ConcurrencyLimiter, RateLimiter

ARCADEDB_PROVIDER: Final = "Arcade Database"
ARCADEDB_HOST: Final = "adb.arcadeitalia.net"
ARCADEDB_BASE_URL: Final = f"https://{ARCADEDB_HOST}"
ARCADEDB_SCRAPER_URL: Final = f"{ARCADEDB_BASE_URL}/service_scraper.php"
ARCADEDB_REQUEST_TIMEOUT: Final[int] = 30

# The service publishes no rate limit, but its server resources are limited.
ARCADEDB_MAX_REQUESTS_PER_SECOND: Final[float] = 1
# Pauses after a reply that says the service can't take more requests for now.
ARCADEDB_BANDWIDTH_PAUSE_SECONDS: Final[float] = 60 * 60
ARCADEDB_MAINTENANCE_PAUSE_SECONDS: Final[float] = 5 * 60
_BANDWIDTH_LIMIT_EXCEEDED: Final = 509
_REFUSAL_PAUSES: Final[dict[int, tuple[str, float]]] = {
    _BANDWIDTH_LIMIT_EXCEEDED: (
        "bandwidth limit reached",
        ARCADEDB_BANDWIDTH_PAUSE_SECONDS,
    ),
    http.HTTPStatus.SERVICE_UNAVAILABLE: (
        "is unavailable",
        ARCADEDB_MAINTENANCE_PAUSE_SECONDS,
    ),
}

# Each scan job runs in its own work horse, so a pause is shared through Redis.
ARCADEDB_PAUSE_KEY: Final = "romm:arcadedb:paused"

_rate_limiter = RateLimiter(ARCADEDB_MAX_REQUESTS_PER_SECOND)
_one_at_a_time = ConcurrencyLimiter(1)


async def _pause(seconds: float) -> None:
    if await async_cache.ttl(ARCADEDB_PAUSE_KEY) < seconds:
        await async_cache.set(ARCADEDB_PAUSE_KEY, "1", ex=math.ceil(seconds))


async def is_paused() -> bool:
    """True while requests are paused after the service refused one."""
    return bool(await async_cache.exists(ARCADEDB_PAUSE_KEY))


def is_arcadedb_url(url: str | None) -> bool:
    """True only if the URL's hostname is Arcade Database's own."""
    if not url:
        return False
    try:
        return urlparse(url).hostname == ARCADEDB_HOST
    except ValueError:
        return False


async def _pause_if_refused(status_code: int) -> bool:
    """Start a pause if the reply says the service can't take more requests."""
    reason_and_seconds = _REFUSAL_PAUSES.get(status_code)
    if reason_and_seconds is None:
        return False
    reason, seconds = reason_and_seconds
    log.warning(
        "%s %s, pausing requests for %ss",
        ARCADEDB_PROVIDER,
        reason,
        seconds,
    )
    await _pause(seconds)
    return True


class ArcadeDBPausedError(httpx2.TransportError):
    """A media download was refused because requests to the service are paused."""


async def _ignore_status(status_code: int) -> bool:
    return False


@asynccontextmanager
async def media_download_slot(
    url: str,
) -> AsyncIterator[Callable[[int], Awaitable[bool]]]:
    """Hold the request slot for a media download, yielding a function to report its status to.

    Arcade Database serves its images from its API server, so they share its
    slot and pauses. Other URLs pass straight through.

    Raises:
        ArcadeDBPausedError: Requests to Arcade Database are paused.
    """
    if not is_arcadedb_url(url):
        yield _ignore_status
        return

    async with _one_at_a_time:
        if await is_paused():
            raise ArcadeDBPausedError(f"{ARCADEDB_PROVIDER} requests are paused")
        await _rate_limiter.acquire()
        yield _pause_if_refused


class ArcadeDBService:
    """Looks romsets up by their MAME short name."""

    def __init__(self, base_url: str | None = None) -> None:
        self.url = yarl.URL(base_url or ARCADEDB_SCRAPER_URL)

    async def query_mame(self, game_name: str) -> ArcadeDBGame | None:
        """Fetch one romset, or None when Arcade Database doesn't know it.

        Raises:
            HTTPException: A 503 when the service can't answer right now or sends
                an unreadable reply, including while it is paused after a 509 or
                a 503.
        """
        url = self.url.with_query(ajax="query_mame", game_name=game_name)
        async with _one_at_a_time:
            if await is_paused():
                raise unavailable(ARCADEDB_PROVIDER)
            await _rate_limiter.acquire()
            body = await self._get(url)
        if body is None:
            return None
        # An unreadable reply is a fault on the service's side, not a no-match.
        try:
            response = parse_response(
                ArcadeDBResponse, body, source=f"{ARCADEDB_PROVIDER} query_mame"
            )
        except json.JSONDecodeError as exc:
            log.error("Error decoding JSON from %s: %s", ARCADEDB_PROVIDER, exc)
            raise unavailable(ARCADEDB_PROVIDER) from exc
        if response is None:
            log.error("Unexpected reply from %s: not a JSON object", ARCADEDB_PROVIDER)
            raise unavailable(ARCADEDB_PROVIDER)
        results = response.get("result") or []
        return next(
            (game for game in results if game.get("game_name") == game_name), None
        )

    async def _get(self, url: yarl.URL) -> bytes | None:
        """The reply body, or None for a romset the service doesn't know."""
        log.debug("%s request: URL=%s", ARCADEDB_PROVIDER, url)
        try:
            res = await send_request(
                "GET", str(url), request_timeout=ARCADEDB_REQUEST_TIMEOUT
            )
            # An unknown romset is answered with a 400.
            if res.status_code in (
                http.HTTPStatus.BAD_REQUEST,
                http.HTTPStatus.NOT_FOUND,
            ):
                return None
            if await _pause_if_refused(res.status_code):
                raise unavailable(ARCADEDB_PROVIDER)
            res.raise_for_status()
            return res.content
        except (httpx2.HTTPError, TimeoutError) as exc:
            log.warning(
                "Can't connect to %s", ARCADEDB_PROVIDER, extra={"exception": str(exc)}
            )
            raise unavailable(ARCADEDB_PROVIDER) from exc
