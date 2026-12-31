"""The wide hero banner a provider's metadata records, stored like any other scraped media."""

from typing import NotRequired, TypedDict

from config.config_manager import MetadataMediaType
from models.rom import Rom


class HeroMedia(TypedDict):
    hero_url: NotRequired[str | None]
    hero_path: NotRequired[str | None]


def heroes_enabled() -> bool:
    from handler.metadata.ss_handler import get_preferred_media_types

    return MetadataMediaType.HERO in get_preferred_media_types()


def hero_path(rom: Rom) -> str:
    """Where the rom's hero is stored, shared by every provider that offers one."""
    from handler.filesystem import fs_resource_handler

    folder = fs_resource_handler.get_media_resources_path(
        rom.platform_id, rom.id, MetadataMediaType.HERO
    )
    return f"{folder}/hero.png"
