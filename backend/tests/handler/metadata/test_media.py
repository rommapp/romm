from typing import Any
from unittest.mock import patch

import pytest

from config.config_manager import MetadataMediaType
from handler.metadata.media import get_preferred_media_types, record_media_paths
from models.rom import Rom

ROM = Rom(id=7, platform_id=3)


def _record(
    metadata: dict[str, Any] | None,
    types: list[MetadataMediaType],
    preferred: list[MetadataMediaType],
) -> dict[str, Any] | None:
    with patch(
        "handler.metadata.media.get_preferred_media_types", return_value=preferred
    ):
        record_media_paths(ROM, metadata, types)
    return metadata


@pytest.mark.parametrize(
    ("media_type", "file_name"),
    [
        (MetadataMediaType.HERO, "hero.png"),
        (MetadataMediaType.VIDEO, "video.mp4"),
        (MetadataMediaType.VIDEO_NORMALIZED, "video-normalized.mp4"),
    ],
)
def test_a_wanted_url_gets_its_path(media_type: MetadataMediaType, file_name: str):
    metadata = {f"{media_type.value}_url": "https://h/file"}

    assert _record(metadata, [media_type], [media_type]) == {
        f"{media_type.value}_url": "https://h/file",
        f"{media_type.value}_path": f"roms/3/7/{media_type.value}/{file_name}",
    }


@pytest.mark.parametrize(
    ("url", "stored", "preferred"),
    [
        (None, True, True),
        ("https://h/file", False, True),
        ("https://h/file", True, False),
    ],
    ids=["no_url", "not_stored_for_the_provider", "not_wanted"],
)
def test_other_media_gets_no_path(url: str | None, stored: bool, preferred: bool):
    hero = [MetadataMediaType.HERO]

    assert _record(
        {"hero_url": url}, hero if stored else [], hero if preferred else []
    ) == {"hero_url": url}


def test_a_miss_without_metadata_is_left_alone():
    hero = [MetadataMediaType.HERO]
    assert _record(None, hero, hero) is None


def test_the_preferred_types_come_from_the_config():
    assert all(isinstance(m, MetadataMediaType) for m in get_preferred_media_types())
