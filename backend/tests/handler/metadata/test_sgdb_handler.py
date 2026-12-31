import http
import json
from collections.abc import AsyncIterator, Collection
from typing import Any, Literal, cast
from unittest.mock import AsyncMock, patch

import httpx2
import pytest
import yarl
from fastapi import HTTPException
from tests.adapters.services.scripted_server import status_error

from adapters.services.steamgriddb import SteamGridDBService
from adapters.services.steamgriddb_types import (
    SGDBDimension,
    SGDBGame,
    SGDBGrid,
    SGDBHero,
    SGDBHeroDimension,
    SGDBMime,
    SGDBStyle,
    SGDBTag,
    SGDBType,
)
from config.config_manager import MetadataMediaType
from handler.metadata import sgdb_handler
from handler.metadata.base_handler import CoverResult
from handler.metadata.sgdb_handler import SGDBBaseHandler
from models.rom import Rom


def _make_grid(**overrides):
    grid = {
        "id": 1,
        "score": 42,
        "style": "alternate",
        "width": 600,
        "height": 900,
        "nsfw": False,
        "humor": False,
        "epilepsy": False,
        "url": "https://cdn.example.com/grid/a.png",
        "thumb": "https://cdn.example.com/thumb/a.png",
        "author": {"name": "duckdicks", "steam64": "123", "avatar": ""},
    }
    grid.update(overrides)
    return grid


async def _aiter(items):
    for item in items:
        yield item


class TestGetGameCoversMapping:
    @pytest.mark.asyncio
    async def test_maps_rich_fields_onto_resource(self):
        handler = SGDBBaseHandler()
        with patch.object(
            handler.sgdb_service,
            "iter_grids_for_game",
            side_effect=lambda *a, **k: _aiter([_make_grid()]),
        ):
            result = await handler._get_game_covers(game_id=1, game_name="Test Game")

        assert result["name"] == "Test Game"
        assert len(result["resources"]) == 1
        resource = result["resources"][0]
        assert resource["width"] == 600
        assert resource["height"] == 900
        assert resource["style"] == "alternate"
        assert resource["author"] == "duckdicks"
        assert resource["score"] == 42
        assert resource["nsfw"] is False
        assert resource["type"] == "static"

    @pytest.mark.asyncio
    async def test_missing_optional_fields_default_safely(self):
        handler = SGDBBaseHandler()
        # A grid stripped of the optional metadata SGDB may omit.
        bare_grid = {
            "id": 2,
            "url": "https://cdn.example.com/grid/b.webm",
            "thumb": "https://cdn.example.com/thumb/b.webm",
        }
        with patch.object(
            handler.sgdb_service,
            "iter_grids_for_game",
            side_effect=lambda *a, **k: _aiter([bare_grid]),
        ):
            result = await handler._get_game_covers(game_id=2, game_name="Bare Game")

        resource = result["resources"][0]
        assert resource["width"] == 0
        assert resource["height"] == 0
        assert resource["style"] == ""
        assert resource["author"] == ""
        assert resource["score"] == 0
        assert resource["nsfw"] is False
        assert resource["humor"] is False
        assert resource["epilepsy"] is False
        # `.webm` thumbs are animated covers.
        assert resource["type"] == "animated"

    @pytest.mark.asyncio
    async def test_skips_dmca_locked_grids(self):
        handler = SGDBBaseHandler()
        grids = [
            _make_grid(id=1, lock=True, url="https://cdn.example.com/grid/locked.png?"),
            _make_grid(id=2, lock=False),
            _make_grid(id=3),
        ]
        with patch.object(
            handler.sgdb_service,
            "iter_grids_for_game",
            side_effect=lambda *a, **k: _aiter(grids),
        ):
            result = await handler._get_game_covers(game_id=1, game_name="Test Game")

        assert len(result["resources"]) == 2
        assert all("locked" not in resource["url"] for resource in result["resources"])

    @pytest.mark.asyncio
    async def test_all_locked_grids_yield_no_resources(self):
        handler = SGDBBaseHandler()
        with patch.object(
            handler.sgdb_service,
            "iter_grids_for_game",
            side_effect=lambda *a, **k: _aiter([_make_grid(lock=True)]),
        ):
            result = await handler._get_game_covers(game_id=1, game_name="Test Game")

        assert result == CoverResult(name="Test Game", resources=[])


