import http
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from fastapi import HTTPException, status
from tests.adapters.services.scripted_server import status_error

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
    response.content = json.dumps(json_body).encode()
    return response


def _requested_url(session: AsyncMock) -> str:
    await_args = session.request.await_args
    assert await_args is not None
    return str(await_args.args[1])


@pytest.fixture(autouse=True)
def no_backoff_sleep():
    with patch("adapters.services.provider_http.asyncio.sleep", new_callable=AsyncMock):
        yield


@pytest.fixture
def session():
    mock_session = AsyncMock()
    with patch("adapters.services.provider_http.ctx_httpx_client") as mock_ctx:
        mock_ctx.get.return_value = mock_session
        yield mock_session


async def test_search_products_returns_products(session):
    session.request.return_value = _response(
        {"productCount": 1, "products": [HOLLOW_KNIGHT]}
    )

    assert await GogService().search_products("Hollow Knight") == [HOLLOW_KNIGHT]
    url = _requested_url(session)
    assert url.startswith("https://catalog.gog.com/v1/catalog?")
    assert "query=like:Hollow+Knight" in url
    assert "productType=in:game,pack" in url


async def test_search_products_drops_characters_the_catalog_misreads(session):
    session.request.return_value = _response({"productCount": 0, "products": []})

    await GogService().search_products("Caesar™ IV, Gold®")

    assert "query=like:Caesar+IV+Gold&" in _requested_url(session)


async def test_search_products_drops_a_digit_grouping_comma(session):
    """The catalog finds "40000" but not "40 000"."""
    session.request.return_value = _response({"productCount": 0, "products": []})

    await GogService().search_products("Warhammer 40,000 - Rogue Trader")

    assert "query=like:Warhammer+40000+Rogue+Trader&" in _requested_url(session)


@pytest.mark.parametrize(
    "term",
    ["FTL - Advanced Edition", "FTL: Advanced Edition", "FTL \u2013 Advanced Edition"],
)
async def test_search_products_drops_title_separators(session, term: str):
    """The catalog finds "FTL Advanced Edition" but not "FTL - Advanced Edition"."""
    session.request.return_value = _response({"productCount": 0, "products": []})

    await GogService().search_products(term)

    assert "query=like:FTL+Advanced+Edition&" in _requested_url(session)


async def test_search_products_keeps_a_hyphen_inside_a_word(session):
    session.request.return_value = _response({"productCount": 0, "products": []})

    await GogService().search_products("Half-Life")

    assert "query=like:Half-Life&" in _requested_url(session)


async def test_search_products_skips_a_term_with_nothing_searchable(session):
    assert await GogService().search_products(" ™ , ") == []
    session.request.assert_not_awaited()


async def test_search_products_degrades_on_a_bad_request(session):
    """The catalog answers 400 to some plain queries."""
    session.request.side_effect = status_error(http.HTTPStatus.BAD_REQUEST)

    assert await GogService().search_products("Gateway to the Savage Frontier") == []
    assert session.request.await_count == 1


async def test_get_game_returns_the_product(session):
    session.request.return_value = _response(_game(1308320804))

    assert await GogService().get_game(1308320804) == _game(1308320804)
    assert _requested_url(session) == (
        "https://api.gog.com/v2/games/1308320804?locale=en-US"
    )


async def test_get_game_returns_none_for_an_unknown_product(session):
    session.request.side_effect = status_error(http.HTTPStatus.NOT_FOUND)

    assert await GogService().get_game(999) is None


async def test_get_game_rejects_a_different_product(session):
    session.request.return_value = _response(_game(1))

    assert await GogService().get_game(1308320804) is None


async def test_get_gamesdb_release_returns_the_release(session):
    release = {"summary": {"*": "A 2D metroidvania."}, "dlcs": []}
    session.request.return_value = _response(release)

    assert await GogService().get_gamesdb_release(1308320804) == release
    assert _requested_url(session) == (
        "https://gamesdb.gog.com/platforms/gog/external_releases/1308320804"
    )


async def test_get_gamesdb_release_returns_none_for_an_unknown_product(session):
    session.request.side_effect = status_error(http.HTTPStatus.NOT_FOUND)

    assert await GogService().get_gamesdb_release(999) is None


async def test_request_retries_after_rate_limit(session):
    session.request.side_effect = [
        status_error(http.HTTPStatus.TOO_MANY_REQUESTS),
        _response({"productCount": 0, "products": []}),
    ]

    assert await GogService().search_products("Hollow Knight") == []
    assert session.request.await_count == 2


async def test_request_raises_on_a_server_error(session):
    """An outage raises, so a scan marks GOG inconclusive instead of a miss."""
    session.request.side_effect = status_error(http.HTTPStatus.INTERNAL_SERVER_ERROR)

    with pytest.raises(HTTPException) as exc_info:
        await GogService().get_game(1308320804)

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert session.request.await_count == 1


async def test_request_raises_when_every_attempt_times_out(session):
    session.request.side_effect = httpx2.ReadTimeout("timed out")

    with pytest.raises(HTTPException) as exc_info:
        await GogService().search_products("Hollow Knight")

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


async def test_request_raises_when_the_body_is_not_json(session):
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.content = b"<html>maintenance</html>"
    session.request.return_value = response

    with pytest.raises(HTTPException) as exc_info:
        await GogService().get_game(1308320804)

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


@pytest.mark.usefixtures("lenient")
async def test_get_game_degrades_when_the_body_is_not_an_object(session):
    session.request.return_value = _response(["unexpected"])

    assert await GogService().get_game(1308320804) is None


async def test_request_raises_on_a_connection_error(session):
    session.request.side_effect = httpx2.ConnectError("refused")

    with pytest.raises(HTTPException) as exc_info:
        await GogService().search_products("Hollow Knight")

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
