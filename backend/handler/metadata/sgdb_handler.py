import asyncio
from typing import Final, Literal, NotRequired, TypedDict

from adapters.services.steamgriddb import SteamGridDBService
from adapters.services.steamgriddb_types import (
    SGDBDimension,
    SGDBGame,
    SGDBHeroDimension,
    SGDBType,
)
from config import STEAMGRIDDB_API_KEY
from config.config_manager import MetadataMediaType
from logger.logger import log

from .base_handler import CoverResource, CoverResult, MetadataHandler


class SGDBRom(TypedDict):
    sgdb_id: int | None
    url_cover: NotRequired[str]
    url_hero: NotRequired[str]


class SGDBBaseHandler(MetadataHandler):
    def __init__(self) -> None:
        self.sgdb_service = SteamGridDBService()
        self.min_similarity_score: Final = 0.98

    @classmethod
    def is_enabled(cls) -> bool:
        return bool(STEAMGRIDDB_API_KEY)

    async def heartbeat(self) -> bool:
        async def probe() -> bool:
            return bool(await self.sgdb_service.get_game_by_id(1))

        return await self._heartbeat("SteamGridDB API", probe)

    async def get_rom_by_id(self, sgdb_id: int) -> SGDBRom:
        """Get ROM details by SteamGridDB ID."""
        if not self.is_enabled():
            return SGDBRom(sgdb_id=None)

        try:
            game = await self.sgdb_service.get_game_by_id(sgdb_id)
            if not game:
                return SGDBRom(sgdb_id=None)

            # Get covers for the game
            game_details = await self._get_game_covers(
                game_id=game["id"],
                game_name=game["name"],
                types=(SGDBType.STATIC,),
                is_nsfw=False,
                is_humor=False,
                is_epilepsy=False,
            )

            first_resource = next(
                (res for res in game_details["resources"] if res["url"]), None
            )

            result = SGDBRom(sgdb_id=game["id"])
            if first_resource:
                result["url_cover"] = first_resource["url"]
            if url_hero := await self._get_hero_url(game["id"]):
                result["url_hero"] = url_hero
            return result
        except Exception as e:
            log.warning(f"Failed to fetch ROM by SteamGridDB ID {sgdb_id}: {e}")
            raise

    async def get_details(
        self, search_term: str, *, sfw_only: bool = False
    ) -> list[CoverResult]:
        """Search covers, leaving out NSFW grids when `sfw_only` is set."""
        if not self.is_enabled():
            return []

        games = await self.sgdb_service.search_games(term=search_term)
        if not games:
            log.debug(f"Could not find '{search_term}' on SteamGridDB")
            return []

        # Fetch every content variant so the picker can toggle cover filters.
        tasks = [
            self._get_game_covers(
                game_id=game["id"],
                game_name=game["name"],
                is_nsfw=False if sfw_only else "any",
                is_humor="any",
                is_epilepsy="any",
            )
            for game in games
        ]
        results = await asyncio.gather(*tasks)

        return list(filter(None, results))

    async def get_details_by_names(self, game_names: list[str]) -> SGDBRom:
        """Get ROM details by candidate game names, raising when the lookup fails."""
        if not self.is_enabled():
            return SGDBRom(sgdb_id=None)

        # A match with a hero but no cover, used when no other name finds a cover.
        hero_only: SGDBRom | None = None
        try:
            for game_name in game_names:
                search_term = self.normalize_search_term(
                    game_name, remove_articles=False
                )
                games = await self.sgdb_service.search_games(term=search_term)
                if not games:
                    log.debug(f"Could not find '{search_term}' on SteamGridDB")
                    continue

                games_by_name: dict[str, SGDBGame] = {}
                for game in games:
                    if (
                        game["name"] not in games_by_name
                        or game["id"] < games_by_name[game["name"]]["id"]
                    ):
                        games_by_name[game["name"]] = game

                best_match, best_score = self.find_best_match(
                    search_term,
                    list(games_by_name.keys()),
                    min_similarity_score=self.min_similarity_score,
                )
                if best_match:
                    game_details = await self._get_game_covers(
                        game_id=games_by_name[best_match]["id"],
                        game_name=games_by_name[best_match]["name"],
                        types=(SGDBType.STATIC,),
                        is_nsfw=False,
                        is_humor=False,
                        is_epilepsy=False,
                    )

                    first_resource = next(
                        (res for res in game_details["resources"] if res["url"]), None
                    )
                    if not first_resource and hero_only:
                        continue

                    result = SGDBRom(sgdb_id=games_by_name[best_match]["id"])
                    if url_hero := await self._get_hero_url(
                        games_by_name[best_match]["id"]
                    ):
                        result["url_hero"] = url_hero
                    if first_resource:
                        log.debug(
                            f"Found match for '{search_term}' -> '{best_match}' (score: {best_score:.3f})"
                        )
                        result["url_cover"] = first_resource["url"]
                        return result
                    if url_hero:
                        hero_only = result
        except Exception as e:
            log.error(
                f"Failed to fetch SteamGridDB details for '{', '.join(game_names)}': {e}"
            )
            raise

        if hero_only:
            return hero_only

        log.debug(f"No good match found for '{', '.join(game_names)}' on SteamGridDB")
        return SGDBRom(sgdb_id=None)

    async def _get_hero_url(self, game_id: int) -> str | None:
        """The game's best hero, or None when it has none, the request fails or heroes are off."""
        from handler.metadata.ss_handler import get_preferred_media_types

        if MetadataMediaType.HERO not in get_preferred_media_types():
            return None

        # A failed hero request must not cost the match and cover already found.
        try:
            heroes = await self.sgdb_service.get_heroes_for_game(
                game_id,
                dimensions=tuple(SGDBHeroDimension),
                types=(SGDBType.STATIC,),
                is_nsfw=False,
                is_humor=False,
                is_epilepsy=False,
            )
        except Exception as e:
            log.warning(f"Failed to fetch SteamGridDB heroes for game {game_id}: {e}")
            return None
        # Locked heroes serve a DMCA takedown placeholder, as locked grids do.
        return next(
            (hero["url"] for hero in heroes if hero["url"] and not hero.get("lock")),
            None,
        )

    async def _get_game_covers(
        self,
        game_id: int,
        game_name: str,
        dimensions: tuple[SGDBDimension, ...] = (
            SGDBDimension.STEAM_VERTICAL,
            SGDBDimension.GOG_GALAXY_TILE,
            SGDBDimension.GOG_GALAXY_COVER,
            SGDBDimension.SQUARE_512,
            SGDBDimension.SQUARE_1024,
        ),
        types: tuple[SGDBType, ...] = (SGDBType.STATIC, SGDBType.ANIMATED),
        is_nsfw: bool | Literal["any"] | None = None,
        is_humor: bool | Literal["any"] | None = None,
        is_epilepsy: bool | Literal["any"] | None = None,
    ) -> CoverResult:
        game_covers = [
            cover
            async for cover in self.sgdb_service.iter_grids_for_game(
                game_id=game_id,
                dimensions=dimensions,
                types=types,
                is_nsfw=is_nsfw,
                is_humor=is_humor,
                is_epilepsy=is_epilepsy,
            )
            # Locked grids serve a DMCA takedown placeholder instead of the artwork.
            if not cover.get("lock")
        ]
        if not game_covers:
            return CoverResult(name=game_name, resources=[])

        return CoverResult(
            name=game_name,
            resources=[
                CoverResource(
                    thumb=cover["thumb"],
                    url=cover["url"],
                    type="animated" if cover["thumb"].endswith(".webm") else "static",
                    width=cover.get("width") or 0,
                    height=cover.get("height") or 0,
                    style=cover.get("style") or "",
                    author=(cover.get("author") or {}).get("name") or "",
                    score=cover.get("score") or 0,
                    nsfw=bool(cover.get("nsfw")),
                    humor=bool(cover.get("humor")),
                    epilepsy=bool(cover.get("epilepsy")),
                )
                for cover in game_covers
            ],
        )


sgdb_handler = SGDBBaseHandler()
