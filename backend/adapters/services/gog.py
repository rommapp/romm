import http
import json
import re
from typing import Final

import aiohttp
import yarl
from aiohttp.client import ClientTimeout

from adapters.services.gog_types import (
    GogCatalogProduct,
    GogCatalogResponse,
    GogGame,
)
from adapters.services.provider_http import send_with_retries
from adapters.services.response_validation import parse_response
from logger.logger import log
from utils import get_version
from utils.context import ctx_aiohttp_session
from utils.rate_limiter import RateLimiter

# GOG publishes no limit; a 400-request run at this pace drew no 429.
GOG_MAX_REQUESTS_PER_SECOND: Final[float] = 2.0
GOG_MAX_REQUEST_ATTEMPTS: Final[int] = 3
GOG_RATE_LIMIT_BACKOFF_SECONDS: Final[float] = 5
_rate_limiter = RateLimiter(GOG_MAX_REQUESTS_PER_SECOND)

GOG_CATALOG_URL: Final[str] = "https://catalog.gog.com/v1/catalog"
GOG_GAMES_URL: Final[str] = "https://api.gog.com/v2/games"

# The catalog misses titles searched with a trademark sign, a colon or a spaced
# dash, and reads a comma as a separator between filter values. A digit grouping
# comma is dropped, since the catalog finds "40000" but not "40 000".
_UNSEARCHABLE_CHARS: Final = re.compile(r"[™®©,:]|\s[-\u2013\u2014]+(?=\s)")
_DIGIT_GROUPING_COMMA: Final = re.compile(r"(?<=\d),(?=\d{3}\b)")


class GogService:
    """Service to interact with GOG's catalog and product APIs.

    GOG documents neither API, so every failure path degrades to "no result"
    rather than aborting a scan.
    """

    def __init__(
        self,
        catalog_url: str | None = None,
        games_url: str | None = None,
    ) -> None:
        self.catalog_url = yarl.URL(catalog_url or GOG_CATALOG_URL)
        self.games_url = yarl.URL(games_url or GOG_GAMES_URL)

    async def _request[T](
        self, url: yarl.URL, tp: type[T], request_timeout: int = 120
    ) -> T | None:
        aiohttp_session = ctx_aiohttp_session.get()

        async def send() -> T | None:
            await _rate_limiter.acquire()
            log.debug("GOG API request: URL=%s, Timeout=%s", url, request_timeout)
            res = await aiohttp_session.get(
                str(url),
                headers={"user-agent": f"RomM/{get_version()}"},
                timeout=ClientTimeout(total=request_timeout),
            )
            res.raise_for_status()
            return parse_response(tp, await res.read(), source=f"GOG {url.host}")

        try:
            return await send_with_retries(
                send,
                provider="GOG",
                url=str(url),
                attempts=GOG_MAX_REQUEST_ATTEMPTS,
                backoff=GOG_RATE_LIMIT_BACKOFF_SECONDS,
            )
        except TimeoutError:
            log.debug("Request to URL=%s timed out on every attempt", url)
            return None
        except aiohttp.ClientResponseError as exc:
            # The catalog also answers 400 to some plain queries, a fault on its side.
            if exc.status in (http.HTTPStatus.NOT_FOUND, http.HTTPStatus.BAD_REQUEST):
                log.debug("GOG answered %s for URL=%s", exc.status, url)
            else:
                log.error(exc)
            return None
        except json.JSONDecodeError as exc:
            log.error("Error decoding JSON response from GOG: %s", exc)
            return None

    async def search_products(
        self, term: str, *, limit: int = 20
    ) -> list[GogCatalogProduct]:
        """Search the store catalog for games and packs, most relevant first.

        Args:
            term: The title to search for.
            limit: The most products to return.

        Returns:
            The matching products, or an empty list when the search fails.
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
        """
        url = self.games_url.joinpath(str(product_id)).with_query(locale="en-US")
        game = await self._request(url, GogGame)
        if not isinstance(game, dict):
            return None

        product = game.get("_embedded", {}).get("product", {})
        if product.get("id") != product_id:
            log.debug("GOG answered product %s for %s", product.get("id"), product_id)
            return None

        return game
