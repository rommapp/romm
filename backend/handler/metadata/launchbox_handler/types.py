import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, NotRequired, TypedDict

from config import METADATA_DUMPS_PATH, ROMM_BASE_PATH
from handler.lookup.dump_store import DumpStore

from ..base_handler import BaseRom, provider_tag_regex

LAUNCHBOX_METADATA_TABLE: Final[str] = "metadata"
LAUNCHBOX_NAME_TABLE: Final[str] = "names"
LAUNCHBOX_ALTERNATE_NAME_TABLE: Final[str] = "alternate_names"
LAUNCHBOX_FOLDED_NAME_TABLE: Final[str] = "folded_names"
LAUNCHBOX_FOLDED_ALTERNATE_NAME_TABLE: Final[str] = "folded_alternate_names"
LAUNCHBOX_LONG_VOWEL_NAME_TABLE: Final[str] = "long_vowel_names"
LAUNCHBOX_IMAGE_TABLE: Final[str] = "images"
LAUNCHBOX_MAME_TABLE: Final[str] = "mame"
LAUNCHBOX_FILES_TABLE: Final[str] = "files"

LAUNCHBOX_METADATA_STORE: Final[DumpStore] = DumpStore(
    Path(METADATA_DUMPS_PATH),
    "launchbox",
    "v2",
    (
        LAUNCHBOX_METADATA_TABLE,
        LAUNCHBOX_NAME_TABLE,
        LAUNCHBOX_ALTERNATE_NAME_TABLE,
        LAUNCHBOX_FOLDED_NAME_TABLE,
        LAUNCHBOX_FOLDED_ALTERNATE_NAME_TABLE,
        LAUNCHBOX_LONG_VOWEL_NAME_TABLE,
        LAUNCHBOX_IMAGE_TABLE,
        LAUNCHBOX_MAME_TABLE,
        LAUNCHBOX_FILES_TABLE,
    ),
    required_table=LAUNCHBOX_METADATA_TABLE,
)

LAUNCHBOX_LOCAL_DIR: Final[Path] = Path(ROMM_BASE_PATH) / "launchbox"
LAUNCHBOX_PLATFORMS_DIR: Final[Path] = LAUNCHBOX_LOCAL_DIR / "Data" / "Platforms"
LAUNCHBOX_IMAGES_DIR: Final[Path] = LAUNCHBOX_LOCAL_DIR / "Images"
LAUNCHBOX_MANUALS_DIR: Final[Path] = LAUNCHBOX_LOCAL_DIR / "Manuals"
LAUNCHBOX_VIDEOS_DIR: Final[Path] = LAUNCHBOX_LOCAL_DIR / "Videos"

# Regex to detect LaunchBox ID tags in filenames like (launchbox-12345)
LAUNCHBOX_TAG_REGEX = provider_tag_regex("launchbox")
DASH_COLON_REGEX = re.compile(r"\s?-\s")


class LaunchboxImage(TypedDict):
    url: str
    type: NotRequired[str]
    region: NotRequired[str]


# What each table keeps of its dump element: the fields its reader reads, and
# never one the key already carries.
LAUNCHBOX_IMAGE_FIELDS: Final[frozenset[str]] = frozenset(
    {"FileName", "Type", "Region"}
)
LAUNCHBOX_FILE_FIELDS: Final[frozenset[str]] = frozenset({"GameName"})
LAUNCHBOX_MAME_FIELDS: Final[frozenset[str]] = frozenset({"Name"})


class LaunchboxPlatform(TypedDict):
    slug: str
    launchbox_id: int | None
    name: NotRequired[str]
    images: NotRequired[list[LaunchboxImage]]


class LaunchboxMetadata(TypedDict):
    first_release_date: int | None
    max_players: NotRequired[int]
    release_type: NotRequired[str]
    cooperative: NotRequired[bool]
    youtube_video_id: NotRequired[str]
    community_rating: NotRequired[float]
    community_rating_count: NotRequired[int]
    wikipedia_url: NotRequired[str]
    esrb: NotRequired[str]
    genres: NotRequired[list[str]]
    companies: NotRequired[list[str]]
    publishers: NotRequired[list[str]]
    developers: NotRequired[list[str]]
    images: list[LaunchboxImage]
    box2d_url: NotRequired[str]
    box2d_back_url: NotRequired[str]
    box2d_side_url: NotRequired[str]
    box3d_url: NotRequired[str]
    video_url: NotRequired[str]
    # A path is cleared to None when its download fails
    box2d_path: NotRequired[str | None]
    box2d_back_path: NotRequired[str | None]
    box2d_side_path: NotRequired[str | None]
    box3d_path: NotRequired[str | None]
    video_path: NotRequired[str | None]


class LaunchboxRom(BaseRom):
    launchbox_id: int | None
    launchbox_metadata: NotRequired[LaunchboxMetadata]


class LocalMediaContext(TypedDict):
    base: Path
    stems: list[str]
    preferred_regions: list[str]
    region_shortcodes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MediaRequest:
    platform_name: str | None
    fs_name: str
    title: str
    region_hint: str | None
    remote_images: list[dict[str, Any]] | None
    remote_enabled: bool
    # Provider region shortcodes (e.g. "us", "eu") ordered by preference, used
    # to pick a region-matched remote cover. Derived from the ROM filename.
    region_shortcodes: tuple[str, ...] = ()
