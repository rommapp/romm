import json
import re
import unicodedata
from typing import Any, Final, NotRequired, TypedDict

import pydash
import yarl

from adapters.services.provider_http import unavailable
from config import FLASHPOINT_API_ENABLED
from logger.logger import log
from utils import is_valid_uuid
from utils.context import ctx_httpx_client
from utils.datetime import parse_utc_timestamp
from utils.html_text import html_to_text
from utils.platform_slugs import UniversalPlatformSlug as UPS
from utils.platform_slugs import fill_duplicate_slugs

from .base_handler import HTTPX_REQUEST_ERRORS, MetadataHandler, jarowinkler

# The API sorts by title, 100 games to a page, so an exact match can sit past page 1.
MAX_SEARCH_PAGES: Final = 5

# The manual search looks up cover art for every result returned here.
FLASHPOINT_SEARCH_RESULT_LIMIT: Final[int] = 50

QUERY_SYNTAX_PATTERN: Final = re.compile(r'[":=<>]|(?<![^\s":=<>])[-#!@]+')

# Latin accents and Japanese voicing marks, after NFD decomposition.
ACCENTED_LETTER_PATTERN: Final = re.compile(r".[\u0300-\u036f\u3099\u309a]+")


class FlashpointPlatform(TypedDict):
    slug: str
    flashpoint_id: int | None
    name: NotRequired[str]


class FlashpointGame(TypedDict):
    id: str
    title: str
    platform: str
    library: str
    series: str
    developer: str
    publisher: str
    source: str
    tags: list[str]
    original_description: str
    date_modified: str
    date_added: str
    play_mode: str
    status: str
    version: str
    release_date: str
    language: str
    notes: str


class FlashpointMetadata(TypedDict):
    franchises: list[str]
    companies: list[str]
    publishers: list[str]
    developers: list[str]
    source: str | None
    genres: list[str]
    first_release_date: str
    game_modes: list[str]
    status: str | None
    version: str | None
    language: str | None
    notes: str | None


class FlashpointRom(TypedDict):
    flashpoint_id: str | None
    name: NotRequired[str]
    summary: NotRequired[str]
    url_cover: NotRequired[str]
    url_screenshots: NotRequired[list[str]]
    flashpoint_metadata: NotRequired[FlashpointMetadata]


def to_plain_query(search_term: str) -> str:
    """Drop the characters Flashpoint reads as search operators."""
    composed = unicodedata.normalize("NFC", search_term)
    return " ".join(QUERY_SYNTAX_PATTERN.sub(" ", composed).split())


def blank_accented_letters(name: str) -> str:
    """Blank out accented letters, which Flashpoint only matches with their accent."""
    return ACCENTED_LETTER_PATTERN.sub(" ", unicodedata.normalize("NFD", name))


def parse_flashpoint_game(game_data: dict[str, Any]) -> FlashpointGame:
    return FlashpointGame(
        id=game_data["id"],
        title=game_data["title"],
        original_description=game_data.get("originalDescription", ""),
        platform=game_data.get("primaryPlatform", ""),
        library=game_data.get("library", ""),
        series=game_data.get("series", ""),
        developer=game_data.get("developer", ""),
        publisher=game_data.get("publisher", ""),
        source=game_data.get("source", ""),
        tags=game_data.get("tags", []),
        date_added=game_data.get("dateAdded", ""),
        date_modified=game_data.get("dateModified", ""),
        play_mode=game_data.get("playMode", ""),
        status=game_data.get("status", ""),
        version=game_data.get("version", ""),
        release_date=game_data.get("releaseDate", ""),
        language=game_data.get("language", ""),
        notes=game_data.get("notes", ""),
    )


def extract_flashpoint_metadata(game: FlashpointGame) -> FlashpointMetadata:
    released = parse_utc_timestamp(game.get("release_date"), ("%Y-%m-%d",))
    first_release_date = str(released) if released is not None else ""

    publishers = pydash.compact([game["publisher"]])
    developers = pydash.compact([game["developer"]])

    return FlashpointMetadata(
        franchises=pydash.compact([game["series"]]),
        companies=pydash.uniq([*developers, *publishers]),
        publishers=publishers,
        developers=developers,
        source=game["source"],
        genres=game["tags"],
        first_release_date=first_release_date,
        game_modes=pydash.compact([game["play_mode"]]),
        status=game["status"],
        version=game["version"],
        language=game["language"],
        notes=game["notes"],
    )


