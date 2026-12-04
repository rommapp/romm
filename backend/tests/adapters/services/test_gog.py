import http
import json
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from fastapi import HTTPException, status

from adapters.services.gog import GogService
from adapters.services.gog_types import GogGame

HOLLOW_KNIGHT = {
    "id": "1308320804",
    "slug": "hollow_knight",
    "title": "Hollow Knight",
    "productType": "game",
    "coverVertical": "https://images.gog-statics.com/04b6d615.jpg",
    "releaseDate": "2017.02.24",
    "developers": ["Team Cherry"],
    "publishers": ["Team Cherry"],
    "genres": [{"name": "Action", "slug": "action"}],
    "operatingSystems": ["windows", "osx", "linux"],
    "storeLink": "https://www.gog.com/en/game/hollow_knight",
}


def _game(product_id: int) -> GogGame:
    return {
        "_links": {"store": {"href": "https://www.gog.com/en/game/hollow_knight"}},
        "_embedded": {
            "product": {"id": product_id, "title": "Hollow Knight"},
            "productType": "GAME",
        },
    }


def _response(json_body: object) -> MagicMock:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.read = AsyncMock(return_value=json.dumps(json_body).encode())
    return response


def _error(status_code: int) -> aiohttp.ClientResponseError:
    return aiohttp.ClientResponseError(
        request_info=MagicMock(), history=(), status=status_code
    )


def _requested_url(session: AsyncMock) -> str:
    await_args = session.get.await_args
    assert await_args is not None
    return str(await_args.args[0])


@pytest.fixture(autouse=True)
def no_backoff_sleep():
    with patch("adapters.services.provider_http.asyncio.sleep", new_callable=AsyncMock):
        yield


@pytest.fixture
def session():
    mock_session = AsyncMock()
    with patch("adapters.services.gog.ctx_aiohttp_session") as mock_ctx:
        mock_ctx.get.return_value = mock_session
        yield mock_session


async def test_search_products_returns_products(session):
    session.get.return_value = _response(
        {"productCount": 1, "products": [HOLLOW_KNIGHT]}
    )

    assert await GogService().search_products("Hollow Knight") == [HOLLOW_KNIGHT]
    url = _requested_url(session)
    assert url.startswith("https://catalog.gog.com/v1/catalog?")
    assert "query=like:Hollow+Knight" in url
    assert "productType=in:game,pack" in url


async def test_search_products_drops_characters_the_catalog_misreads(session):
    session.get.return_value = _response({"productCount": 0, "products": []})

    await GogService().search_products("Caesar™ IV, Gold®")

    assert "query=like:Caesar+IV+Gold&" in _requested_url(session)


async def test_search_products_drops_a_digit_grouping_comma(session):
    """The catalog finds "40000" but not "40 000"."""
    session.get.return_value = _response({"productCount": 0, "products": []})

    await GogService().search_products("Warhammer 40,000 - Rogue Trader")

    assert "query=like:Warhammer+40000+Rogue+Trader&" in _requested_url(session)


@pytest.mark.parametrize(
    "term",
    ["FTL - Advanced Edition", "FTL: Advanced Edition", "FTL \u2013 Advanced Edition"],
)
async def test_search_products_drops_title_separators(session, term: str):
    """The catalog finds "FTL Advanced Edition" but not "FTL - Advanced Edition"."""
    session.get.return_value = _response({"productCount": 0, "products": []})

    await GogService().search_products(term)

    assert "query=like:FTL+Advanced+Edition&" in _requested_url(session)


async def test_search_products_keeps_a_hyphen_inside_a_word(session):
    session.get.return_value = _response({"productCount": 0, "products": []})

    await GogService().search_products("Half-Life")

    assert "query=like:Half-Life&" in _requested_url(session)


async def test_search_products_skips_a_term_with_nothing_searchable(session):
    assert await GogService().search_products(" ™ , ") == []
    session.get.assert_not_awaited()


async def test_search_products_degrades_on_a_bad_request(session):
    """The catalog answers 400 to some plain queries."""
    session.get.side_effect = _error(http.HTTPStatus.BAD_REQUEST)

    assert await GogService().search_products("Gateway to the Savage Frontier") == []
    assert session.get.await_count == 1


async def test_get_game_returns_the_product(session):
    session.get.return_value = _response(_game(1308320804))

    assert await GogService().get_game(1308320804) == _game(1308320804)
    assert _requested_url(session) == (
        "https://api.gog.com/v2/games/1308320804?locale=en-US"
    )


async def test_get_game_returns_none_for_an_unknown_product(session):
    session.get.side_effect = _error(http.HTTPStatus.NOT_FOUND)

    assert await GogService().get_game(999) is None


async def test_get_game_rejects_a_different_product(session):
    session.get.return_value = _response(_game(1))

    assert await GogService().get_game(1308320804) is None


async def test_request_retries_after_rate_limit(session):
    session.get.side_effect = [
        _error(http.HTTPStatus.TOO_MANY_REQUESTS),
        _response({"productCount": 0, "products": []}),
    ]

    assert await GogService().search_products("Hollow Knight") == []
    assert session.get.await_count == 2


async def test_request_raises_on_a_server_error(session):
    """An outage raises, so a scan marks GOG inconclusive instead of a miss."""
    session.get.side_effect = _error(http.HTTPStatus.INTERNAL_SERVER_ERROR)

    with pytest.raises(HTTPException) as exc_info:
        await GogService().get_game(1308320804)

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert session.get.await_count == 1


async def test_request_raises_when_every_attempt_times_out(session):
    session.get.side_effect = TimeoutError()

    with pytest.raises(HTTPException) as exc_info:
        await GogService().search_products("Hollow Knight")

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


async def test_request_degrades_when_the_body_is_not_json(session):
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.read = AsyncMock(return_value=b"<html>maintenance</html>")
    session.get.return_value = response

    assert await GogService().search_products("Hollow Knight") == []


@pytest.mark.usefixtures("lenient")
async def test_get_game_degrades_when_the_body_is_not_an_object(session):
    session.get.return_value = _response(["unexpected"])

    assert await GogService().get_game(1308320804) is None


async def test_request_raises_on_connection_error(session):
    session.get.side_effect = aiohttp.ClientConnectionError()

    with pytest.raises(HTTPException) as exc_info:
        await GogService().search_products("Hollow Knight")

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
