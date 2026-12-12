import http
import json
import re
from typing import Final

import httpx2
import yarl

from adapters.services.gog_types import (
    GogCatalogProduct,
    GogCatalogResponse,
    GogGame,
    GogGamesdbRelease,
)
from adapters.services.provider_http import (
    send_request,
    send_with_retries,
    unavailable,
)
from adapters.services.response_validation import parse_response
from logger.logger import log
from utils.rate_limiter import RateLimiter

# GOG publishes no rate limit; a 400-request test run at this pace got no 429.
GOG_MAX_REQUESTS_PER_SECOND: Final[float] = 2.0
GOG_MAX_REQUEST_ATTEMPTS: Final[int] = 3
GOG_RATE_LIMIT_BACKOFF_SECONDS: Final[float] = 5
_rate_limiter = RateLimiter(GOG_MAX_REQUESTS_PER_SECOND)

GOG_CATALOG_URL: Final[str] = "https://catalog.gog.com/v1/catalog"
GOG_GAMES_URL: Final[str] = "https://api.gog.com/v2/games"
# GOG Galaxy's game database, keyed here by the store's product ID.
GOG_GAMESDB_URL: Final[str] = "https://gamesdb.gog.com/platforms/gog/external_releases"

# The catalog misses a title with a trademark sign, colon or spaced dash, and a
# comma splits filter values. It finds "40000" but not "40 000".
_UNSEARCHABLE_CHARS: Final = re.compile(r"[™®©,:]|\s[-\u2013\u2014]+(?=\s)")
_DIGIT_GROUPING_COMMA: Final = re.compile(r"(?<=\d),(?=\d{3}\b)")


class GogService:
    """Client for GOG's undocumented catalog and product APIs."""

    def __init__(
        self,
        catalog_url: str | None = None,
        games_url: str | None = None,
        gamesdb_url: str | None = None,
    ) -> None:
        self.catalog_url = yarl.URL(catalog_url or GOG_CATALOG_URL)
        self.games_url = yarl.URL(games_url or GOG_GAMES_URL)
        self.gamesdb_url = yarl.URL(gamesdb_url or GOG_GAMESDB_URL)

    async def _request[T](
        self, url: yarl.URL, tp: type[T], request_timeout: int = 120
    ) -> T | None:
        async def send() -> T | None:
            await _rate_limiter.acquire()
            log.debug("GOG API request: URL=%s, Timeout=%s", url, request_timeout)
            res = await send_request("GET", str(url), request_timeout=request_timeout)
            res.raise_for_status()
            return parse_response(tp, res.content, source=f"GOG {url.host}")

        try:
            return await send_with_retries(
                send,
                provider="GOG",
                url=str(url),
                attempts=GOG_MAX_REQUEST_ATTEMPTS,
                backoff=GOG_RATE_LIMIT_BACKOFF_SECONDS,
            )
        # An outage raises, so a scan keeps the GOG match it already has.
        except TimeoutError as exc:
            log.error("Request to URL=%s timed out on every attempt", url)
            raise unavailable("GOG") from exc
        except httpx2.HTTPStatusError as exc:
            # The catalog also answers 400 to some plain queries, a fault on its side.
            code = exc.response.status_code
            if code in (http.HTTPStatus.NOT_FOUND, http.HTTPStatus.BAD_REQUEST):
                log.debug("GOG answered %s for URL=%s", code, url)
                return None
            log.error(exc)
            raise unavailable("GOG") from exc
        except json.JSONDecodeError as exc:
            log.error("Error decoding JSON response from GOG: %s", exc)
            raise unavailable("GOG") from exc

    async def search_products(
        self, term: str, *, limit: int = 20
    ) -> list[GogCatalogProduct]:
        """Search the store catalog for games and packs, most relevant first.

        Args:
            term: The title to search for.
            limit: The maximum number of products to return.

        Returns:
            The matching products, or an empty list when GOG finds none.

        Raises:
            HTTPException: A 503 when GOG can't be reached or keeps failing.
        """
        search_text = _DIGIT_GROUPING_COMMA.sub("", term)
        search_text = " ".join(_UNSEARCHABLE_CHARS.sub(" ", search_text).split())
        if not search_text:
            return []

        url = self.catalog_url.with_query(
            query=f"like:{search_text}",
            limit=limit,
            productType="in:game,pack",
            order="desc:score",
            locale="en-US",
            countryCode="US",
        )
        response = await self._request(url, GogCatalogResponse)
        return (response.get("products") or []) if response else []

    async def get_game(self, product_id: int) -> GogGame | None:
        """Fetch a product's details, including ones the catalog no longer lists.

        Returns:
            The product, or None when GOG has no product with that ID.

        Raises:
            HTTPException: A 503 when GOG can't be reached or keeps failing.
        """
        url = self.games_url.joinpath(str(product_id)).with_query(locale="en-US")
        game = await self._request(url, GogGame)
        if not isinstance(game, dict):
            return None

        product = game.get("_embedded", {}).get("product", {})
        if product.get("id") != product_id:
            log.debug(
                "GOG returned product %s when asked for %s",
                product.get("id"),
                product_id,
            )
            return None

        return game

    async def get_gamesdb_release(self, product_id: int) -> GogGamesdbRelease | None:
        """Fetch a product's entry in GOG Galaxy's game database.

        Returns:
            The release, or None when the database has no entry for the product.

        Raises:
            HTTPException: A 503 when GOG can't be reached or keeps failing.
        """
        url = self.gamesdb_url.joinpath(str(product_id))
        release = await self._request(url, GogGamesdbRelease)
        return release if isinstance(release, dict) else None
