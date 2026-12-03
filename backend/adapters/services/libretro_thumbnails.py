import json
from html.parser import HTMLParser
from typing import cast
from urllib.parse import quote, unquote

import httpx2
import yarl

from adapters.services.libretro_thumbnails_types import LibretroArtType
from adapters.services.provider_http import send_request
from handler.redis_handler import async_cache
from logger.logger import log
from utils import get_version

LIBRETRO_THUMBNAIL_ROOT = "https://thumbnails.libretro.com"
LIBRETRO_LISTING_CACHE_KEY = "romm:libretro:listing"
LIBRETRO_LISTING_CACHE_TTL = 60 * 60 * 24  # 24 hours
# Not every system has every art type, so misses are cached too, on a shorter
# TTL in case the directory is added upstream later.
LIBRETRO_MISSING_LISTING_CACHE_TTL = 60 * 60  # 1 hour
# Statuses that mean the directory isn't there, as opposed to a request that
# could succeed on a retry (429, 408, 403, 5xx).
LIBRETRO_MISSING_LISTING_STATUSES = frozenset({404, 410})
LIBRETRO_LISTING_TIMEOUT = 60  # seconds
LIBRETRO_HEAD_TIMEOUT = 10  # seconds


class _AnchorHrefParser(HTMLParser):
    """Collects filenames from href attributes of <a> tags in an Apache autoindex page."""

    def __init__(self) -> None:
        super().__init__()
        self.filenames: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        for name, value in attrs:
            if name != "href" or not value:
                continue
            # Skip sort/parent/query links exposed by Apache autoindex.
            if value.startswith(("?", "/", "#")) or ".." in value:
                return
            # Only keep image files, since libretro stores PNGs.
            decoded = unquote(value)
            if decoded.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                self.filenames.append(decoded)
            return


class LibretroThumbnailsService:
    """Service to interact with the libretro thumbnail server.

    The server hosts Apache-style directory listings of per-system PNG art at
    https://thumbnails.libretro.com/{System}/{Named_Boxarts|Named_Titles|Named_Logos|Named_Snaps}/
    """

    def __init__(self, base_url: str | None = None) -> None:
        self.url = yarl.URL(base_url or LIBRETRO_THUMBNAIL_ROOT)

    @staticmethod
    def _cache_key(system_name: str, art_type: LibretroArtType) -> str:
        return f"{LIBRETRO_LISTING_CACHE_KEY}:{system_name}:{art_type.value}"

    @staticmethod
    def build_art_url(
        system_name: str, art_type: LibretroArtType, filename: str
    ) -> str:
        subdir = f"{system_name}/{art_type.value}"
        return (
            f"{LIBRETRO_THUMBNAIL_ROOT}/{quote(subdir, safe='/')}"
            f"/{quote(filename, safe='')}"
        )

    async def fetch_listing(
        self, system_name: str, art_type: LibretroArtType
    ) -> list[str]:
        """Return the list of art filenames for a given system + art type.

        Cached in Redis with a 24h TTL to avoid hammering the libretro server.
        """
        cache_key = self._cache_key(system_name, art_type)

        cached = await async_cache.get(cache_key)
        if cached:
            try:
                return cast(list[str], json.loads(cached))
            except json.JSONDecodeError:
                log.warning("Invalid cached libretro listing for %s", cache_key)

        subdir = f"{system_name}/{art_type.value}"
        url = f"{self.url}/{quote(subdir, safe='/')}/?F=2"

        try:
            res = await send_request(
                "GET",
                url,
                headers={"user-agent": f"RomM/{get_version()}"},
                request_timeout=LIBRETRO_LISTING_TIMEOUT,
            )
            res.raise_for_status()
            body = res.text
        except httpx2.HTTPStatusError as exc:
            status = exc.response.status_code
            log.warning(
                "Libretro listing request failed with status %s for URL: %s",
                status,
                url,
            )
            # An absent directory won't reappear between ROMs of the same
            # platform, so remember it. Anything retryable stays uncached.
            if status in LIBRETRO_MISSING_LISTING_STATUSES:
                await self._cache_listing(
                    cache_key, [], ttl=LIBRETRO_MISSING_LISTING_CACHE_TTL
                )
            return []
        # The overall bound raises a bare TimeoutError, not an httpx2 error.
        except (httpx2.HTTPError, TimeoutError) as exc:
            log.warning("Libretro listing request failed for URL %s: %s", url, exc)
            return []

        parser = _AnchorHrefParser()
        parser.feed(body)
        filenames = parser.filenames

        await self._cache_listing(cache_key, filenames, ttl=LIBRETRO_LISTING_CACHE_TTL)

        return filenames

    @staticmethod
    async def _cache_listing(cache_key: str, filenames: list[str], *, ttl: int) -> None:
        try:
            await async_cache.set(cache_key, json.dumps(filenames), ex=ttl)
        except Exception as exc:  # pragma: no cover - cache is best-effort
            log.warning("Failed to cache libretro listing %s: %s", cache_key, exc)

    async def head(self) -> bool:
        """Lightweight connectivity check against the thumbnail server root."""
        try:
            res = await send_request(
                "HEAD",
                str(self.url),
                headers={"user-agent": f"RomM/{get_version()}"},
                request_timeout=LIBRETRO_HEAD_TIMEOUT,
            )
            return res.status_code < 500
        except (httpx2.HTTPError, TimeoutError):
            return False
