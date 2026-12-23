from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import HTTPException, status
from tests.adapters.services.scripted_server import ScriptedServer, scripted_server

from adapters.services import ifdb
from adapters.services.ifdb import IfdbService

GAME = {
    "identification": {"ifids": ["ZCODE-88-840726"], "format": "zcode"},
    "bibliographic": {"title": "Zork I"},
    "ifdb": {"tuid": "0dbnusxunq7fw5ro", "averageRating": 4},
}


@pytest.fixture(autouse=True)
def unpaced(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ifdb._rate_limiter, "_min_interval", 0.0)
    monkeypatch.setattr(ifdb._rate_limiter, "_next_slot", 0.0)


@pytest_asyncio.fixture
async def server() -> AsyncIterator[tuple[ScriptedServer, IfdbService]]:
    async with scripted_server("") as (fake, url):
        yield fake, IfdbService(base_url=url)


async def test_get_game_asks_by_ifdb_id(server):
    fake, service = server
    fake.replies["viewgame"] = [(200, GAME)]

    assert await service.get_game("0dbnusxunq7fw5ro") == GAME
    [request] = fake.requests
    assert dict(request.url.params) == {"json": "", "id": "0dbnusxunq7fw5ro"}


async def test_get_game_by_ifid_asks_by_ifid(server):
    fake, service = server
    fake.replies["viewgame"] = [(200, GAME)]

    assert await service.get_game_by_ifid("ZCODE-88-840726") == GAME
    [request] = fake.requests
    assert dict(request.url.params) == {"json": "", "ifid": "ZCODE-88-840726"}


async def test_an_unknown_game_is_no_match(server):
    fake, service = server
    fake.replies["viewgame"] = [(404, {"errorCode": "notFound"})]

    assert await service.get_game_by_ifid("ZCODE-1-000000") is None
    assert len(fake.requests) == 1


async def test_a_failing_service_raises_unavailable(server):
    fake, service = server
    fake.replies["viewgame"] = [(500, {})]

    with pytest.raises(HTTPException) as exc_info:
        await service.get_game("0dbnusxunq7fw5ro")

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


async def test_search_games_returns_the_games(server):
    fake, service = server
    fake.replies["search"] = [(200, {"games": [{"tuid": "a", "title": "Curses"}]})]

    assert await service.search_games("Curses") == [{"tuid": "a", "title": "Curses"}]
    [request] = fake.requests
    assert dict(request.url.params) == {
        "json": "",
        "game": "",
        "searchfor": "Curses",
    }


async def test_search_games_without_results_is_empty(server):
    fake, service = server
    fake.replies["search"] = [(200, {"games": []})]

    assert await service.search_games("nosuchgame") == []
