"""The wide hero banner recorded in a provider's metadata and stored like other scraped media."""

from typing import NotRequired, TypedDict

from config.config_manager import MetadataMediaType
from handler.filesystem import fs_resource_handler
from models.rom import Rom

from .ss_handler import get_preferred_media_types


class HeroMedia(TypedDict):
    hero_url: NotRequired[str | None]
    hero_path: NotRequired[str | None]


def heroes_enabled() -> bool:
    return MetadataMediaType.HERO in get_preferred_media_types()


def hero_path(rom: Rom) -> str:
    """Where the rom's hero is stored, shared by every provider that offers one."""
    folder = fs_resource_handler.get_media_resources_path(
        rom.platform_id, rom.id, MetadataMediaType.HERO
    )
    return f"{folder}/hero.png"


def record_hero_path(rom: Rom, metadata: HeroMedia | None) -> None:
    """Point the metadata at the rom's hero file, which the scan then downloads."""
    if metadata and metadata.get("hero_url") and heroes_enabled():
        metadata["hero_path"] = hero_path(rom)
