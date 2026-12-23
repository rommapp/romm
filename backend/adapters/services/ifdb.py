"""Client for the Interactive Fiction Database (ifdb.org)."""

import http
import json
from typing import Final

import httpx2
import yarl

from adapters.services.ifdb_types import (
    IfdbGame,
    IfdbSearchResponse,
    IfdbSearchResult,
)
from adapters.services.provider_http import (
    send_request,
    send_with_retries,
    unavailable,
)
from adapters.services.response_validation import parse_response
from logger.logger import log
from utils.rate_limiter import RateLimiter

IFDB_PROVIDER: Final = "IFDB"
IFDB_BASE_URL: Final = "https://ifdb.org"
IFDB_REQUEST_TIMEOUT: Final[int] = 30
IFDB_MAX_REQUEST_ATTEMPTS: Final[int] = 3

# IFDB publishes no limit, but asks clients to space their requests out.
IFDB_MAX_REQUESTS_PER_SECOND: Final[float] = 1
_rate_limiter = RateLimiter(IFDB_MAX_REQUESTS_PER_SECOND)


class IfdbService:
    """Looks games up by IFDB ID, by IFID or by title."""

    def __init__(self, base_url: str | None = None) -> None:
        self.url = yarl.URL(base_url or IFDB_BASE_URL)

    async def _request[T](self, url: yarl.URL, tp: type[T]) -> T | None:
        """The parsed reply, or None when IFDB has no such game.

        Raises:
            HTTPException: A 503 when IFDB can't be reached or keeps failing.
        """

        async def send() -> T | None:
            await _rate_limiter.acquire()
            log.debug("%s request: URL=%s", IFDB_PROVIDER, url)
            res = await send_request(
                "GET", str(url), request_timeout=IFDB_REQUEST_TIMEOUT
            )
            if res.status_code == http.HTTPStatus.NOT_FOUND:
                return None
            res.raise_for_status()
            return parse_response(
                tp, res.content, source=f"{IFDB_PROVIDER} {url.path.lstrip('/')}"
            )

        # An outage raises, so a scan keeps the match it already has.
        try:
            return await send_with_retries(
                send,
                provider=IFDB_PROVIDER,
                url=str(url),
                attempts=IFDB_MAX_REQUEST_ATTEMPTS,
            )
        except (TimeoutError, httpx2.HTTPStatusError, json.JSONDecodeError) as exc:
            log.error("Request to URL=%s failed: %s", url, exc)
            raise unavailable(IFDB_PROVIDER) from exc

    async def get_game(self, ifdb_id: str) -> IfdbGame | None:
        """Fetch a game by its IFDB ID (the site calls it a TUID)."""
        # An empty `json=` asks for a JSON reply, like the bare `json` in IFDB's docs.
        return await self._request(
            (self.url / "viewgame").with_query(json="", id=ifdb_id), IfdbGame
        )

    async def get_game_by_ifid(self, ifid: str) -> IfdbGame | None:
        """Fetch the game a story file's IFID belongs to."""
        return await self._request(
            (self.url / "viewgame").with_query(json="", ifid=ifid), IfdbGame
        )

    async def search_games(self, term: str) -> list[IfdbSearchResult]:
        """Search games by title, most relevant first; IFDB returns up to 100."""
        response = await self._request(
            (self.url / "search").with_query(json="", game="", searchfor=term),
            IfdbSearchResponse,
        )
        return (response.get("games") or []) if response else []