class TestUnfinishedCoverList:
    """A cover list that a failed page cuts short."""

    @pytest.fixture
    def handler(self, monkeypatch: pytest.MonkeyPatch) -> SGDBBaseHandler:
        monkeypatch.setattr(sgdb_handler, "STEAMGRIDDB_API_KEY", "key")
        return SGDBBaseHandler()

    @staticmethod
    def _pages(
        first_page_grid: dict[str, Any], failure: Exception | None = None
    ) -> AsyncMock:
        first_page = {"page": 0, "total": 75, "limit": 50}
        failure = failure or status_error(http.HTTPStatus.TOO_MANY_REQUESTS)
        return AsyncMock(
            side_effect=[{**first_page, "data": [first_page_grid] * 50}, failure]
        )

    @pytest.mark.parametrize(
        "failure",
        [
            status_error(http.HTTPStatus.TOO_MANY_REQUESTS),
            TimeoutError(),
            httpx2.ConnectError("down"),
            json.JSONDecodeError("not JSON", "", 0),
        ],
        ids=["error-status", "timeout", "disconnected", "not-json"],
    )
    async def test_keeps_the_covers_already_listed(
        self, handler: SGDBBaseHandler, failure: Exception
    ):
        with patch.object(
            handler.sgdb_service,
            "get_grids_for_game",
            self._pages(_make_grid(), failure),
        ):
            result = await handler._get_game_covers(game_id=1, game_name="Doom")

        assert len(result["resources"]) == 50

    async def test_a_rejected_api_key_on_a_later_page_is_raised(
        self, handler: SGDBBaseHandler
    ):
        pages = self._pages(_make_grid(), HTTPException(status_code=401))
        with (
            patch.object(handler.sgdb_service, "get_grids_for_game", pages),
            pytest.raises(HTTPException),
        ):
            await handler._get_game_covers(game_id=1, game_name="Doom")

    @pytest.mark.parametrize("unusable", [{"lock": True}, {"url": ""}])
    async def test_without_a_usable_cover_a_scan_lookup_fails(
        self, handler: SGDBBaseHandler, unusable: dict[str, Any]
    ):
        with (
            patch.object(
                handler.sgdb_service,
                "search_games",
                AsyncMock(return_value=[_game(1, "Doom")]),
            ),
            patch.object(
                handler.sgdb_service,
                "get_grids_for_game",
                self._pages(_make_grid(**unusable)),
            ),
            pytest.raises(httpx2.HTTPStatusError),
        ):
            await handler.get_details_by_names(["Doom"])


class TestGetDetailsContentFilters:
    @pytest.mark.asyncio
    async def test_requests_all_content_variants(self):
        handler = SGDBBaseHandler()
        covers_mock = AsyncMock(
            return_value={"name": "Test Game", "resources": [_make_grid()]}
        )

        with (
            patch.object(
                handler.sgdb_service,
                "search_games",
                AsyncMock(return_value=[{"id": 7, "name": "Test Game"}]),
            ),
            patch.object(handler, "_get_game_covers", covers_mock),
            patch.object(SGDBBaseHandler, "is_enabled", return_value=True),
        ):
            await handler.get_details(search_term="test")

        covers_mock.assert_awaited_once()
        assert covers_mock.await_args is not None
        kwargs = covers_mock.await_args.kwargs
        assert kwargs["is_nsfw"] == "any"
        assert kwargs["is_humor"] == "any"
        assert kwargs["is_epilepsy"] == "any"


class TestLookupFailures:
    @pytest.mark.asyncio
    async def test_get_details_by_names_propagates_an_unreachable_sgdb(self):
        """A failed lookup has to stay distinguishable from a name with no art."""
        handler = SGDBBaseHandler()

        with (
            patch.object(
                handler.sgdb_service,
                "search_games",
                AsyncMock(side_effect=RuntimeError("SteamGridDB is down")),
            ),
            patch.object(SGDBBaseHandler, "is_enabled", return_value=True),
            pytest.raises(RuntimeError),
        ):
            await handler.get_details_by_names(["Test Game"])

    @pytest.mark.asyncio
    async def test_get_rom_by_id_propagates_an_unreachable_sgdb(self):
        handler = SGDBBaseHandler()

        with (
            patch.object(
                handler.sgdb_service,
                "get_game_by_id",
                AsyncMock(side_effect=RuntimeError("SteamGridDB is down")),
            ),
            patch.object(SGDBBaseHandler, "is_enabled", return_value=True),
            pytest.raises(RuntimeError),
        ):
            await handler.get_rom_by_id(7)


