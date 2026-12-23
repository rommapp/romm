from typing import Literal

from handler.metadata.base_handler import CoverResource

from .base import BaseModel

CoverProvider = Literal["sgdb", "steam", "gog"]


class SearchRomSchema(BaseModel):
    id: int | None = None
    igdb_id: int | None = None
    moby_id: int | None = None
    ss_id: int | None = None
    sgdb_id: int | None = None
    flashpoint_id: str | None = None
    launchbox_id: int | None = None
    demozoo_id: int | None = None
    steam_id: int | None = None
    gog_id: int | None = None
    ifdb_id: str | None = None
    libretro_id: str | None = None
    platform_id: int
    name: str
    slug: str = ""
    summary: str = ""
    igdb_url_cover: str = ""
    moby_url_cover: str = ""
    ss_url_cover: str = ""
    sgdb_url_cover: str = ""
    flashpoint_url_cover: str = ""
    launchbox_url_cover: str = ""
    demozoo_url_cover: str = ""
    steam_url_cover: str = ""
    gog_url_cover: str = ""
    ifdb_url_cover: str = ""
    libretro_url_cover: str = ""
    is_unidentified: bool
    is_identified: bool


class SearchCoverSchema(BaseModel):
    provider: CoverProvider
    name: str
    resources: list[CoverResource]
