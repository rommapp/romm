from datetime import datetime
from typing import Any

from tools.seeding.catalog.pools import DISC_HINTS, EXTENSIONS_BY_SLUG
from tools.seeding.chance import Ids

from adapters.services.igdb import IGDB_PLATFORM_LIST
from handler.metadata.moby_handler import MOBYGAMES_PLATFORM_LIST
from handler.metadata.ss_handler import SCREENSAVER_PLATFORM_LIST


def build_platform_pool() -> list[dict[str, Any]]:
    """Real platform definitions joined across IGDB/Moby/ScreenScraper."""
    pool: list[dict[str, Any]] = []
    for ups, igdb in IGDB_PLATFORM_LIST.items():
        moby = MOBYGAMES_PLATFORM_LIST.get(ups)
        ss = SCREENSAVER_PLATFORM_LIST.get(ups)
        slug = igdb["slug"]
        pool.append(
            {
                "ups": ups,
                "slug": slug,
                "name": igdb["name"],
                "category": igdb.get("category") or "",
                "generation": igdb.get("generation"),
                "family_name": igdb.get("family_name") or "",
                "family_slug": igdb.get("family_slug") or "",
                "url": igdb.get("url") or "",
                "url_logo": igdb.get("url_logo") or "",
                "igdb_id": igdb.get("id"),
                "moby_id": moby.get("id") if moby else None,
                "ss_id": ss.get("id") if ss else None,
                "extensions": EXTENSIONS_BY_SLUG.get(
                    slug,
                    (
                        ["chd", "iso", "cue"]
                        if any(h in slug for h in DISC_HINTS)
                        else ["zip", "bin", "rom"]
                    ),
                ),
            }
        )
    return pool


def platform_rows(
    ids: Ids, platforms: list[dict[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    rows = []
    for p in platforms:
        pid = ids.take("platforms")
        p["id"] = pid
        rows.append(
            {
                "id": pid,
                "name": p["name"],
                "slug": p["slug"],
                "fs_slug": p["slug"],
                "igdb_id": p["igdb_id"],
                "moby_id": p["moby_id"],
                "ss_id": p["ss_id"],
                "igdb_slug": p["slug"],
                "category": p["category"],
                "generation": p["generation"],
                "family_name": p["family_name"],
                "family_slug": p["family_slug"],
                "url": p["url"],
                "url_logo": p["url_logo"],
                "aspect_ratio": "2 / 3",
                "missing_from_fs": False,
                "created_at": now,
                "updated_at": now,
            }
        )
    return rows