class FakeSGDB(SteamGridDBService):
    """Answers searches, game lookups and grid listings from fixed data."""

    def __init__(self) -> None:
        super().__init__()
        self.searches: dict[str, list[SGDBGame]] = {}
        self.games: dict[int, SGDBGame] = {}
        self.grids: dict[int, list[dict[str, Any]]] = {}
        self.heroes: dict[int, list[dict[str, Any]]] = {}
        self.terms: list[str] = []
        self.grid_queries: list[dict[str, Any]] = []
        self.hero_queries: list[dict[str, Any]] = []

    async def search_games(self, term: str) -> list[SGDBGame]:
        self.terms.append(term)
        return self.searches.get(term, [])

    async def get_game_by_id(self, game_id: int) -> SGDBGame | None:
        return self.games.get(game_id)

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
        self.grid_queries.append(
            {
                "game_id": game_id,
                "types": types,
                "is_nsfw": is_nsfw,
                "is_humor": is_humor,
                "is_epilepsy": is_epilepsy,
            }
        )
        for grid in self.grids.get(game_id, []):
            yield cast(SGDBGrid, grid)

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
        self.hero_queries.append(
            {
                "types": types,
                "is_nsfw": is_nsfw,
                "is_humor": is_humor,
                "is_epilepsy": is_epilepsy,
            }
        )
        return cast(list[SGDBHero], self.heroes.get(game_id, []))


def _game(game_id: int, name: str) -> SGDBGame:
    return SGDBGame(id=game_id, name=name, types=["steam"], verified=True)


@pytest.fixture
def sgdb(monkeypatch: pytest.MonkeyPatch) -> tuple[SGDBBaseHandler, FakeSGDB]:
    monkeypatch.setattr(sgdb_handler, "STEAMGRIDDB_API_KEY", "key")
    handler = SGDBBaseHandler()
    fake = FakeSGDB()
    handler.sgdb_service = fake
    return handler, fake


SAFE_STATIC = {
    "types": (SGDBType.STATIC,),
    "is_nsfw": False,
    "is_humor": False,
    "is_epilepsy": False,
}


class TestHeartbeat:
    async def test_a_known_game_is_healthy(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.games[1] = _game(1, "Half-Life")

        assert await handler.heartbeat() is True

    async def test_no_game_is_unhealthy(self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]):
        handler, _ = sgdb

        assert await handler.heartbeat() is False

    async def test_an_error_is_unhealthy(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB], monkeypatch: pytest.MonkeyPatch
    ):
        handler, fake = sgdb
        monkeypatch.setattr(
            fake, "get_game_by_id", AsyncMock(side_effect=RuntimeError("down"))
        )

        assert await handler.heartbeat() is False

    async def test_without_a_key_nothing_is_asked(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB], monkeypatch: pytest.MonkeyPatch
    ):
        handler, fake = sgdb
        monkeypatch.setattr(sgdb_handler, "STEAMGRIDDB_API_KEY", "")
        lookup = AsyncMock()
        monkeypatch.setattr(fake, "get_game_by_id", lookup)

        assert await handler.heartbeat() is False
        assert await handler.get_rom_by_id(1) == {"sgdb_id": None}
        assert await handler.get_details("Half-Life") == []
        assert await handler.get_details_by_names(["Half-Life"]) == {"sgdb_id": None}
        lookup.assert_not_awaited()
        assert fake.terms == []


