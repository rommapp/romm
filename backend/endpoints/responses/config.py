from typing import TypedDict

from config.config_manager import (
    ConvertoConfig,
    EjsControls,
    MetadataMediaType,
    NetplayICEServer,
)


class ConfigResponse(TypedDict):
    CONFIG_FILE_MOUNTED: bool
    CONFIG_FILE_WRITABLE: bool
    CONFIG_FILE_PARSE_ERROR: str | None
    EXCLUDED_PLATFORMS: list[str]
    EXCLUDED_SINGLE_EXT: list[str]
    EXCLUDED_SINGLE_FILES: list[str]
    EXCLUDED_MULTI_FILES: list[str]
    EXCLUDED_MULTI_PARTS_EXT: list[str]
    EXCLUDED_MULTI_PARTS_FILES: list[str]
    DEFAULT_EXCLUDED_PLATFORM_DIRS: list[str]
    DEFAULT_EXCLUDED_MULTI_FILE_DIRS: list[str]
    DEFAULT_EXCLUDED_FILES: list[str]
    DEFAULT_EXCLUDED_EXTENSIONS: list[str]
    PLATFORMS_BINDING: dict[str, str]
    PLATFORMS_VERSIONS: dict[str, str]
    SKIP_HASH_CALCULATION: bool
    EJS_DEBUG: bool
    EJS_CACHE_ENABLED: bool
    EJS_CACHE_LIMIT: int | None
    EJS_DISABLE_AUTO_UNLOAD: bool
    EJS_DISABLE_BATCH_BOOTUP: bool
    EJS_ENABLE_AUTO_SAVE_SYNC: bool
    EJS_NETPLAY_ENABLED: bool
    EJS_NETPLAY_ICE_SERVERS: list[NetplayICEServer]
    EJS_DEFAULT_CORES: dict[str, str]
    EJS_SETTINGS: dict[str, dict[str, str]]
    EJS_CONTROLS: dict[str, EjsControls]
    SCAN_METADATA_PRIORITY: list[str]
    SCAN_ARTWORK_PRIORITY: list[str]
    SCAN_ARTWORK_PRIORITY_OVERRIDES: dict[str, list[str]]
    SCAN_REGION_PRIORITY: list[str]
    SCAN_LANGUAGE_PRIORITY: list[str]
    SCAN_MEDIA: list[str]
    # The origin of the configured Hasheous server. Null for anonymous callers, or
    # when the configured URL is invalid.
    HASHEOUS_URL: str | None
    GAMELIST_AUTO_EXPORT_ON_SCAN: bool
    GAMELIST_MEDIA_THUMBNAIL: MetadataMediaType
    GAMELIST_MEDIA_IMAGE: MetadataMediaType
    PEGASUS_AUTO_EXPORT_ON_SCAN: bool
    CONVERTO: ConvertoConfig
    # Platform slug -> the formats its library can be stored in.
    CONVERTO_LIBRARY_TARGETS: dict[str, list[str]]
