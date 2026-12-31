import http
import itertools
import json
from collections.abc import AsyncIterator, Collection, Generator
from typing import Literal

import httpx2
import yarl

from adapters.services.provider_http import send_request
from adapters.services.response_validation import parse_response
from adapters.services.steamgriddb_types import (
    SGDBDimension,
    SGDBGame,
    SGDBGrid,
    SGDBGridList,
    SGDBHero,
    SGDBHeroDimension,
    SGDBHeroList,
    SGDBMime,
    SGDBResponse,
    SGDBStyle,
    SGDBTag,
    SGDBType,
)
from config import STEAMGRIDDB_API_KEY
from exceptions.endpoint_exceptions import SGDBInvalidAPIKeyException
from logger.logger import log


class SteamGridDBAuth(httpx2.Auth):
    """SteamGridDB API authentication mechanism."""

    def auth_flow(
        self, request: httpx2.Request
    ) -> Generator[httpx2.Request, httpx2.Response]:
        request.headers["Authorization"] = f"Bearer {STEAMGRIDDB_API_KEY}"
        yield request


class SteamGridDBService:
    """Service to interact with the SteamGridDB API.

    Reference: https://www.steamgriddb.com/api/v2
    """

    def __init__(
        self,
        base_url: str | None = None,
    ) -> None:
        self.url = yarl.URL(base_url or "https://www.steamgriddb.com/api/v2")

    async def _request[T](
        self, url: str, tp: type[T], request_timeout: int = 120
    ) -> T | None:
        """Send a request to the API.

        Returns:
            The decoded reply, or None when SteamGridDB has nothing for the request.

        Raises:
            HTTPException: A 401 when SteamGridDB rejects the API key.
            httpx2.HTTPStatusError: SteamGridDB answered with an error, such as a rate limit.
            json.JSONDecodeError: The reply is not JSON.
        """
        # /api/v2/<resource>/<lookup>/<id or term>: the id or term is left out.
        source = "SteamGridDB " + "/".join(yarl.URL(url).parts[3:5])
        log.debug(
            "API request: URL=%s, Timeout=%s",
            url,
            request_timeout,
        )
        try:
            res = await send_request(
                "GET",
                url,
                auth=SteamGridDBAuth(),
                request_timeout=request_timeout,
            )
            res.raise_for_status()
            return parse_response(tp, res.content, source=source)
        except httpx2.HTTPStatusError as exc:
            status_code = exc.response.status_code
            log.warning(f"Request failed with status {status_code} for URL: {url}")
            if status_code == http.HTTPStatus.UNAUTHORIZED:
                log.warning("Invalid API key or unauthorized access.")
                raise SGDBInvalidAPIKeyException from exc
            if status_code in (http.HTTPStatus.NOT_FOUND, http.HTTPStatus.BAD_REQUEST):
                return None
            raise
        except json.decoder.JSONDecodeError as exc:
            log.error(
                "Failed to decode JSON response from SteamGridDB: %s",
                str(exc),
            )
            raise

    async def get_grids_for_game(
        self,
        game_id: int,
        *,
        styles: Collection[SGDBStyle] | None = None,
        dimensions: Collection[SGDBDimension] | None = None,
        mimes: Collection[SGDBMime] | None = None,
        types: Collection[SGDBType] | None = None,
        any_of_tags: Collection[SGDBTag] | None = None,
        is_nsfw: bool | Literal["any"] | None = None,
        is_humor: bool | Literal["any"] | None = None,
        is_epilepsy: bool | Literal["any"] | None = None,
        limit: int | None = None,
        page_number: int | None = None,
    ) -> SGDBGridList:
        """Retrieve grids by game ID.

        Reference: https://www.steamgriddb.com/api/v2#tag/GRIDS/operation/getGridsByGameId
        """
        params: dict[str, list[str]] = {}
        if styles:
            params["styles"] = [",".join(styles)]
        if dimensions:
            params["dimensions"] = [",".join(dimensions)]
        if mimes:
            params["mimes"] = [",".join(mimes)]
        if types:
            params["types"] = [",".join(types)]
        if any_of_tags:
            params["oneoftag"] = [",".join(any_of_tags)]
        if is_nsfw is not None:
            params["nsfw"] = [str(is_nsfw).lower()]
        if is_humor is not None:
            params["humor"] = [str(is_humor).lower()]
        if is_epilepsy is not None:
            params["epilepsy"] = [str(is_epilepsy).lower()]
        if limit is not None:
            params["limit"] = [str(limit)]
        if page_number is not None:
            params["page"] = [str(page_number)]

        base_url = self.url.joinpath("grids/game", str(game_id))
        url = base_url.with_query(**params) if params else base_url
        response = await self._request(str(url), SGDBGridList)
        if not response:
            return SGDBGridList(
                page=0,
                total=0,
                limit=limit or 50,
                data=[],
            )
        return response

    async def iter_grids_for_game(
        self,
        game_id: int,
        *,
        styles: Collection[SGDBStyle] | None = None,
        dimensions: Collection[SGDBDimension] | None = None,
        mimes: Collection[SGDBMime] | None = None,
        types: Collection[SGDBType] | None = None,
        any_of_tags: Collection[SGDBTag] | None = None,
        is_nsfw: bool | Literal["any"] | None = None,
        is_humor: bool | Literal["any"] | None = None,
        is_epilepsy: bool | Literal["any"] | None = None,
    ) -> AsyncIterator[SGDBGrid]:
        """Iterate through grids by game ID.

        Reference: https://www.steamgriddb.com/api/v2#tag/GRIDS/operation/getGridsByGameId
        """
        page_size = 50  # Maximum page size for this endpoint.
        offset = 0

        for page_number in itertools.count(start=0):
            response = await self.get_grids_for_game(
                game_id,
                styles=styles,
                dimensions=dimensions,
                mimes=mimes,
                types=types,
                any_of_tags=any_of_tags,
                is_nsfw=is_nsfw,
                is_humor=is_humor,
                is_epilepsy=is_epilepsy,
                limit=page_size,
                page_number=page_number,
            )
            results = response["data"]
            for result in results:
                yield result

            offset += len(results)
            if len(results) < page_size or offset >= response["total"]:
                break

    async def get_heroes_for_game(
        self,
        game_id: int,
        *,
        dimensions: Collection[SGDBHeroDimension] | None = None,
        types: Collection[SGDBType] | None = None,
        is_nsfw: bool | Literal["any"] | None = None,
        is_humor: bool | Literal["any"] | None = None,
        is_epilepsy: bool | Literal["any"] | None = None,
    ) -> list[SGDBHero]:
        """Retrieve the first page of heroes by game ID, best scored first.

        Reference: https://www.steamgriddb.com/api/v2#tag/HEROES/operation/getHeroesByGameId
        """
        params: dict[str, str] = {}
        if dimensions:
            params["dimensions"] = ",".join(dimensions)
        if types:
            params["types"] = ",".join(types)
        for name, value in (
            ("nsfw", is_nsfw),
            ("humor", is_humor),
            ("epilepsy", is_epilepsy),
        ):
            if value is not None:
                params[name] = str(value).lower()

        url = self.url.joinpath("heroes/game", str(game_id)).with_query(params)
        response = await self._request(str(url), SGDBHeroList)
        return response["data"] if response else []

    async def search_games(self, term: str) -> list[SGDBGame]:
        """Search for games by name.

        Reference: https://www.steamgriddb.com/api/v2#tag/SEARCH/operation/searchGrids
        """
        url = self.url.joinpath("search/autocomplete", term)
        response = await self._request(str(url), SGDBResponse[list[SGDBGame]])
        return (response.get("data") or []) if response else []

    async def get_game_by_id(self, game_id: int) -> SGDBGame | None:
        """Get game details by ID.

        Reference: https://www.steamgriddb.com/api/v2#tag/GAMES/operation/getGameById
        """
        url = self.url.joinpath("games/id", str(game_id))
        response = await self._request(str(url), SGDBResponse[SGDBGame])
        return response.get("data") if response else None
