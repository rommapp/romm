import asyncio
import json
from typing import Final, Literal, NotRequired, TypedDict

import httpx2
from fastapi import HTTPException

from adapters.services.steamgriddb import SteamGridDBService
from adapters.services.steamgriddb_types import (
    SGDBDimension,
    SGDBGame,
    SGDBGrid,
    SGDBHeroDimension,
    SGDBType,
)
from config import STEAMGRIDDB_API_KEY
from config.config_manager import MetadataMediaType
from logger.logger import log
from models.rom import Rom

from .base_handler import CoverResource, CoverResult, MetadataHandler
from .media import HeroMedia, heroes_enabled, record_media_paths


class SGDBMetadata(HeroMedia):
    pass


class SGDBRom(TypedDict):
    sgdb_id: int | None
    url_cover: NotRequired[str]
    sgdb_metadata: NotRequired[SGDBMetadata]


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

    async def get_rom_by_id(self, sgdb_id: int, rom: Rom | None = None) -> SGDBRom:
        """Get ROM details by SteamGridDB ID.

        Args:
            sgdb_id: The SteamGridDB game ID.
            rom: The ROM being matched. If left out, no hero is fetched.
        """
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

            return await self._build_match(game["id"], first_resource, rom)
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
        results = await asyncio.gather(*tasks, return_exceptions=True)

        covers: list[CoverResult] = []
        for game, result in zip(games, results, strict=True):
            # A rejected API key fails every game, so it is raised, not skipped.
            if isinstance(result, Exception) and not isinstance(result, HTTPException):
                log.warning(
                    f"Failed to fetch SteamGridDB covers for '{game['name']}': {result}"
                )
                continue
            if isinstance(result, BaseException):
                raise result
            covers.append(result)
        return covers

    async def get_details_by_names(
        self, game_names: list[str], rom: Rom | None = None
    ) -> SGDBRom:
        """Get ROM details by candidate game names, raising when the lookup fails.

        Args:
            game_names: The names to search, in order.
            rom: The ROM being matched. If left out, no hero is fetched.
        """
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
                    matched_game = games_by_name[best_match]
                    game_details = await self._get_game_covers(
                        game_id=matched_game["id"],
                        game_name=matched_game["name"],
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

                    result = await self._build_match(
                        matched_game["id"], first_resource, rom
                    )
                    if first_resource:
                        log.debug(
                            f"Found match for '{search_term}' -> '{best_match}' (score: {best_score:.3f})"
                        )
                        return result
                    # The stored match stands when its hero request failed.
                    hero_failed = (
                        rom is not None
                        and "sgdb_metadata" not in result
                        and rom.sgdb_id == result["sgdb_id"]
                    )
                    if result.get("sgdb_metadata") or hero_failed:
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

    async def _build_match(
        self, sgdb_id: int, cover: CoverResource | None, rom: Rom | None
    ) -> SGDBRom:
        """The match for a game, with its cover and the ROM's hero when there are any."""
        result = SGDBRom(sgdb_id=sgdb_id)
        if cover:
            result["url_cover"] = cover["url"]
        if rom and (metadata := await self.get_metadata(rom, sgdb_id)) is not None:
            result["sgdb_metadata"] = metadata
        return result

    async def get_metadata(self, rom: Rom, sgdb_id: int) -> SGDBMetadata | None:
        """Get the metadata to store for a match, which holds the game's best hero.

        Returns:
            The metadata, or None when the request failed. It is empty when heroes are
            turned off or the game has none.
        """
        if not self.is_enabled() or not heroes_enabled():
            return SGDBMetadata()

        # If the hero request fails, the match and cover already found are kept.
        try:
            heroes = await self.sgdb_service.get_heroes_for_game(
                sgdb_id,
                dimensions=tuple(SGDBHeroDimension),
                types=(SGDBType.STATIC,),
                is_nsfw=False,
                is_humor=False,
                is_epilepsy=False,
            )
        except Exception as e:
            log.warning(f"Failed to fetch SteamGridDB heroes for game {sgdb_id}: {e}")
            return None
        for hero in heroes:
            # Locked heroes serve a DMCA takedown placeholder, as locked grids do.
            if hero["url"] and not hero.get("lock"):
                metadata = SGDBMetadata(hero_url=hero["url"])
                record_media_paths(rom, metadata, (MetadataMediaType.HERO,))
                return metadata
        return SGDBMetadata()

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
        game_covers: list[SGDBGrid] = []
        try:
            async for cover in self.sgdb_service.iter_grids_for_game(
                game_id=game_id,
                dimensions=dimensions,
                types=types,
                is_nsfw=is_nsfw,
                is_humor=is_humor,
                is_epilepsy=is_epilepsy,
            ):
                # Locked grids serve a DMCA takedown placeholder instead of the artwork.
                if not cover.get("lock"):
                    game_covers.append(cover)
        except (httpx2.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            # With no usable cover so far, the missing pages could still hold one.
            if not any(cover["url"] for cover in game_covers):
                raise
            log.warning(
                f"Listed only some SteamGridDB covers for '{game_name}', since a later page failed: {exc!r}"
            )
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
