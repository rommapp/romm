"""The media files a provider's metadata records, which a scan then downloads."""

from collections.abc import Iterable, Mapping
from typing import Any, Final, NotRequired, TypedDict, cast

from config.config_manager import MetadataMediaType
from config.config_manager import config_manager as cm
from handler.filesystem import fs_resource_handler
from models.rom import Rom

# Every other type is stored as `<type>.png`.
_FILE_NAMES: Final = {
    MetadataMediaType.VIDEO: "video.mp4",
    MetadataMediaType.VIDEO_NORMALIZED: "video-normalized.mp4",
}


class HeroMedia(TypedDict):
    hero_url: NotRequired[str | None]
    hero_path: NotRequired[str | None]


def get_preferred_media_types() -> list[MetadataMediaType]:
    """The media types the config asks scans to download."""
    return [MetadataMediaType(media) for media in cm.get_config().SCAN_MEDIA]


def heroes_enabled() -> bool:
    return MetadataMediaType.HERO in get_preferred_media_types()


def record_media_paths(
    rom: Rom,
    metadata: Mapping[str, object] | None,
    media_types: Iterable[MetadataMediaType],
) -> None:
    """Record where each media file the config asks for is stored, beside its URL.

    Args:
        metadata: The provider's metadata, updated in place with a
            `<type>_path` for each `<type>_url` to download. The path
            is the same whichever provider the file comes from.
        media_types: The media types to store for this provider.
    """
    if not metadata:
        return
    paths = cast(dict[str, Any], metadata)
    preferred = get_preferred_media_types()
    for media_type in media_types:
        if media_type in preferred and metadata.get(f"{media_type.value}_url"):
            folder = fs_resource_handler.get_media_resources_path(
                rom.platform_id, rom.id, media_type
            )
            file_name = _FILE_NAMES.get(media_type, f"{media_type.value}.png")
            paths[f"{media_type.value}_path"] = f"{folder}/{file_name}"