class FlashpointHandler(MetadataHandler):
    """
    Handler for Flashpoint Project, a service for Flash games and browser-based content.
    Only supports the "browser" platform.
    """

    def __init__(self) -> None:
        self.base_url = "https://flashpointarchive.org/api"
        self.search_url = f"{self.base_url}/search"
        self.min_similarity_score: Final = 0.75

    @classmethod
    def is_enabled(cls) -> bool:
        return FLASHPOINT_API_ENABLED

    async def _request(self, url: str, query: dict[str, Any]) -> Any:
        """
        Sends a request to Flashpoint API.

        :param url: The API endpoint URL.
        :param query: A dictionary containing the query parameters.
        :return: The decoded JSON body.
        :raises HTTPException: If the request fails or the service is unavailable.
        """
        httpx_client = ctx_httpx_client.get()

        filtered_query = {
            key: value
            for key, value in query.items()
            if value is not None and value != ""  # drop None and ""
        }
        if filtered_query:
            url = str(yarl.URL(url).update_query(**filtered_query))

        log.debug(
            "Flashpoint API request: URL=%s, Timeout=%s",
            url,
            60,
        )

        try:
            res = await httpx_client.get(url, timeout=60)
            res.raise_for_status()
            return res.json()
        except HTTPX_REQUEST_ERRORS as exc:
            log.warning("Connection error: can't connect to Flashpoint API: %s", exc)
            raise unavailable("Flashpoint API") from exc
        except json.JSONDecodeError as exc:
            log.error("Error decoding JSON response from Flashpoint API: %s", exc)
            return {}

    async def heartbeat(self) -> bool:
        async def probe() -> bool:
            games, _ = await self._search_page("", limit=1)
            return bool(games)

        return await self._heartbeat("Flashpoint API", probe)

    async def _search_page(
        self, query: str, *, page: int = 1, limit: int | None = None
    ) -> tuple[list[FlashpointGame], int]:
        """
        Fetch one page of search results.

        Args:
            query: The query, in Flashpoint's search syntax.
            page: The page number, starting at 1.
            limit: The page size, or None for the API's maximum.

        Returns:
            The games on the page and the total number of pages.
        """
        response = await self._request(
            self.search_url,
            {"query": query, "nsfw": "true", "page": page, "limit": limit},
        )
        if not isinstance(response, dict):
            return [], 0

        games = [
            parse_flashpoint_game(game_data)
            for game_data in response.get("games", [])
            if isinstance(game_data, dict) and game_data.get("id")
        ]
        return games, response.get("pages", 1)

    def _to_search_term(self, name: str) -> str:
        return self.normalize_search_term(
            blank_accented_letters(name), remove_punctuation=False
        )

    async def search_games(self, search_term: str) -> list[FlashpointGame]:
        """
        Search for games in Flashpoint database.

        :param search_term: The search term to look for.
        :return: A list of FlashpointGame objects.
        """
        games, _ = await self._search_pages(search_term)
        return games

    async def _search_pages(self, search_term: str) -> tuple[list[FlashpointGame], int]:
        """
        Search for games, reading up to `MAX_SEARCH_PAGES` pages.

        Args:
            search_term: The search term to look for.

        Returns:
            The games read and the total number of pages, read or not.
        """
        query = to_plain_query(search_term)
        # An empty query matches the whole catalogue.
        if not query:
            return [], 0

        try:
            games, pages = await self._search_page(query)
            for page in range(2, min(pages, MAX_SEARCH_PAGES) + 1):
                page_games, _ = await self._search_page(query, page=page)
                games.extend(page_games)
            return games, pages

        except Exception as exc:
            log.error("Error searching Flashpoint API: %s", exc)
            raise

    def get_platform(self, slug: str) -> FlashpointPlatform:
        """
        Get Flashpoint platform information.
        """
        if slug not in FLASHPOINT_PLATFORM_LIST:
            return FlashpointPlatform(slug=slug, flashpoint_id=None)

        platform = FLASHPOINT_PLATFORM_LIST[UPS(slug)]
        return FlashpointPlatform(
            slug=slug,
            name=platform["name"],
            flashpoint_id=platform["id"],
        )

    async def get_rom(self, fs_name: str, platform_slug: str) -> FlashpointRom:
        """
        Get ROM information from Flashpoint.

        :param fs_name: The filename to search for.
        :param platform_slug: The platform slug (must be "browser").
        :return: A FlashpointRom object.
        """
        from handler.filesystem import fs_rom_handler

        if not self.is_enabled():
            return FlashpointRom(flashpoint_id=None)

        if platform_slug not in FLASHPOINT_PLATFORM_LIST:
            return FlashpointRom(flashpoint_id=None)

        # Check if the filename is a UUID
        fs_name_no_tags = fs_rom_handler.get_file_name_with_no_tags(fs_name)
        file_uuid = fs_rom_handler.extract_uuid_v4_from_filename(fs_name_no_tags)
        if is_valid_uuid(file_uuid):
            return await self.get_rom_by_id(flashpoint_id=file_uuid)

        # Normalize the search term
        search_term = self.normalize_search_term(
            fs_name_no_tags, remove_punctuation=False
        )

        # Search for games
        games, pages = await self._search_pages(self._to_search_term(fs_name_no_tags))

        if not games:
            log.debug(f"Could not find '{search_term}' on Flashpoint")
            return FlashpointRom(flashpoint_id=None)

        # When pages are left unread, a closer title may be on one of them, so only
        # an exact match is accepted.
        game_names = [game["title"] for game in games]
        best_match, best_score = self.find_best_match(
            search_term,
            game_names,
            min_similarity_score=(
                1.0 if pages > MAX_SEARCH_PAGES else self.min_similarity_score
            ),
        )

        if best_match:
            # Find the game data for the best match
            best_game = next(
                (game for game in games if game["title"] == best_match), None
            )

            if best_game:
                log.debug(
                    f"Found Flashpoint match for '{search_term}' -> '{best_match}' (score: {best_score:.3f})"
                )

                return FlashpointRom(
                    flashpoint_id=best_game["id"],
                    name=best_game["title"],
                    summary=html_to_text(best_game["original_description"]),
                    url_cover=f"https://infinity.unstable.life/images/Logos/{best_game['id'][:2]}/{best_game['id'][2:4]}/{best_game['id']}?type=jpg",
                    url_screenshots=[
                        f"https://infinity.unstable.life/images/Screenshots/{best_game['id'][:2]}/{best_game['id'][2:4]}/{best_game['id']}?type=jpg"
                    ],
                    flashpoint_metadata=extract_flashpoint_metadata(best_game),
                )

        log.debug(f"No good match found for '{search_term}' on Flashpoint")
        return FlashpointRom(flashpoint_id=None)

    async def get_matched_roms_by_name(
        self, fs_name: str, platform_slug: str
    ) -> list[FlashpointRom]:
        """
        Get the closest titles to a name from Flashpoint, best first.

        Args:
            fs_name (str): The filesystem name of the ROM.
            platform_slug (str): The platform slug.
        """
        from handler.filesystem import fs_rom_handler

        if not self.is_enabled():
            return []

        if platform_slug not in FLASHPOINT_PLATFORM_LIST:
            return []

        name = fs_rom_handler.get_file_name_with_no_tags(fs_name)
        games = await self.search_games(self._to_search_term(name))

        wanted = self.normalize_search_term(name)
        games.sort(
            key=lambda game: jarowinkler.similarity(
                wanted, self.normalize_search_term(game["title"])
            ),
            reverse=True,
        )
        return [
            FlashpointRom(
                flashpoint_id=game["id"],
                name=game["title"],
                summary=html_to_text(game["original_description"]),
                url_cover=f"https://infinity.unstable.life/images/Logos/{game['id'][:2]}/{game['id'][2:4]}/{game['id']}?type=jpg",
                url_screenshots=[
                    f"https://infinity.unstable.life/images/Screenshots/{game['id'][:2]}/{game['id'][2:4]}/{game['id']}?type=jpg"
                ],
                flashpoint_metadata=extract_flashpoint_metadata(game),
            )
            for game in games[:FLASHPOINT_SEARCH_RESULT_LIMIT]
        ]

    async def get_rom_by_id(self, flashpoint_id: str) -> FlashpointRom:
        """
        Get ROM information by Flashpoint ID.

        :param flashpoint_id: The Flashpoint game ID.
        :return: A FlashpointRom object.
        """
        if not FLASHPOINT_API_ENABLED:
            return FlashpointRom(flashpoint_id=None)

        if not flashpoint_id:
            return FlashpointRom(flashpoint_id=None)

        try:
            # Flashpoint's IDs are lowercase, and an `id:` query also matches part of one.
            flashpoint_id = flashpoint_id.strip().lower()
            games, _ = await self._search_page(f"id:{flashpoint_id}", limit=1)
            if not games or games[0]["id"] != flashpoint_id:
                return FlashpointRom(flashpoint_id=None)

            game = games[0]
            return FlashpointRom(
                flashpoint_id=game["id"],
                name=game["title"],
                summary=html_to_text(game["original_description"]),
                url_cover=f"https://infinity.unstable.life/images/Logos/{game['id'][:2]}/{game['id'][2:4]}/{game['id']}?type=jpg",
                url_screenshots=[
                    f"https://infinity.unstable.life/images/Screenshots/{game['id'][:2]}/{game['id'][2:4]}/{game['id']}?type=jpg"
                ],
                flashpoint_metadata=extract_flashpoint_metadata(game),
            )

        except Exception as exc:
            log.error("Error getting ROM by ID from Flashpoint API: %s", exc)
            raise


class SlugToFlashpointId(TypedDict):
    id: int
    name: str


FLASHPOINT_PLATFORM_LIST: dict[UPS, SlugToFlashpointId] = {
    UPS.BROWSER: {"id": 1, "name": "Browser (Flash/HTML5)"}
}

fill_duplicate_slugs(FLASHPOINT_PLATFORM_LIST)
