"""Client for the Arcade Database (adb.arcadeitalia.net) scraper API, by motoschifo.

The service asks clients to send one request at a time per IP, one romset per
request, and to stop on its bandwidth (509) and maintenance (503) replies, so
this client serializes its calls and pauses after either of those.
"""

import http
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final
from urllib.parse import urlparse

import httpx2
import yarl

from adapters.services.arcadedb_types import ArcadeDBGame, ArcadeDBResponse
from adapters.services.provider_http import send_request, unavailable
from adapters.services.response_validation import parse_response
from logger.logger import log
from utils.rate_limiter import ConcurrencyLimiter, RateLimiter

ARCADEDB_PROVIDER: Final = "Arcade Database"
ARCADEDB_HOST: Final = "adb.arcadeitalia.net"
ARCADEDB_BASE_URL: Final = f"https://{ARCADEDB_HOST}"
ARCADEDB_SCRAPER_URL: Final = f"{ARCADEDB_BASE_URL}/service_scraper.php"
ARCADEDB_REQUEST_TIMEOUT: Final[int] = 30

# No published rate limit, but server resources are limited.
ARCADEDB_MAX_REQUESTS_PER_SECOND: Final[float] = 1
# Pauses after a reply that says the service can't take more requests for now.
ARCADEDB_BANDWIDTH_PAUSE_SECONDS: Final[float] = 60 * 60
ARCADEDB_MAINTENANCE_PAUSE_SECONDS: Final[float] = 5 * 60
_BANDWIDTH_LIMIT_EXCEEDED: Final = 509

_rate_limiter = RateLimiter(ARCADEDB_MAX_REQUESTS_PER_SECOND)
_one_at_a_time = ConcurrencyLimiter(1)
_paused_until = 0.0


def _pause(seconds: float) -> None:
    global _paused_until
    _paused_until = max(_paused_until, time.monotonic() + seconds)


def is_arcadedb_url(url: str | None) -> bool:
    """True only if the URL's hostname is Arcade Database's own."""
    if not url:
        return False
    try:
        return urlparse(url).hostname == ARCADEDB_HOST
    except ValueError:
        return False


@asynccontextmanager
async def media_download_slot(url: str) -> AsyncIterator[None]:
    """Hold the request slot for a media download from Arcade Database.

    Its images are served by the same server as its API, so they wait their
    turn behind API calls. Other URLs pass straight through.
    """
    if not is_arcadedb_url(url):
        yield
        return

    async with _one_at_a_time:
        await _rate_limiter.acquire()
        yield


class ArcadeDBService:
    """Looks romsets up by their MAME short name."""

    def __init__(self, base_url: str | None = None) -> None:
        self.url = yarl.URL(base_url or ARCADEDB_SCRAPER_URL)

    async def query_mame(self, game_name: str) -> ArcadeDBGame | None:
        """Fetch one romset, or None when Arcade Database doesn't know it.

        Raises:
            HTTPException: A 503 when the service can't answer right now,
                including while it is paused after a 509 or a 503.
        """
        url = self.url.with_query(ajax="query_mame", game_name=game_name)
        async with _one_at_a_time:
            if time.monotonic() < _paused_until:
                raise unavailable(ARCADEDB_PROVIDER)
            await _rate_limiter.acquire()
            body = await self._get(url)
        if body is None:
            return None
        try:
            response = parse_response(
                ArcadeDBResponse, body, source=f"{ARCADEDB_PROVIDER} query_mame"
            )
        except json.JSONDecodeError as exc:
            log.error("Error decoding JSON from %s: %s", ARCADEDB_PROVIDER, exc)
            return None
        results = (response or {}).get("result") or []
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
            if res.status_code == _BANDWIDTH_LIMIT_EXCEEDED:
                log.warning(
                    "%s bandwidth limit reached, pausing requests for %ss",
                    ARCADEDB_PROVIDER,
                    ARCADEDB_BANDWIDTH_PAUSE_SECONDS,
                )
                _pause(ARCADEDB_BANDWIDTH_PAUSE_SECONDS)
                raise unavailable(ARCADEDB_PROVIDER)
            if res.status_code == http.HTTPStatus.SERVICE_UNAVAILABLE:
                log.warning(
                    "%s is unavailable, pausing requests for %ss",
                    ARCADEDB_PROVIDER,
                    ARCADEDB_MAINTENANCE_PAUSE_SECONDS,
                )
                _pause(ARCADEDB_MAINTENANCE_PAUSE_SECONDS)
                raise unavailable(ARCADEDB_PROVIDER)
            res.raise_for_status()
            return res.content
        except (httpx2.HTTPError, TimeoutError) as exc:
            log.warning(
                "Can't connect to %s", ARCADEDB_PROVIDER, extra={"exception": str(exc)}
            )
            raise unavailable(ARCADEDB_PROVIDER) from exc
