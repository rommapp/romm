import asyncio
from typing import Any, Final, NotRequired, TypedDict

import httpx2
import pydash

from config import RAWG_API_KEY
from logger.logger import log
from utils.context import ctx_httpx_client
from utils.datetime import parse_utc_timestamp
from utils.platform_slugs import UniversalPlatformSlug as UPS
from utils.rate_limiter import RateLimiter

from .base_handler import (
    BaseRom,
    MetadataHandler,
    provider_tag_regex,
    tag_id_from_filename,
)

RAWG_TAG_REGEX = provider_tag_regex("rawg")

RAWG_API_URL: Final = "https://api.rawg.io/api"
RAWG_MAX_REQUESTS_PER_SECOND: Final[float] = 4

_rate_limiter = RateLimiter(RAWG_MAX_REQUESTS_PER_SECOND)


class RAWGPlatform(TypedDict):
    slug: str
    rawg_slug: str | None


class RAWGMetadata(TypedDict):
    rawg_score: str
    genres: list[str]
    esrb_rating: str
    companies: list[str]
    developers: list[str]
    publishers: list[str]
    first_release_date: int | None


class RAWGRom(BaseRom):
    rawg_id: int | None
    rawg_metadata: NotRequired[RAWGMetadata]


def extract_metadata_from_rawg_rom(rom: dict[str, Any]) -> RAWGMetadata:
    developers = [d["name"] for d in rom.get("developers") or [] if d.get("name")]
    publishers = [p["name"] for p in rom.get("publishers") or [] if p.get("name")]
    return RAWGMetadata(
        {
            "rawg_score": "" if rom.get("rating") is None else str(rom["rating"]),
            "genres": [g["name"] for g in rom.get("genres") or [] if g.get("name")],
            "esrb_rating": pydash.get(rom, "esrb_rating.name") or "",
            "companies": list(dict.fromkeys(developers + publishers)),
            "developers": developers,
            "publishers": publishers,
            "first_release_date": parse_utc_timestamp(
                rom.get("released"), ("%Y-%m-%d",)
            ),
        }
    )


# Deliberately partial: an unmapped platform yields no match rather than a
# confidently wrong one from a near neighbour.
SLUG_TO_RAWG_SLUG: dict[UPS, str] = {
    UPS._3DO: "3do",
    UPS.AMIGA: "commodore-amiga",
    UPS.ANDROID: "android",
    UPS.ATARI2600: "atari-2600",
    UPS.ATARI5200: "atari-5200",
    UPS.ATARI7800: "atari-7800",
    UPS.ATARI_ST: "atari-st",
    UPS.NEW_NINTENDON3DS: "nintendo-3ds",
    UPS.DC: "dreamcast",
    UPS.DOS: "pc",
    UPS.GB: "game-boy",
    UPS.GBA: "game-boy-advance",
    UPS.GBC: "game-boy-color",
    UPS.GENESIS: "genesis",
    UPS.IOS: "ios",
    UPS.JAGUAR: "jaguar",
    UPS.LINUX: "linux",
    UPS.LYNX: "atari-lynx",
    UPS.MAC: "macos",
    UPS.N64: "nintendo-64",
    UPS.NDS: "nintendo-ds",
    UPS.NEO_GEO_CD: "neogeo",
    UPS.NES: "nes",
    UPS.NGC: "gamecube",
    UPS.PS2: "playstation2",
    UPS.PS3: "playstation3",
    UPS.PS4: "playstation4",
    UPS.PS5: "playstation5",
    UPS.PSP: "psp",
    UPS.PSVITA: "ps-vita",
    UPS.PSX: "playstation1",
    UPS.SATURN: "sega-saturn",
    UPS.SEGA32: "sega-32x",
    UPS.SEGACD: "sega-cd",
    UPS.SMS: "sega-master-system",
    UPS.SNES: "snes",
    UPS.SWITCH: "nintendo-switch",
    UPS.WII: "wii",
    UPS.WIIU: "wii-u",
    UPS.WIN: "pc",
    UPS.XBOX: "xbox-old",
    UPS.XBOX360: "xbox360",
    UPS.XBOXONE: "xbox-one",
    UPS.N3DS: "nintendo-3ds",
}