class TestGetRomById:
    async def test_takes_the_first_cover_with_a_url(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.games[7] = _game(7, "Half-Life")
        fake.grids[7] = [_make_grid(url=""), _make_grid(id=2, url="https://g/2.png")]

        assert await handler.get_rom_by_id(7) == {
            "sgdb_id": 7,
            "url_cover": "https://g/2.png",
        }
        [query] = fake.grid_queries
        assert {k: query[k] for k in SAFE_STATIC} == SAFE_STATIC

    async def test_a_game_without_covers_has_no_cover(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.games[7] = _game(7, "Half-Life")

        assert await handler.get_rom_by_id(7) == {"sgdb_id": 7}

    async def test_an_unknown_game_is_no_match(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, _ = sgdb

        assert await handler.get_rom_by_id(7) == {"sgdb_id": None}


class TestGetDetails:
    async def test_lists_each_found_games_covers(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.searches["half"] = [_game(1, "Half-Life"), _game(2, "Half-Life 2")]
        fake.grids[1] = [_make_grid()]

        results = await handler.get_details("half")

        assert [(r["name"], len(r["resources"])) for r in results] == [
            ("Half-Life", 1),
            ("Half-Life 2", 0),
        ]

    async def test_a_game_whose_covers_fail_is_left_out(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB], monkeypatch: pytest.MonkeyPatch
    ):
        handler, fake = sgdb
        fake.searches["half"] = [_game(1, "Half-Life"), _game(2, "Half-Life 2")]
        found = CoverResult(name="Half-Life 2", resources=[])
        covers = AsyncMock(side_effect=[RuntimeError("down"), found])
        monkeypatch.setattr(handler, "_get_game_covers", covers)

        assert await handler.get_details("half") == [found]

    async def test_a_rejected_api_key_is_reported(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB], monkeypatch: pytest.MonkeyPatch
    ):
        handler, fake = sgdb
        fake.searches["half"] = [_game(1, "Half-Life")]
        covers = AsyncMock(side_effect=HTTPException(status_code=401))
        monkeypatch.setattr(handler, "_get_game_covers", covers)

        with pytest.raises(HTTPException):
            await handler.get_details("half")

    async def test_nothing_found_is_empty(self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]):
        handler, _ = sgdb

        assert await handler.get_details("nothing") == []

    async def test_asks_for_every_content_variant(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.searches["half"] = [_game(1, "Half-Life")]

        await handler.get_details("half")

        [query] = fake.grid_queries
        assert query["is_nsfw"] == "any"

    async def test_sfw_only_leaves_out_nsfw_grids(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.searches["half"] = [_game(1, "Half-Life")]

        await handler.get_details("half", sfw_only=True)

        [query] = fake.grid_queries
        assert query["is_nsfw"] is False


class TestGetDetailsByNames:
    async def test_matches_the_first_name_found(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.searches["half life 2"] = [_game(2, "Half-Life 2")]
        fake.grids[2] = [_make_grid(url="https://g/hl2.png")]

        result = await handler.get_details_by_names(["Half-Life: 2"])

        assert result == {"sgdb_id": 2, "url_cover": "https://g/hl2.png"}
        # The search is lowercased without punctuation.
        assert fake.terms == ["half life 2"]
        [query] = fake.grid_queries
        assert {k: query[k] for k in SAFE_STATIC} == SAFE_STATIC

    async def test_tries_the_next_name_when_one_finds_nothing(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.searches["the game"] = [_game(3, "The Game")]
        fake.grids[3] = [_make_grid(url="https://g/3.png")]

        result = await handler.get_details_by_names(["Unknown", "The Game"])

        assert result["sgdb_id"] == 3
        # Articles stay in the search.
        assert fake.terms == ["unknown", "the game"]

    async def test_of_games_sharing_a_name_the_oldest_wins(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.searches["doom"] = [_game(9, "Doom"), _game(4, "Doom"), _game(6, "Doom")]
        fake.grids[4] = [_make_grid(url="https://g/4.png")]

        assert (await handler.get_details_by_names(["Doom"]))["sgdb_id"] == 4

    async def test_a_match_without_covers_moves_on(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.searches["doom"] = [_game(4, "Doom")]
        fake.searches["doom ii"] = [_game(5, "Doom II")]
        fake.grids[5] = [_make_grid(url="https://g/5.png")]

        result = await handler.get_details_by_names(["Doom", "Doom II"])

        assert result == {"sgdb_id": 5, "url_cover": "https://g/5.png"}

    async def test_a_loose_match_is_no_match(
        self, sgdb: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = sgdb
        fake.searches["doom"] = [_game(4, "Doom Eternal")]
        fake.grids[4] = [_make_grid()]

        assert await handler.get_details_by_names(["Doom"]) == {"sgdb_id": None}


HERO_ROM = Rom(id=5, platform_id=2)
BEST_HERO = {
    "hero_url": "https://h/best.png",
    "hero_path": "roms/2/5/hero/hero.png",
}


class TestHeroes:
    @pytest.fixture
    def media_types(self, monkeypatch: pytest.MonkeyPatch) -> list[MetadataMediaType]:
        enabled = [MetadataMediaType.HERO]
        monkeypatch.setattr(
            "handler.metadata.media.get_preferred_media_types", lambda: enabled
        )
        return enabled

    @pytest.fixture
    def matched(
        self,
        sgdb: tuple[SGDBBaseHandler, FakeSGDB],
        media_types: list[MetadataMediaType],
    ) -> tuple[SGDBBaseHandler, FakeSGDB]:
        _, fake = sgdb
        fake.games[7] = _game(7, "Half-Life")
        fake.searches["half life"] = [fake.games[7]]
        fake.grids[7] = [_make_grid(url="https://g/cover.png")]
        fake.heroes[7] = [
            _make_grid(url="https://h/locked.png", lock=True),
            _make_grid(url="https://h/best.png"),
            _make_grid(url="https://h/next.png"),
        ]
        return sgdb

    async def test_both_lookups_take_the_first_safe_unlocked_hero(
        self, matched: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = matched
        expected = {
            "sgdb_id": 7,
            "url_cover": "https://g/cover.png",
            "sgdb_metadata": BEST_HERO,
        }

        assert await handler.get_rom_by_id(7, HERO_ROM) == expected
        assert await handler.get_details_by_names(["Half-Life"], HERO_ROM) == expected
        assert fake.hero_queries == [SAFE_STATIC, SAFE_STATIC]

    async def test_a_game_without_covers_still_gives_its_hero(
        self, matched: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = matched
        fake.grids.clear()

        assert await handler.get_details_by_names(["Half-Life"], HERO_ROM) == {
            "sgdb_id": 7,
            "sgdb_metadata": BEST_HERO,
        }

        # A match with a cover, found by another of the ROM's names, still comes first.
        fake.games[8] = _game(8, "Opposing Force")
        fake.searches["opposing force"] = [fake.games[8]]
        fake.grids[8] = [_make_grid(url="https://g/other.png")]
        assert await handler.get_details_by_names(
            ["Half-Life", "Opposing Force"], HERO_ROM
        ) == {
            "sgdb_id": 8,
            "url_cover": "https://g/other.png",
            "sgdb_metadata": {},
        }

    async def test_heroes_are_not_requested_unless_enabled(
        self,
        matched: tuple[SGDBBaseHandler, FakeSGDB],
        media_types: list[MetadataMediaType],
    ):
        handler, fake = matched
        media_types.clear()

        assert (await handler.get_rom_by_id(7, HERO_ROM)).get("sgdb_metadata") == {}
        assert fake.hero_queries == []

    async def test_a_match_candidate_costs_no_hero_request(
        self, matched: tuple[SGDBBaseHandler, FakeSGDB]
    ):
        handler, fake = matched

        assert "sgdb_metadata" not in await handler.get_details_by_names(["Half-Life"])
        assert fake.hero_queries == []

    @pytest.mark.parametrize(
        "request_mock",
        [
            AsyncMock(side_effect=TimeoutError),
            AsyncMock(side_effect=status_error(http.HTTPStatus.TOO_MANY_REQUESTS)),
        ],
        ids=["timeout", "error-status"],
    )
    async def test_a_failed_hero_request_keeps_the_match_and_cover(
        self,
        matched: tuple[SGDBBaseHandler, FakeSGDB],
        monkeypatch: pytest.MonkeyPatch,
        request_mock: AsyncMock,
    ):
        handler, fake = matched
        monkeypatch.setattr(fake, "get_heroes_for_game", request_mock)
        expected = {"sgdb_id": 7, "url_cover": "https://g/cover.png"}

        assert await handler.get_rom_by_id(7, HERO_ROM) == expected
        assert await handler.get_details_by_names(["Half-Life"], HERO_ROM) == expected

    @pytest.mark.parametrize(
        ("stored_id", "expected"),
        [(7, {"sgdb_id": 7}), (None, {"sgdb_id": None})],
        ids=["stored-match", "new-match"],
    )
    async def test_a_failed_hero_request_keeps_a_stored_match_without_covers(
        self,
        matched: tuple[SGDBBaseHandler, FakeSGDB],
        monkeypatch: pytest.MonkeyPatch,
        stored_id: int | None,
        expected: dict[str, int | None],
    ):
        handler, fake = matched
        fake.grids.clear()
        monkeypatch.setattr(
            fake, "get_heroes_for_game", AsyncMock(side_effect=TimeoutError)
        )
        rom = Rom(id=5, platform_id=2, sgdb_id=stored_id)

        assert await handler.get_details_by_names(["Half-Life"], rom) == expected


async def test_a_game_steamgriddb_has_nothing_for_has_no_heroes(
    monkeypatch: pytest.MonkeyPatch,
):
    service = SteamGridDBService()
    monkeypatch.setattr(service, "_request", AsyncMock(return_value=None))

    assert await service.get_heroes_for_game(7) == []


async def test_heroes_are_requested_with_the_content_filters(
    monkeypatch: pytest.MonkeyPatch,
):
    service = SteamGridDBService()
    request = AsyncMock(return_value={"page": 0, "total": 0, "limit": 50, "data": []})
    monkeypatch.setattr(service, "_request", request)

    assert (
        await service.get_heroes_for_game(
            7,
            dimensions=(SGDBHeroDimension.STEAM, SGDBHeroDimension.GOG_GALAXY),
            types=(SGDBType.STATIC,),
            is_nsfw=False,
        )
        == []
    )

    assert request.await_args is not None
    url = yarl.URL(request.await_args.args[0])
    assert url.path == "/api/v2/heroes/game/7"
    assert dict(url.query) == {
        "dimensions": "1920x620,1600x650",
        "types": "static",
        "nsfw": "false",
    }