class RAWGHandler(MetadataHandler):
    """Handler for RAWG.io, a game database strongest on modern and PC titles."""

    def __init__(self) -> None:
        self.games_endpoint: str = f"{RAWG_API_URL}/games"
        self.platforms_endpoint: str = f"{RAWG_API_URL}/platforms"
        self._platform_ids: dict[str, int] | None = None
        self._platform_ids_lock = asyncio.Lock()
        self.min_similarity_score: Final = 0.7

    @classmethod
    def is_enabled(cls) -> bool:
        return bool(RAWG_API_KEY)

    async def heartbeat(self) -> bool:
        async def probe() -> bool:
            return bool(await self._request(self.games_endpoint, {"page_size": 1}))

        return await self._heartbeat("RAWG API", probe)

    @staticmethod
    def extract_rawg_id_from_filename(fs_name: str) -> int | None:
        """Extract a RAWG id from a filename tag like (rawg-12345)."""
        return tag_id_from_filename(RAWG_TAG_REGEX, fs_name)

    async def _request(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        httpx_client = ctx_httpx_client.get()
        try:
            await _rate_limiter.acquire()
            res = await httpx_client.get(
                url,
                params={**params, "key": RAWG_API_KEY},
                timeout=60,
            )
            res.raise_for_status()
            body: dict[str, Any] = res.json()
            return body
        except httpx2.NetworkError as exc:
            log.critical("Connection error: can't connect to RAWG", exc_info=True)
            raise exc
        except httpx2.HTTPStatusError as err:
            # RAWG answers 401 for a bad key and 404 for an unknown id, neither
            # of which should fail the whole scan.
            if err.response.status_code == 401:
                log.error("RAWG rejected the API key")
            return {}
        except httpx2.TimeoutException:
            log.debug("Request to RAWG timed out")
            return {}

    def _build_rom(
        self,
        game: dict[str, Any],
        rawg_id: int,
        screenshots: list[dict[str, Any]] | None = None,
    ) -> RAWGRom:
        if screenshots is None:
            screenshots = game.get("short_screenshots") or []
        return RAWGRom(
            rawg_id=rawg_id,
            name=game["name"],
            summary=game.get("description_raw") or "",
            url_cover=self.normalize_cover_url(game.get("background_image") or ""),
            url_screenshots=[
                self.normalize_cover_url(shot["image"])
                for shot in screenshots
                if shot.get("image")
            ],
            rawg_metadata=extract_metadata_from_rawg_rom(game),
        )

    def get_platform(self, slug: str) -> RAWGPlatform:
        universal_slug = slug.lower()
        rawg_slug = (
            SLUG_TO_RAWG_SLUG[UPS(universal_slug)]
            if universal_slug in SLUG_TO_RAWG_SLUG
            else None
        )
        return RAWGPlatform(slug=slug, rawg_slug=rawg_slug)

    async def _platform_id(self, rawg_slug: str) -> int | None:
        """The RAWG platform id for a slug, since `/games` only filters by id."""
        async with self._platform_ids_lock:
            if self._platform_ids is None:
                ids: dict[str, int] = {}
                page = 1
                while True:
                    res = await self._request(
                        self.platforms_endpoint, {"page": page, "page_size": 40}
                    )
                    if not res:
                        # Leave the cache empty so the next lookup retries.
                        return None
                    ids.update(
                        (p["slug"], p["id"])
                        for p in res.get("results") or []
                        if p.get("slug") and p.get("id")
                    )
                    if not res.get("next"):
                        break
                    page += 1
                self._platform_ids = ids
        return self._platform_ids.get(rawg_slug)

    async def get_rom(self, fs_name: str, platform_rawg_slug: str) -> RAWGRom:
        fallback_rom = RAWGRom(rawg_id=None)

        if not self.is_enabled():
            return fallback_rom

        rawg_id = self.extract_rawg_id_from_filename(fs_name)
        if rawg_id:
            return await self.get_rom_by_id(rawg_id)

        if not platform_rawg_slug:
            return fallback_rom

        platform_id = await self._platform_id(platform_rawg_slug)
        if platform_id is None:
            return fallback_rom

        from handler.filesystem import fs_rom_handler

        search_term = fs_rom_handler.get_file_name_with_no_tags(fs_name)
        search_term = self.normalize_search_term(search_term)
        if not search_term:
            return fallback_rom

        res = await self._request(
            self.games_endpoint,
            {
                "search": search_term,
                "platforms": platform_id,
                "page_size": 10,
            },
        )
        games = [game for game in res.get("results") or [] if game.get("name")]
        if not games:
            return fallback_rom

        best_match, best_score = self.find_best_match(
            search_term,
            [game["name"] for game in games],
            self.min_similarity_score,
        )
        if not best_match:
            return fallback_rom

        log.debug(
            f"Found RAWG match for '{search_term}' -> '{best_match}' "
            f"(score: {best_score:.3f})"
        )
        match = next(game for game in games if game["name"] == best_match)
        return await self.get_rom_by_id(
            match["id"], screenshots=match.get("short_screenshots") or []
        )

    async def get_rom_by_id(
        self, rawg_id: int, screenshots: list[dict[str, Any]] | None = None
    ) -> RAWGRom:
        if not self.is_enabled():
            return RAWGRom(rawg_id=None)

        res = await self._request(f"{self.games_endpoint}/{rawg_id}", {})
        if not res or not res.get("name"):
            return RAWGRom(rawg_id=None)

        # The detail response carries no screenshots; only list results do.
        if screenshots is None:
            shots = await self._request(
                f"{self.games_endpoint}/{rawg_id}/screenshots", {}
            )
            screenshots = shots.get("results") or []

        return self._build_rom(res, rawg_id, screenshots)

    async def get_matched_roms_by_name(
        self, search_term: str, platform_rawg_slug: str | None
    ) -> list[RAWGRom]:
        """Return candidates for a manual match, without filtering by similarity score."""
        if not self.is_enabled():
            return []

        params: dict[str, Any] = {"search": search_term, "page_size": 20}
        if platform_rawg_slug:
            platform_id = await self._platform_id(platform_rawg_slug)
            if platform_id is None:
                return []
            params["platforms"] = platform_id

        res = await self._request(self.games_endpoint, params)
        return [
            self._build_rom(game, game["id"])
            for game in res.get("results") or []
            if game.get("id") and game.get("name")
        ]
