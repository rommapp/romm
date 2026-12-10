import dataclasses
import enum
import functools
import glob
import json
import os
import posixpath
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, NotRequired, Self, TextIO, TypedDict

import yaml
from sqlalchemy import URL
from yaml.loader import SafeLoader

from adapters.services.rom_converto import normalize_platform_formats
from config import (
    DB_HOST,
    DB_NAME,
    DB_PASSWD,
    DB_PORT,
    DB_QUERY_JSON,
    DB_USER,
    LIBRARY_BASE_PATH,
    ROM_UPLOAD_ASSEMBLING_EXT,
    ROMM_BASE_PATH,
    ROMM_DB_DRIVER,
)
from exceptions.config_exceptions import ConfigNotWritableException
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from utils.database import get_nested

# Macros of a library structure template. `{platform}` is the platform folder and
# `{game}` is the terminal, marking where the game itself begins.
STRUCTURE_PLATFORM: Final = "platform"
STRUCTURE_GAME: Final = "game"
# Retrom spells the library root out; a RomM template is already relative to it.
_STRUCTURE_RESERVED_ROOT: Final = "library"

# Keys of `filesystem.structure` that name a layout rather than a platform.
STRUCTURE_DEFAULT_KEY: Final = "default"
STRUCTURE_FIRMWARE_KEY: Final = "firmware"
RESERVED_STRUCTURE_KEYS: Final = frozenset(
    {STRUCTURE_DEFAULT_KEY, STRUCTURE_FIRMWARE_KEY}
)

# Folder-name keys 5.2 wrote to config.yml, with the default each one had.
RETIRED_FOLDER_KEYS: Final = {"roms_folder": "roms", "firmware_folder": "bios"}

STRUCTURE_DOCS_URL: Final = (
    "https://docs.romm.app/latest/getting-started/folder-structure/"
)

DEFAULT_ROM_STRUCTURE: Final = "roms/{platform}/{game}"
DEFAULT_FIRMWARE_STRUCTURE: Final = "bios/{platform}"


@dataclass(frozen=True)
class StructureLevel:
    """One directory level between a platform's folder and its games.

    ``literal`` is the exact folder name to match, or ``None`` for a wildcard
    macro level (``{region}``, ``{category}``, …) that matches any folder.
    """

    literal: str | None


@dataclass(frozen=True)
class StructureTemplate:
    """One parsed ROM layout, relative to the library root."""

    platform_dir: tuple[str, ...]
    levels: tuple[StructureLevel, ...]

    def platform_path(self, fs_slug: str) -> str:
        """The platform's own folder."""
        return "/".join((*self.platform_dir, fs_slug))

    def games_dir(self, fs_slug: str) -> str:
        """Where the platform's games start, as far as the template pins it down.

        Stops at the first wildcard, which is then an ancestor of the games.
        """
        literals: list[str] = []
        for level in self.levels:
            if level.literal is None:
                break
            literals.append(level.literal)
        return "/".join((*self.platform_dir, fs_slug, *literals))

    @property
    def has_wildcard_levels(self) -> bool:
        return any(level.literal is None for level in self.levels)


@dataclass(frozen=True)
class FirmwareTemplate:
    """One parsed firmware layout: literal sections around the platform folder."""

    platform_dir: tuple[str, ...]
    subdir: tuple[str, ...]

    def firmware_dir(self, fs_slug: str) -> str:
        """The folder holding the platform's firmware."""
        return "/".join((*self.platform_dir, fs_slug, *self.subdir))


def _template_sections(template: str) -> list[str]:
    sections = [section for section in template.split("/") if section != ""]
    if not sections:
        raise ValueError("template is empty")
    for section in sections:
        # No directory listing ever yields these, so a template carrying one
        # would discover nothing and mark the platform's roms missing.
        if section in (".", ".."):
            raise ValueError(f"'{section}' is not a folder name")
    return sections


def _macro_name(section: str) -> str | None:
    """The macro inside a braced section, or ``None`` when it is a folder name."""
    if section.startswith("{") and section.endswith("}"):
        name = section[1:-1].strip()
        if not name:
            raise ValueError("empty macro '{}'")
        if name == _STRUCTURE_RESERVED_ROOT:
            raise ValueError(
                "'{library}' is not supported: a template is already relative to "
                "the library root"
            )
        return name
    if "{" in section or "}" in section:
        raise ValueError(f"malformed macro in section '{section}'")
    return None


def _split_at_platform(
    sections: list[str], fs_slug: str | None
) -> tuple[list[str], list[str]]:
    """Split sections around the platform one, returning what precedes and follows.

    Sections before it must be literal so the folder to enumerate platforms in
    is a single known path. ``fs_slug`` also accepts that platform's own name
    there, in place of ``{platform}``.
    """
    for index, section in enumerate(sections):
        name = _macro_name(section)
        is_platform = name == STRUCTURE_PLATFORM or (
            name is None and fs_slug is not None and section == fs_slug
        )
        if is_platform:
            before = sections[:index]
            for preceding in before:
                if _macro_name(preceding) is not None:
                    raise ValueError(
                        f"'{preceding}' cannot be a macro: every section before the "
                        "platform folder must be a literal folder name"
                    )
            return before, sections[index + 1 :]

    if fs_slug is not None:
        raise ValueError(
            f"template must contain '{{platform}}' or the '{fs_slug}' folder name"
        )
    raise ValueError("template must contain '{platform}'")


def parse_structure_template(
    template: str, fs_slug: str | None = None
) -> StructureTemplate:
    """Parse one ROM layout template into the platform folder and levels it describes.

    Syntax mirrors Retrom: a ``/``-separated path relative to the library root,
    where a braced section is a macro and a bare one is a literal folder name.

    Args:
        fs_slug: The platform the template belongs to, which may name its folder
            literally instead of using ``{platform}``.

    Raises ``ValueError`` on an invalid template.
    """
    sections = _template_sections(template)

    if _macro_name(sections[-1]) != STRUCTURE_GAME:
        raise ValueError(
            "template must end with '{game}', marking where the game itself begins"
        )
    platform_dir, after = _split_at_platform(sections[:-1], fs_slug)

    levels: list[StructureLevel] = []
    for section in after:
        name = _macro_name(section)
        if name in (STRUCTURE_PLATFORM, STRUCTURE_GAME):
            raise ValueError(f"'{{{name}}}' can only appear once")
        # Any other braced section is an organizational wildcard directory level.
        levels.append(StructureLevel(literal=section if name is None else None))

    return StructureTemplate(platform_dir=tuple(platform_dir), levels=tuple(levels))


def parse_firmware_template(template: str) -> FirmwareTemplate:
    """Parse the firmware layout template into the folder it points each platform at.

    Raises ``ValueError`` on an invalid template.
    """
    platform_dir, after = _split_at_platform(_template_sections(template), None)

    for section in after:
        name = _macro_name(section)
        if name == STRUCTURE_GAME:
            raise ValueError(
                "'{game}' is not supported here: the firmware template points at a "
                "folder, not at games"
            )
        if name is not None:
            raise ValueError(
                f"'{section}' cannot be a macro: the firmware template takes literal "
                "folder names around '{platform}'"
            )

    return FirmwareTemplate(platform_dir=tuple(platform_dir), subdir=tuple(after))


def parse_platform_templates(
    value: str | list[str], fs_slug: str | None = None
) -> tuple[StructureTemplate, ...]:
    """Parse a platform's `filesystem.structure` value into its templates.

    A platform may declare a single template (string) or several (list). The
    list form lets one platform mix layouts, e.g. games directly in the platform
    folder plus games inside grouping subfolders::

        nes:
          - "roms/{platform}/{game}"
          - "roms/{platform}/{category}/{game}"

    Discovery is the union of all listed templates. Raises ``ValueError`` if any
    template is invalid.
    """
    templates = [value] if isinstance(value, str) else list(value)
    return tuple(
        parse_structure_template(template, fs_slug=fs_slug) for template in templates
    )


def _platform_first_layout(folder: str) -> bool | None:
    """Whether the library keeps `folder` inside each platform folder.

    `<folder>` at the library root wins when both layouts exist. Returns ``None``
    when neither does, as in an empty or not yet mounted library.
    """
    if os.path.isdir(os.path.join(LIBRARY_BASE_PATH, folder)):
        return False
    pattern = os.path.join(LIBRARY_BASE_PATH, "*", glob.escape(folder))
    if any(os.path.isdir(match) for match in glob.iglob(pattern)):
        return True
    return None


ROMM_USER_CONFIG_PATH: Final = f"{ROMM_BASE_PATH}/config"
ROMM_USER_CONFIG_FILE: Final = f"{ROMM_USER_CONFIG_PATH}/config.yml"
ROMM_USER_SHADERS_PATH: Final = f"{ROMM_USER_CONFIG_PATH}/shaders"
SQLITE_DB_BASE_PATH: Final = f"{ROMM_BASE_PATH}/database"
DEFAULT_EXCLUDED_EXTENSIONS: Final = [
    "db",
    "tmp",
    "bak",
    "lock",
    "log",
    "cache",
    "crdownload",
    ROM_UPLOAD_ASSEMBLING_EXT,
]
DEFAULT_EXCLUDED_FILES: Final = [
    ".DS_Store",
    ".localized",
    ".Trashes",
    ".stfolder",
    "@SynoResource",
    "*:Zone.Identifier",
    "gamelist.xml",
    "metadata.pegasus.txt",
]
# Library-root folders that are never a platform.
DEFAULT_EXCLUDED_PLATFORM_DIRS: Final = [
    "@eaDir",
    "assets",
    "__MACOSX",
    "#recycle",
    "$RECYCLE.BIN",
    ".Trash-*",
    ".stfolder",
    ".Spotlight-V100",
    ".fseventsd",
    ".DocumentRevisions-V100",
    "System Volume Information",
]
# The per-media-type folders beside the ROMs, at <platform>/<folder>/<rom>.<ext>.
# ES-DE and Batocera resolve media here by name; the Pegasus export shares them.
PLATFORM_MEDIA_DIRS: Final = {
    "image": "images",
    "box2d": "covers",
    "box2d_back": "backcovers",
    "box3d": "3dboxes",
    "bezel": "bezels",
    "fanart": "fanart",
    "manual": "manuals",
    "marquee": "marquees",
    "miximage": "miximages",
    "miximage_v2": "miximages_v2",
    "physical": "physicalmedia",
    "screenshot": "screenshots",
    "thumbnail": "thumbnails",
    "title_screen": "titlescreens",
    "video": "videos",
}
# Folders inside a platform that are never a multi-file ROM (a ROM whose parts
# live in a directory). Scraper media output lands here, so it is skipped too.
DEFAULT_EXCLUDED_MULTI_FILE_DIRS: Final = sorted(
    {*DEFAULT_EXCLUDED_PLATFORM_DIRS, *PLATFORM_MEDIA_DIRS.values()}
)


class ExclusionType(enum.StrEnum):
    """The `Config` fields an exclusion write may target."""

    EXCLUDED_PLATFORMS = "EXCLUDED_PLATFORMS"
    EXCLUDED_SINGLE_EXT = "EXCLUDED_SINGLE_EXT"
    EXCLUDED_SINGLE_FILES = "EXCLUDED_SINGLE_FILES"
    EXCLUDED_MULTI_FILES = "EXCLUDED_MULTI_FILES"
    EXCLUDED_MULTI_PARTS_EXT = "EXCLUDED_MULTI_PARTS_EXT"
    EXCLUDED_MULTI_PARTS_FILES = "EXCLUDED_MULTI_PARTS_FILES"


class EjsControlsButton(TypedDict):
    value: NotRequired[str]  # Keyboard key
    value2: NotRequired[str]  # Controller button


class MetadataMediaType(enum.StrEnum):
    BEZEL = "bezel"
    BOX2D = "box2d"
    BOX2D_BACK = "box2d_back"
    BOX2D_SIDE = "box2d_side"
    BOX3D = "box3d"
    MIXIMAGE = "miximage"
    MIXIMAGE_V2 = "miximage_v2"
    PHYSICAL = "physical"
    SCREENSHOT = "screenshot"
    TITLE_SCREEN = "title_screen"
    MARQUEE = "marquee"
    LOGO = "logo"
    FANART = "fanart"
    VIDEO = "video"
    VIDEO_NORMALIZED = "video_normalized"
    MANUAL = "manual"


# User-facing scan.priority.* keys that each override SCAN_ARTWORK_PRIORITY for a
# single artwork field. Maps the config key to the Rom field it controls.
ARTWORK_PRIORITY_KEYS = {
    "cover": "url_cover",
    "screenshot": "url_screenshots",
    "manual": "url_manual",
}

# Valid MetadataMediaType values for the gamelist <thumbnail> and <image>
# tags. Kept as module constants so the config loader and the scan-settings
# endpoint validate against the same sets.
VALID_GAMELIST_THUMBNAIL_TYPES = frozenset(
    {
        MetadataMediaType.BOX2D,
        MetadataMediaType.BOX3D,
        MetadataMediaType.MIXIMAGE,
        MetadataMediaType.MIXIMAGE_V2,
        MetadataMediaType.PHYSICAL,
    }
)
VALID_GAMELIST_IMAGE_TYPES = frozenset(
    {
        MetadataMediaType.TITLE_SCREEN,
        MetadataMediaType.MIXIMAGE,
        MetadataMediaType.MIXIMAGE_V2,
        MetadataMediaType.BOX2D,
        MetadataMediaType.SCREENSHOT,
    }
)

# Valid provider slugs for scan.priority.* lists. Mirrors
# handler.scan_handler.MetadataSource, which can't be imported here without a
# circular import; test_config_loader guards against drift.
VALID_SCAN_PRIORITY_SOURCES = frozenset(
    {
        "igdb",
        "moby",
        "ss",
        "ra",
        "launchbox",
        "hasheous",
        "tgdb",
        "sgdb",
        "flashpoint",
        "hltb",
        "demozoo",
        "pouet",
        "csdb",
        "steam",
        "gamelist",
        "libretro",
        "playmatch",
    }
)

# Valid values for scan.priority.region_mode. "prefer_rom_tags" keeps the
# rom's filename region tags authoritative; "prefer_config" makes
# scan.priority.region win over them, for artwork, title and release date alike.
VALID_SCAN_REGION_MODES = frozenset({"prefer_rom_tags", "prefer_config"})

# Shaders bundled with EmulatorJS and their canonical runtime keys.
BUILTIN_EJS_SHADERS_CANONICAL: Final[dict[str, str]] = {
    "disabled": "disabled",
    "none": "disabled",
    "2xscalehq": "2xScaleHQ.glslp",
    "2xscalehq.glslp": "2xScaleHQ.glslp",
    "4xscalehq": "4xScaleHQ.glslp",
    "4xscalehq.glslp": "4xScaleHQ.glslp",
    "bicubic": "bicubic",
    "bicubic.glslp": "bicubic",
    "crt-aperture": "crt-aperture.glslp",
    "crt-aperture.glslp": "crt-aperture.glslp",
    "crt-beam": "crt-beam",
    "crt-beam.glslp": "crt-beam",
    "crt-caligari": "crt-caligari",
    "crt-caligari.glslp": "crt-caligari",
    "crt-easymode": "crt-easymode.glslp",
    "crt-easymode.glslp": "crt-easymode.glslp",
    "crt-geom": "crt-geom.glslp",
    "crt-geom.glslp": "crt-geom.glslp",
    "crt-lottes": "crt-lottes",
    "crt-lottes.glslp": "crt-lottes",
    "crt-mattias": "crt-mattias.glslp",
    "crt-mattias.glslp": "crt-mattias.glslp",
    "crt-yeetron": "crt-yeetron",
    "crt-yeetron.glslp": "crt-yeetron",
    "crt-zfast": "crt-zfast",
    "crt-zfast.glslp": "crt-zfast",
    "mix-frames": "mix-frames",
    "mix-frames.glslp": "mix-frames",
    "sabr": "sabr",
    "sabr.glslp": "sabr",
}
BUILTIN_EJS_SHADERS: Final = frozenset(BUILTIN_EJS_SHADERS_CANONICAL.keys())

# Allowed text extensions for EmulatorJS custom shaders.
SUPPORTED_SHADER_EXTENSIONS: Final = frozenset(
    {".glslp", ".glsl", ".hook", ".slangp", ".slang", ".cgp", ".cg"}
)
# Limits to prevent memory exhaustion and payload bloat on GET /api/config.
MAX_SHADER_FILE_SIZE: Final = 512 * 1024  # 512 KB
MAX_TOTAL_SHADERS_SIZE: Final = 5 * 1024 * 1024  # 5 MB


@dataclasses.dataclass
class ConvertoConfig:
    download_conversion_enabled: bool = False
    scan_metadata: bool = True
    cache_ttl_hours: int = 24
    # 0 leaves the cache unbounded.
    cache_max_size_gb: int = 20
    platform_formats: dict[str, str] = dataclasses.field(default_factory=dict)


# The smallest value each integer converto.* setting accepts.
CONVERTO_INT_MINIMUMS: Final[dict[str, int]] = {
    "cache_ttl_hours": 1,
    "cache_max_size_gb": 0,
}


class EjsControls(TypedDict):
    _0: dict[int, EjsControlsButton]  # button_number -> EjsControlsButton
    _1: dict[int, EjsControlsButton]
    _2: dict[int, EjsControlsButton]
    _3: dict[int, EjsControlsButton]


EjsOption = dict[str, str]  # option_name -> option_value


class NetplayICEServer(TypedDict):
    urls: str
    username: NotRequired[str]
    credential: NotRequired[str]


class StreamingPlatformOverride(TypedDict):
    # Names the state and card namespace, so it has no container-level default.
    emulator: str
    # Anything set here wins over the same key on the container.
    label: NotRequired[str]
    memory_card_sync: NotRequired[bool]
    clears_stale_saves: NotRequired[bool]
    # RetroArch only: the libretro core to boot instead of the broker's
    # default, e.g. "bsnes". Shorthand: `snes: retroarch:bsnes`.
    core: NotRequired[str]
    # Lets a core the broker lists as known broken run anyway.
    experimental_cores: NotRequired[bool]


class StreamingContainer(TypedDict):
    # A container declares either one platform (the per-emulator mods) or a
    # `platforms` map (one webstation serving many). Exactly one of the two.
    platform: NotRequired[str]
    # Platform slug to the emulator that serves it, or to a block of options
    # overriding container keys for that platform, replacing platform +
    # emulator on a container that hosts more than one.
    platforms: NotRequired[dict[str, str | StreamingPlatformOverride]]
    host: str
    # Optional under `protocol: webstation`, which derives the broker host from
    # `host` and `subfolder` when it is omitted.
    broker_host: NotRequired[str]
    label: str
    library_path: NotRequired[str]
    # Namespace for stored states/cards; defaults to label (or platform)
    # lowercased when omitted.
    emulator: NotRequired[str]
    # Opt in to whole memory-card sync (broker /memory-card). When true, the
    # legacy per-file /save-file in-game-save path is skipped for this container.
    memory_card_sync: NotRequired[bool]
    # Whether this broker empties the save tree before restoring an archive,
    # which is what lets the launch screen offer a save other than the newest.
    clears_stale_saves: NotRequired[bool]
    # A single-platform entry's RetroArch core. Beside `platforms` it is
    # ignored: set it on the platform instead.
    core: NotRequired[str]
    # Default for every platform this container serves; a platform block's
    # own value wins.
    experimental_cores: NotRequired[bool]
    # Broker dialect. Omitted (or "broker") is the per-emulator mod contract;
    # "webstation" is the LSIO webstation container's activate/exit contract.
    protocol: NotRequired[str]
    # URL prefix the webstation broker is served under, matching its SUBFOLDER.
    subfolder: NotRequired[str]


class Config:
    CONFIG_FILE_MOUNTED: bool
    CONFIG_FILE_WRITABLE: bool
    CONFIG_FILE_PARSE_ERROR: str | None
    EXCLUDED_PLATFORMS: list[str]
    EXCLUDED_SINGLE_EXT: list[str]
    EXCLUDED_SINGLE_FILES: list[str]
    EXCLUDED_MULTI_FILES: list[str]
    EXCLUDED_MULTI_PARTS_EXT: list[str]
    EXCLUDED_MULTI_PARTS_FILES: list[str]
    GAMELIST_AUTO_EXPORT_ON_SCAN: bool
    PEGASUS_AUTO_EXPORT_ON_SCAN: bool
    PLATFORMS_BINDING: dict[str, str]
    PLATFORMS_VERSIONS: dict[str, str]
    STRUCTURE_TEMPLATES: dict[str, str | list[str]]
    SKIP_HASH_CALCULATION: bool
    SKIP_TITLE_ID_EXTRACTION: bool
    EMBED_SWITCH_TITLE_IDS: bool
    EJS_DEBUG: bool
    EJS_CACHE_LIMIT: int | None
    EJS_DISABLE_AUTO_UNLOAD: bool
    EJS_DISABLE_BATCH_BOOTUP: bool
    EJS_ENABLE_AUTO_SAVE_SYNC: bool
    EJS_NETPLAY_ENABLED: bool
    EJS_NETPLAY_ICE_SERVERS: list[NetplayICEServer]
    EJS_DEFAULT_CORES: dict[str, str]  # platform_slug -> core_name
    EJS_SETTINGS: dict[str, EjsOption]  # core_name -> EjsOption
    EJS_CONTROLS: dict[str, EjsControls]  # core_name -> EjsControls
    EJS_SHADERS: dict[str, str]  # relative_path -> file_content
    SCAN_METADATA_PRIORITY: list[str]
    SCAN_ARTWORK_PRIORITY: list[str]
    SCAN_ARTWORK_PRIORITY_OVERRIDES: dict[str, list[str]]
    SCAN_REGION_PRIORITY: list[str]
    SCAN_REGION_MODE: str
    SCAN_LANGUAGE_PRIORITY: list[str]
    SCAN_MEDIA: list[str]
    GAMELIST_MEDIA_THUMBNAIL: MetadataMediaType
    GAMELIST_MEDIA_IMAGE: MetadataMediaType
    STREAMING_ENABLED: bool
    STREAMING_CONTAINERS: list[StreamingContainer]
    CONVERTO: ConvertoConfig

    def __init__(self, **entries: Any) -> None:
        self.EJS_SHADERS: dict[str, str] = entries.pop("EJS_SHADERS", {})
        self.__dict__.update(entries)

    def _raw_template(self, key: str, fallback: str) -> str:
        return str(self.STRUCTURE_TEMPLATES.get(key, fallback))

    @functools.cached_property
    def default_structure_pattern(self) -> str:
        """The raw `filesystem.structure.default` template."""
        return self._raw_template(STRUCTURE_DEFAULT_KEY, DEFAULT_ROM_STRUCTURE)

    @functools.cached_property
    def default_structure(self) -> StructureTemplate:
        """The library-wide ROM layout, from `filesystem.structure.default`."""
        return parse_structure_template(self.default_structure_pattern)

    @functools.cached_property
    def firmware_structure(self) -> FirmwareTemplate:
        """The firmware layout, from `filesystem.structure.firmware`."""
        return parse_firmware_template(
            self._raw_template(STRUCTURE_FIRMWARE_KEY, DEFAULT_FIRMWARE_STRUCTURE)
        )

    def platform_structure(self, fs_slug: str) -> tuple[StructureTemplate, ...]:
        """The ROM layout(s) for a platform, whose discovery is unioned.

        Overridable per platform by `filesystem.structure.<fs_slug>`, keyed
        case-insensitively like `system.platforms`. Templates are validated at
        load time, so parsing here is expected to succeed.
        """
        key = fs_slug.lower()
        value = (
            None
            if key in RESERVED_STRUCTURE_KEYS
            else self.STRUCTURE_TEMPLATES.get(key)
        )
        if not value:
            return (self.default_structure,)
        return parse_platform_templates(value, fs_slug=key)

    @functools.cached_property
    def platforms_dir(self) -> str:
        """The library-relative folder the platform folders sit in."""
        return "/".join(self.default_structure.platform_dir)


class ConfigManager:
    """
    Parse and load the user configuration from the config.yml file.
    If config.yml is not found, uses default configuration values.

    The config file will be created automatically when configuration is updated.
    """

    _self = None
    _raw_config: dict[str, Any] = {}
    _config_file_mounted: bool = False
    _config_file_writable: bool = False
    _config_file_parse_error: str | None = None
    _ejs_shaders_signature: tuple[tuple[str, str, int, int], ...] | None = None
    _ejs_shaders_cache: dict[str, str] = {}

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        if cls._self is None:
            cls._self = super().__new__(cls, *args, **kwargs)

        return cls._self

    # Tests require custom config path
    def __init__(self, config_file: str = ROMM_USER_CONFIG_FILE) -> None:
        self.config_file = config_file
        self._retired_layout_detected: bool | None = None
        self._platform_first_layouts: dict[str, bool] = {}

        try:
            # Check if the config file is mounted
            with open(self.config_file, "r") as cf:
                self._config_file_mounted = True
                self._raw_config = self._safe_load_yaml(cf)

            # Also check if the config file is writable
            self._config_file_writable = os.access(self.config_file, os.W_OK)
        except FileNotFoundError:
            self._create_missing_config_file()
        except PermissionError:
            log.warning(
                "Config file not writable! Any changes made to the configuration will not persist after the application restarts."
            )
        finally:
            # Set the config to default values
            self._parse_config()
            self._validate_config()

    def _safe_load_yaml(self, cf: TextIO) -> dict[str, Any]:
        """Load YAML, falling back to an empty config on syntax errors so the
        app can still boot with defaults rather than crashing."""
        try:
            config = yaml.load(cf, Loader=SafeLoader) or {}
            self._config_file_parse_error = None
            return config
        except yaml.YAMLError as exc:
            log.critical(
                f"Failed to parse {hl(self.config_file, BLUE)}: {exc}. "
                "Falling back to default configuration, fix the YAML "
                "syntax to apply your settings."
            )
            # Keep the error around so it can be surfaced in the UI, since the
            # whole config (not just the broken part) is discarded here.
            self._config_file_parse_error = str(exc)
            return {}

    def _create_missing_config_file(self) -> None:
        log.warning(
            f"Config file not found, creating an empty config at {hl(self.config_file, BLUE)}"
        )

        try:
            config_file = Path(self.config_file)
            config_file.parent.mkdir(parents=True, exist_ok=True)
            config_file.touch(exist_ok=True)

            # Reset any previously loaded singleton state so parsing reflects
            # the newly created empty config file.
            self._raw_config = {}
            self._config_file_parse_error = None
            self._config_file_mounted = True
            self._config_file_writable = os.access(self.config_file, os.W_OK)
        except PermissionError:
            self._config_file_mounted = False
            self._config_file_writable = False
            log.critical(
                "Config file not found and could not be created! Any changes made to the configuration will not persist after the application restarts."
            )

    @staticmethod
    def get_db_engine() -> URL:
        """Builds the database connection string using environment variables

        Returns:
            str: database connection string
        """

        if ROMM_DB_DRIVER == "mariadb":
            driver = "mariadb+mariadbconnector"
        elif ROMM_DB_DRIVER == "mysql":
            driver = "mysql+mysqlconnector"
        elif ROMM_DB_DRIVER == "postgresql":
            driver = "postgresql+psycopg"
        else:
            log.critical(f"{hl(ROMM_DB_DRIVER)} database not supported")
            sys.exit(3)

        if not DB_USER or not DB_PASSWD:
            log.critical(
                "Missing database credentials, check your environment variables!"
            )
            sys.exit(3)

        query: dict[str, str] = {}
        if DB_QUERY_JSON:
            try:
                query = json.loads(DB_QUERY_JSON)
            except ValueError as exc:
                log.critical(f"Invalid JSON in DB_QUERY_JSON: {exc}")
                sys.exit(3)

        return URL.create(
            drivername=driver,
            username=DB_USER,
            password=DB_PASSWD,
            host=DB_HOST,
            port=DB_PORT,
            database=DB_NAME,
            query=query,
        )

    def _raw_exclude_list(self, path: str) -> list[str]:
        """Read a user exclude list, exiting on anything but a list of strings."""
        value = get_nested(self._raw_config, path)
        if value is None:
            return []
        if not isinstance(value, list):
            log.critical(f"Invalid config.yml: {path} must be a list")
            sys.exit(3)
        # YAML reads an unquoted 001 or 1942 as a number.
        if not all(isinstance(item, str) for item in value):
            log.critical(
                f"Invalid config.yml: {path} must only hold strings, "
                "quote numeric entries such as '001'"
            )
            sys.exit(3)
        return value

    def _parse_config(self) -> None:
        """Parses each entry in the config.yml"""
        self._retired_layout_detected = self._translate_retired_filesystem_keys()

        self.config = Config(
            CONFIG_FILE_MOUNTED=self._config_file_mounted,
            CONFIG_FILE_WRITABLE=self._config_file_writable,
            CONFIG_FILE_PARSE_ERROR=self._config_file_parse_error,
            EXCLUDED_PLATFORMS=sorted(
                {
                    *DEFAULT_EXCLUDED_PLATFORM_DIRS,
                    *self._raw_exclude_list("exclude.platforms"),
                }
            ),
            EXCLUDED_SINGLE_EXT=sorted(
                {
                    *(e.lower() for e in DEFAULT_EXCLUDED_EXTENSIONS),
                    *(
                        e.lower()
                        for e in self._raw_exclude_list(
                            "exclude.roms.single_file.extensions"
                        )
                    ),
                }
            ),
            EXCLUDED_SINGLE_FILES=sorted(
                {
                    *DEFAULT_EXCLUDED_FILES,
                    *self._raw_exclude_list("exclude.roms.single_file.names"),
                }
            ),
            EXCLUDED_MULTI_FILES=sorted(
                {
                    *DEFAULT_EXCLUDED_MULTI_FILE_DIRS,
                    *self._raw_exclude_list("exclude.roms.multi_file.names"),
                }
            ),
            EXCLUDED_MULTI_PARTS_EXT=sorted(
                {
                    *(e.lower() for e in DEFAULT_EXCLUDED_EXTENSIONS),
                    *(
                        e.lower()
                        for e in self._raw_exclude_list(
                            "exclude.roms.multi_file.parts.extensions"
                        )
                    ),
                }
            ),
            EXCLUDED_MULTI_PARTS_FILES=sorted(
                {
                    *DEFAULT_EXCLUDED_FILES,
                    *self._raw_exclude_list("exclude.roms.multi_file.parts.names"),
                }
            ),
            PLATFORMS_BINDING=get_nested(self._raw_config, "system.platforms", {})
            or {},
            PLATFORMS_VERSIONS=get_nested(self._raw_config, "system.versions", {})
            or {},
            SKIP_HASH_CALCULATION=get_nested(
                self._raw_config, "filesystem.skip_hash_calculation", False
            ),
            SKIP_TITLE_ID_EXTRACTION=get_nested(
                self._raw_config, "filesystem.skip_title_id_extraction", False
            ),
            EMBED_SWITCH_TITLE_IDS=get_nested(
                self._raw_config, "filesystem.embed_switch_title_ids", False
            ),
            EJS_DEBUG=get_nested(self._raw_config, "emulatorjs.debug", False),
            EJS_CACHE_LIMIT=get_nested(
                self._raw_config, "emulatorjs.cache_limit", None
            ),
            EJS_DISABLE_AUTO_UNLOAD=get_nested(
                self._raw_config, "emulatorjs.disable_auto_unload", False
            ),
            EJS_DISABLE_BATCH_BOOTUP=get_nested(
                self._raw_config, "emulatorjs.disable_batch_bootup", False
            ),
            EJS_ENABLE_AUTO_SAVE_SYNC=get_nested(
                self._raw_config, "emulatorjs.auto_save_sync", True
            ),
            EJS_NETPLAY_ENABLED=get_nested(
                self._raw_config, "emulatorjs.netplay.enabled", False
            ),
            EJS_NETPLAY_ICE_SERVERS=get_nested(
                self._raw_config, "emulatorjs.netplay.ice_servers", []
            ),
            EJS_DEFAULT_CORES=get_nested(
                self._raw_config, "emulatorjs.default_cores", {}
            )
            or {},
            EJS_SETTINGS=get_nested(self._raw_config, "emulatorjs.settings", {}),
            EJS_CONTROLS=self._get_ejs_controls(),
            EJS_SHADERS=self._load_ejs_shaders(),
            SCAN_METADATA_PRIORITY=get_nested(
                self._raw_config,
                "scan.priority.metadata",
                [
                    "igdb",
                    "moby",
                    "ss",
                    "ra",
                    "launchbox",
                    "gamelist",
                    "hasheous",
                    "tgdb",
                    "flashpoint",
                    "steam",
                    "hltb",
                    "demozoo",
                    "pouet",
                    "csdb",
                ],
            ),
            SCAN_ARTWORK_PRIORITY=get_nested(
                self._raw_config,
                "scan.priority.artwork",
                [
                    "sgdb",
                    "igdb",
                    "moby",
                    "ss",
                    "libretro",
                    "ra",
                    "launchbox",
                    "gamelist",
                    "hasheous",
                    "tgdb",
                    "flashpoint",
                    "steam",
                    "hltb",
                    "demozoo",
                    "pouet",
                    "csdb",
                ],
            ),
            SCAN_ARTWORK_PRIORITY_OVERRIDES={
                field: override
                for key, field in ARTWORK_PRIORITY_KEYS.items()
                if (override := get_nested(self._raw_config, f"scan.priority.{key}"))
                is not None
            },
            SCAN_REGION_PRIORITY=get_nested(
                self._raw_config,
                "scan.priority.region",
                ["us", "wor", "ss", "eu", "jp"],
            ),
            SCAN_REGION_MODE=get_nested(
                self._raw_config,
                "scan.priority.region_mode",
                "prefer_rom_tags",
            ),
            SCAN_LANGUAGE_PRIORITY=get_nested(
                self._raw_config,
                "scan.priority.language",
                ["en"],
            ),
            SCAN_MEDIA=get_nested(
                self._raw_config,
                "scan.media",
                [
                    "box2d",
                    "screenshot",
                    "manual",
                ],
            ),
            GAMELIST_AUTO_EXPORT_ON_SCAN=get_nested(
                self._raw_config, "scan.gamelist.export", False
            ),
            GAMELIST_MEDIA_THUMBNAIL=get_nested(
                self._raw_config,
                "scan.gamelist.media.thumbnail",
                MetadataMediaType.BOX2D,
            ),
            GAMELIST_MEDIA_IMAGE=get_nested(
                self._raw_config,
                "scan.gamelist.media.image",
                MetadataMediaType.SCREENSHOT,
            ),
            PEGASUS_AUTO_EXPORT_ON_SCAN=get_nested(
                self._raw_config, "scan.pegasus.export", False
            ),
            STREAMING_ENABLED=get_nested(self._raw_config, "streaming.enabled", False),
            STREAMING_CONTAINERS=get_nested(
                self._raw_config, "streaming.containers", []
            ),
            CONVERTO=ConvertoConfig(
                **{
                    key: get_nested(self._raw_config, f"converto.{key}", default)
                    for key, default in dataclasses.asdict(ConvertoConfig()).items()
                }
            ),
            STRUCTURE_TEMPLATES=get_nested(
                self._raw_config, "filesystem.structure", {}
            ),
        )

    def _get_ejs_controls(self) -> dict[str, EjsControls]:
        """Get EJS controls with default player entries for each core"""
        raw_controls = get_nested(self._raw_config, "emulatorjs.controls", {})
        controls = {}

        for core, core_controls in raw_controls.items():
            # Create EjsControls object with default empty player dictionaries
            controls[core] = EjsControls(
                _0=core_controls.get(0, {}),
                _1=core_controls.get(1, {}),
                _2=core_controls.get(2, {}),
                _3=core_controls.get(3, {}),
            )

        return controls

    def _load_ejs_shaders(self) -> dict[str, str]:
        """Load custom shader files from the shaders directory next to config.yml."""
        shaders_dir = (Path(self.config_file).parent / "shaders").resolve()
        if not shaders_dir.is_dir():
            return {}

        candidates: list[tuple[str, Path, int, int]] = []
        for root, dirs, files in os.walk(shaders_dir, followlinks=True):
            pruned_dirs: list[str] = []
            ancestors = [
                shaders_dir,
                *Path(root).resolve().parents,
                Path(root).resolve(),
                *(p.resolve() for p in Path(root).parents),
            ]
            for d in sorted(dirs):
                if d.startswith("."):
                    continue
                resolved_dir = (Path(root) / d).resolve()
                if (
                    resolved_dir.is_relative_to(shaders_dir)
                    and resolved_dir not in ancestors
                ):
                    pruned_dirs.append(d)
            dirs[:] = pruned_dirs

            for file in sorted(files):
                if file.startswith("."):
                    continue

                traversal_path = Path(root) / file
                resolved_file = traversal_path.resolve()

                if not resolved_file.is_relative_to(shaders_dir):
                    log.warning(
                        f"Skipping shader file outside shaders directory: {hl(str(resolved_file))}"
                    )
                    continue

                if not resolved_file.is_file():
                    continue

                rel_path = traversal_path.relative_to(shaders_dir).as_posix()
                if resolved_file.suffix.lower() not in SUPPORTED_SHADER_EXTENSIONS:
                    log.debug(
                        f"Skipping unsupported shader file {hl(rel_path)} (unsupported extension)"
                    )
                    continue

                try:
                    stat = resolved_file.stat()
                except OSError as exc:
                    log.warning(f"Failed to inspect shader file {hl(rel_path)}: {exc}")
                    continue

                if stat.st_size > MAX_SHADER_FILE_SIZE:
                    log.warning(
                        f"Skipping shader file {hl(rel_path)}: exceeds max size limit "
                        f"({stat.st_size} > {MAX_SHADER_FILE_SIZE} bytes)"
                    )
                    continue

                candidates.append(
                    (rel_path, resolved_file, stat.st_size, stat.st_mtime_ns)
                )

        # get_config() reparses on every call, so only reread when a file changed.
        signature = tuple(
            (rel, str(path), size, mtime) for rel, path, size, mtime in candidates
        )
        if signature == self._ejs_shaders_signature:
            return dict(self._ejs_shaders_cache)

        shaders: dict[str, str] = {}
        total_size = 0
        for rel_path, resolved_file, file_size, _ in candidates:
            if total_size + file_size > MAX_TOTAL_SHADERS_SIZE:
                log.warning(
                    "Stopping shader ingestion: total custom shaders size exceeds quota limit "
                    f"({MAX_TOTAL_SHADERS_SIZE} bytes)"
                )
                break

            try:
                content = resolved_file.read_text(encoding="utf-8", errors="replace")
            except (OSError, UnicodeDecodeError) as exc:
                log.warning(f"Failed to read shader file {hl(rel_path)}: {exc}")
                continue

            shaders[rel_path] = content
            total_size += file_size

        shaders = dict(sorted(shaders.items()))
        self._ejs_shaders_signature = signature
        self._ejs_shaders_cache = shaders
        return dict(shaders)

    def _format_ejs_controls_for_yaml(
        self,
    ) -> dict[str, dict[int, dict[int, EjsControlsButton]]]:
        """Format EJS controls back to YAML structure for saving"""
        yaml_controls = {}

        for core, controls in self.config.EJS_CONTROLS.items():
            yaml_controls[core] = {
                0: controls["_0"],
                1: controls["_1"],
                2: controls["_2"],
                3: controls["_3"],
            }

        return yaml_controls

    def _validated_platform_map(self, raw: Any, config_key: str) -> dict[str, str]:
        """Check a mapping of platform or folder names to non-empty strings.

        Keys are lowercased so lookups can ignore case.
        """
        if not isinstance(raw, dict):
            log.critical(f"Invalid config.yml: {config_key} must be a dictionary")
            sys.exit(3)

        normalized: dict[str, str] = {}
        for key, value in raw.items():
            if not isinstance(value, str) or not value:
                log.critical(
                    f"Invalid config.yml: {config_key}.{key} must be a non-empty string"
                )
                sys.exit(3)
            folded = str(key).lower()
            # One key covers `PSX` and `psx` alike, so a second spelling of the
            # same folder silently replaces the first.
            if folded in normalized and normalized[folded] != value:
                log.warning(
                    f"{config_key}.{key} replaces a case variant of the same "
                    f"folder name: {hl(normalized[folded])} is dropped for "
                    f"{hl(value)}, since folder names are matched "
                    "case-insensitively"
                )
            normalized[folded] = value

        return normalized

    def _detect_platform_first(self, folder: str) -> bool | None:
        # get_config() reparses on every call, and a found layout doesn't flip.
        if folder not in self._platform_first_layouts:
            detected = _platform_first_layout(folder)
            if detected is None:
                return None
            self._platform_first_layouts[folder] = detected
        return self._platform_first_layouts[folder]

    def _translate_retired_filesystem_keys(self) -> bool | None:
        """Replace, in memory, the folder-name keys 5.2 saved on every settings
        change with the templates that reproduce the layout 5.2 resolved them to.

        Returns:
            ``None`` when there was nothing to translate, otherwise whether the
            library showed which layout it uses.
        """
        filesystem = get_nested(self._raw_config, "filesystem")
        if not isinstance(filesystem, dict) or not (
            RETIRED_FOLDER_KEYS & filesystem.keys()
        ):
            return None
        structure = filesystem.setdefault("structure", {})
        if not isinstance(structure, dict):
            return None

        roms_folder, firmware_folder = (
            filesystem.pop(key, default) for key, default in RETIRED_FOLDER_KEYS.items()
        )
        for key, folder in zip(
            RETIRED_FOLDER_KEYS, (roms_folder, firmware_folder), strict=False
        ):
            if not isinstance(folder, str) or not folder:
                log.critical(
                    f"Invalid config.yml: filesystem.{key} must be a non-empty string"
                )
                sys.exit(3)

        # Validation folds structure keys to lowercase, so `Default` is declared too.
        undeclared = RESERVED_STRUCTURE_KEYS - {str(key).lower() for key in structure}
        if not undeclared:
            return True
        platform_first = self._detect_platform_first(roms_folder)

        def place(folder: str) -> str:
            # A `.` folder is the library root, which a template spells as no section.
            return posixpath.normpath(
                f"{{platform}}/{folder}" if platform_first else f"{folder}/{{platform}}"
            )

        templates = {
            STRUCTURE_DEFAULT_KEY: f"{place(roms_folder)}/{{game}}",
            STRUCTURE_FIRMWARE_KEY: place(firmware_folder),
        }
        # Templates have no escape for braces, so some folder names can't migrate.
        try:
            parse_structure_template(templates[STRUCTURE_DEFAULT_KEY])
            parse_firmware_template(templates[STRUCTURE_FIRMWARE_KEY])
        except ValueError as exc:
            log.critical(
                "Invalid config.yml: filesystem.roms_folder and "
                "filesystem.firmware_folder can't be migrated to a layout "
                f"template ({exc}). Rename the folder or set filesystem.structure. "
                f"See {STRUCTURE_DOCS_URL}."
            )
            sys.exit(3)

        structure.update({key: templates[key] for key in undeclared})
        return platform_first is not None

    def migrate_retired_filesystem_keys(self) -> None:
        """Write the layout that replaces the retired folder keys to config.yml."""
        config = self.get_config()
        if self._retired_layout_detected is None:
            return

        layout = "\n".join(
            f'      {key}: "{config.STRUCTURE_TEMPLATES[key]}"'
            for key in (STRUCTURE_DEFAULT_KEY, STRUCTURE_FIRMWARE_KEY)
        )
        if not self._retired_layout_detected:
            log.warning(
                "The library is empty or not mounted, so filesystem.roms_folder and "
                "filesystem.firmware_folder are migrated in memory only, as:\n\n"
                f"  filesystem:\n    structure:\n{layout}\n\n"
                "config.yml is updated on the first startup that finds the library."
            )
            return

        try:
            if not config.CONFIG_FILE_WRITABLE:
                raise ConfigNotWritableException
            self._write_raw_config()
        except ConfigNotWritableException:
            self._config_file_writable = False
            log.warning(
                "config.yml is read-only, so filesystem.roms_folder and "
                "filesystem.firmware_folder are migrated in memory only. Replace "
                f"them with the equivalent layout:\n\n"
                f"  filesystem:\n    structure:\n{layout}\n\n"
                f"See {STRUCTURE_DOCS_URL}."
            )
            return

        log.info(
            "Migrated filesystem.roms_folder and filesystem.firmware_folder "
            f"in config.yml to the equivalent layout:\n\n"
            f"  filesystem:\n    structure:\n{layout}\n"
        )

    def check_library_layout(self) -> None:
        """Exit if the library is laid out as `{platform}/roms` with no template.

        The layout is opt-in rather than auto-detected, and scanning it as the
        default would mark every rom missing.
        """
        if STRUCTURE_DEFAULT_KEY in self.config.STRUCTURE_TEMPLATES:
            return
        if not _platform_first_layout("roms"):
            return

        log.critical(
            "Detected a '{platform}/roms' library layout, which is no longer "
            "auto-detected. Declare it in config.yml:\n\n"
            "  filesystem:\n"
            "    structure:\n"
            '      default: "{platform}/roms/{game}"\n'
            '      firmware: "{platform}/bios"\n\n'
            f"See {STRUCTURE_DOCS_URL}."
        )
        sys.exit(3)

    def _validate_config(self) -> None:
        """Validates the config.yml file"""
        if not isinstance(self.config.GAMELIST_AUTO_EXPORT_ON_SCAN, bool):
            log.critical("Invalid config.yml: scan.gamelist.export must be a boolean")
            sys.exit(3)

        if not isinstance(self.config.PEGASUS_AUTO_EXPORT_ON_SCAN, bool):
            log.critical("Invalid config.yml: scan.pegasus.export must be a boolean")
            sys.exit(3)

        self.config.PLATFORMS_BINDING = self._validated_platform_map(
            self.config.PLATFORMS_BINDING, "system.platforms"
        )
        self.config.PLATFORMS_VERSIONS = self._validated_platform_map(
            self.config.PLATFORMS_VERSIONS, "system.versions"
        )

        if not isinstance(self.config.EJS_DEBUG, bool):
            log.critical("Invalid config.yml: emulatorjs.debug must be a boolean")
            sys.exit(3)

        if not isinstance(self.config.EJS_NETPLAY_ENABLED, bool):
            log.critical(
                "Invalid config.yml: emulatorjs.netplay.enabled must be a boolean"
            )
            sys.exit(3)

        if self.config.EJS_CACHE_LIMIT is not None and not isinstance(
            self.config.EJS_CACHE_LIMIT, int
        ):
            log.critical(
                "Invalid config.yml: emulatorjs.cache_limit must be an integer"
            )
            sys.exit(3)

        if not isinstance(self.config.EJS_DISABLE_AUTO_UNLOAD, bool):
            log.critical(
                "Invalid config.yml: emulatorjs.disable_auto_unload must be a boolean"
            )
            sys.exit(3)

        if not isinstance(self.config.EJS_DISABLE_BATCH_BOOTUP, bool):
            log.critical(
                "Invalid config.yml: emulatorjs.disable_batch_bootup must be a boolean"
            )
            sys.exit(3)

        if not isinstance(self.config.EJS_ENABLE_AUTO_SAVE_SYNC, bool):
            log.critical(
                "Invalid config.yml: emulatorjs.auto_save_sync must be a boolean"
            )
            sys.exit(3)

        if not isinstance(self.config.EJS_NETPLAY_ICE_SERVERS, list):
            log.critical(
                "Invalid config.yml: emulatorjs.netplay.ice_servers must be a list"
            )
            sys.exit(3)

        self.config.EJS_DEFAULT_CORES = self._validated_platform_map(
            self.config.EJS_DEFAULT_CORES, "emulatorjs.default_cores"
        )

        if not isinstance(self.config.EJS_SETTINGS, dict):
            log.critical("Invalid config.yml: emulatorjs.settings must be a dictionary")
            sys.exit(3)
        else:
            for core, options in self.config.EJS_SETTINGS.items():
                if not isinstance(options, dict):
                    log.critical(
                        f"Invalid config.yml: emulatorjs.settings.{core} must be a dictionary"
                    )
                    sys.exit(3)

                if "shader" in options:
                    shader_value = options["shader"]
                    if not isinstance(shader_value, str):
                        log.critical(
                            f"Invalid config.yml: emulatorjs.settings.{core}.shader must be a string"
                        )
                        sys.exit(3)

                    shader_lower = shader_value.lower()
                    if shader_value in self.config.EJS_SHADERS:
                        pass
                    elif shader_lower in BUILTIN_EJS_SHADERS_CANONICAL:
                        canonical = BUILTIN_EJS_SHADERS_CANONICAL[shader_lower]
                        options["shader"] = canonical
                        self.config.EJS_SETTINGS[core]["shader"] = canonical
                    else:
                        matching_keys = [
                            k
                            for k in self.config.EJS_SHADERS
                            if k == shader_value or k.endswith(f"/{shader_value}")
                        ]
                        if len(matching_keys) == 1:
                            canonical_name = matching_keys[0]
                            options["shader"] = canonical_name
                            self.config.EJS_SETTINGS[core]["shader"] = canonical_name
                        elif len(matching_keys) > 1:
                            log.warning(
                                f"Ambiguous shader name '{shader_value}' for core '{core}'. "
                                f"Matches multiple files: {matching_keys}. Please specify the full path."
                            )
                            options["shader"] = "disabled"
                            self.config.EJS_SETTINGS[core]["shader"] = "disabled"
                        else:
                            log.warning(
                                f"Unknown shader '{shader_value}' configured for core '{core}'. "
                                "Make sure it is a valid built-in shader or placed in config/shaders/."
                            )
                            options["shader"] = "disabled"
                            self.config.EJS_SETTINGS[core]["shader"] = "disabled"

        if not isinstance(self.config.EJS_CONTROLS, dict):
            log.critical("Invalid config.yml: emulatorjs.controls must be a dictionary")
            sys.exit(3)
        else:
            for core, controls in self.config.EJS_CONTROLS.items():
                if not isinstance(controls, dict):
                    log.critical(
                        f"Invalid config.yml: emulatorjs.controls.{core} must be a dictionary"
                    )
                    sys.exit(3)

                for player, buttons in controls.items():
                    if not isinstance(buttons, dict):
                        log.critical(
                            f"Invalid config.yml: emulatorjs.controls.{core}.{player} must be a dictionary"
                        )
                        sys.exit(3)

                    for button, value in buttons.items():
                        if not isinstance(value, dict):
                            log.critical(
                                f"Invalid config.yml: emulatorjs.controls.{core}.{player}.{button} must be a dictionary"
                            )
                            sys.exit(3)

        if not isinstance(self.config.SCAN_METADATA_PRIORITY, list):
            log.critical("Invalid config.yml: scan.priority.metadata must be a list")
            sys.exit(3)

        if not isinstance(self.config.SCAN_ARTWORK_PRIORITY, list):
            log.critical("Invalid config.yml: scan.priority.artwork must be a list")
            sys.exit(3)

        for key, field in ARTWORK_PRIORITY_KEYS.items():
            override = self.config.SCAN_ARTWORK_PRIORITY_OVERRIDES.get(field)
            if override is None:
                continue

            if not isinstance(override, list):
                log.critical(f"Invalid config.yml: scan.priority.{key} must be a list")
                sys.exit(3)

            # Unknown sources are dropped downstream
            unknown = [s for s in override if s not in VALID_SCAN_PRIORITY_SOURCES]
            if unknown:
                log.warning(
                    f"Ignoring unknown values in scan.priority.{key}: {unknown}. "
                    "Check for typos, or update if these are newer sources."
                )

        if not isinstance(self.config.SCAN_REGION_PRIORITY, list):
            log.critical("Invalid config.yml: scan.priority.region must be a list")
            sys.exit(3)

        if (
            not isinstance(self.config.SCAN_REGION_MODE, str)
            or self.config.SCAN_REGION_MODE not in VALID_SCAN_REGION_MODES
        ):
            log.warning(
                f"Unknown scan.priority.region_mode value "
                f"{self.config.SCAN_REGION_MODE!r}; falling back to "
                f"'prefer_rom_tags'. Valid options: {sorted(VALID_SCAN_REGION_MODES)}."
            )
            self.config.SCAN_REGION_MODE = "prefer_rom_tags"

        if not isinstance(self.config.SCAN_LANGUAGE_PRIORITY, list):
            log.critical("Invalid config.yml: scan.priority.language must be a list")
            sys.exit(3)

        if not isinstance(self.config.SCAN_MEDIA, list):
            log.critical("Invalid config.yml: scan.media must be a list")
            sys.exit(3)

        if not isinstance(self.config.STRUCTURE_TEMPLATES, dict):
            log.critical(
                "Invalid config.yml: filesystem.structure must be a dictionary"
            )
            sys.exit(3)
        # Folder names are lowercased so lookups ignore case, matching
        # `system.platforms`.
        self.config.STRUCTURE_TEMPLATES = {
            str(fs_slug).lower(): value
            for fs_slug, value in self.config.STRUCTURE_TEMPLATES.items()
        }
        for key, value in self.config.STRUCTURE_TEMPLATES.items():
            is_str = isinstance(value, str)
            is_str_list = isinstance(value, list) and all(
                isinstance(t, str) for t in value
            )
            if not (is_str or is_str_list):
                log.critical(
                    f"Invalid config.yml: filesystem.structure.{key} must be a "
                    "template string or a list of template strings"
                )
                sys.exit(3)
            if key in RESERVED_STRUCTURE_KEYS and not is_str:
                log.critical(
                    f"Invalid config.yml: filesystem.structure.{key} must be a "
                    "single template string"
                )
                sys.exit(3)

            templates: list[str] = [value] if isinstance(value, str) else value
            for template in templates:
                try:
                    if key == STRUCTURE_FIRMWARE_KEY:
                        parse_firmware_template(template)
                    elif key == STRUCTURE_DEFAULT_KEY:
                        parse_structure_template(template)
                    else:
                        parse_structure_template(template, fs_slug=key)
                except ValueError as exc:
                    log.critical(
                        f"Invalid config.yml: filesystem.structure.{key} "
                        f"('{template}'): {exc}"
                    )
                    sys.exit(3)

        # A platform whose games live outside the folder platforms are enumerated
        # in would never be discovered, so require every override to agree with
        # `default` on where the platform folder itself sits.
        platform_dir = self.config.default_structure.platform_dir
        for key in self.config.STRUCTURE_TEMPLATES:
            if key in RESERVED_STRUCTURE_KEYS:
                continue
            for structure in self.config.platform_structure(key):
                if structure.platform_dir != platform_dir:
                    log.critical(
                        f"Invalid config.yml: filesystem.structure.{key} places the "
                        f"'{key}' folder in "
                        f"'{'/'.join(structure.platform_dir) or '.'}', but "
                        f"filesystem.structure.default places platform folders in "
                        f"'{'/'.join(platform_dir) or '.'}'"
                    )
                    sys.exit(3)

        # Drop unknown media types rather than exiting, since a newer release
        # may ship sample configs referencing media types this version doesn't know.
        unknown_media = [
            m for m in self.config.SCAN_MEDIA if m not in MetadataMediaType
        ]
        if unknown_media:
            log.warning(
                f"Ignoring unknown values in scan.media: {unknown_media}. "
                "These may be from a newer RomM version; update to use them."
            )
            self.config.SCAN_MEDIA = [
                m for m in self.config.SCAN_MEDIA if m in MetadataMediaType
            ]

        valid_thumbnail_options = VALID_GAMELIST_THUMBNAIL_TYPES
        if not isinstance(self.config.GAMELIST_MEDIA_THUMBNAIL, str):
            log.critical(
                "Invalid config.yml: scan.gamelist.media.thumbnail must be a string"
            )
            sys.exit(3)
        if self.config.GAMELIST_MEDIA_THUMBNAIL not in valid_thumbnail_options:
            log.warning(
                f"Unknown scan.gamelist.media.thumbnail value "
                f"{self.config.GAMELIST_MEDIA_THUMBNAIL!r}; falling back to "
                f"{MetadataMediaType.BOX2D.value!r}. Valid options: {sorted(o.value for o in valid_thumbnail_options)}."
            )
            self.config.GAMELIST_MEDIA_THUMBNAIL = MetadataMediaType.BOX2D

        valid_image_options = VALID_GAMELIST_IMAGE_TYPES

        if not isinstance(self.config.GAMELIST_MEDIA_IMAGE, str):
            log.critical(
                "Invalid config.yml: scan.gamelist.media.image must be a string"
            )
            sys.exit(3)

        if self.config.GAMELIST_MEDIA_IMAGE not in valid_image_options:
            log.warning(
                f"Unknown scan.gamelist.media.image value "
                f"{self.config.GAMELIST_MEDIA_IMAGE!r}; falling back to "
                f"{MetadataMediaType.SCREENSHOT.value!r}. Valid options: {sorted(o.value for o in valid_image_options)}."
            )
            self.config.GAMELIST_MEDIA_IMAGE = MetadataMediaType.SCREENSHOT

        if not isinstance(self.config.STREAMING_ENABLED, bool):
            log.critical("Invalid config.yml: streaming.enabled must be a boolean")
            sys.exit(3)

        if not isinstance(self.config.STREAMING_CONTAINERS, list):
            log.critical("Invalid config.yml: streaming.containers must be a list")
            sys.exit(3)

        legacy_containers = [
            container
            for container in self.config.STREAMING_CONTAINERS
            if isinstance(container, dict)
            and str(container.get("protocol", "")).strip().lower() != "webstation"
        ]
        if legacy_containers:
            log.warning(
                "config.yml has %d streaming container(s) still using the "
                "per-emulator broker mods (no `protocol: webstation`). That "
                "protocol is deprecated and support for it will be removed "
                "in a future release. See https://docs.romm.app/latest/using/emulator-streaming-migration/ "
                "to move to a webstation container.",
                len(legacy_containers),
            )

        if not isinstance(self.config.CONVERTO.download_conversion_enabled, bool):
            log.critical(
                "Invalid config.yml: converto.download_conversion_enabled must be a boolean"
            )
            sys.exit(3)

        if not isinstance(self.config.CONVERTO.scan_metadata, bool):
            log.critical("Invalid config.yml: converto.scan_metadata must be a boolean")
            sys.exit(3)

        for key, minimum in CONVERTO_INT_MINIMUMS.items():
            value = getattr(self.config.CONVERTO, key)
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                log.critical(
                    f"Invalid config.yml: converto.{key} must be an integer >= {minimum}"
                )
                sys.exit(3)

        try:
            self.config.CONVERTO.platform_formats = normalize_platform_formats(
                self._validated_platform_map(
                    self.config.CONVERTO.platform_formats or {},
                    "converto.platform_formats",
                )
            )
        except ValueError as exc:
            log.critical(f"Invalid config.yml: converto.platform_formats: {exc}")
            sys.exit(3)

    def get_config(self) -> Config:
        try:
            with open(self.config_file, "r") as config_file:
                self._raw_config = self._safe_load_yaml(config_file)
        except FileNotFoundError:
            log.debug("Config file not found!")
            # No file to parse, so clear any stale parse error from a prior load.
            self._config_file_parse_error = None

        self._parse_config()
        self._validate_config()

        return self.config

    def _update_config_file(self) -> None:
        if not self._config_file_writable:
            log.warning("Config file not writable, skipping config file update")
            raise ConfigNotWritableException

        self._raw_config = {
            "exclude": {
                "platforms": self.config.EXCLUDED_PLATFORMS,
                "roms": {
                    "single_file": {
                        "extensions": self.config.EXCLUDED_SINGLE_EXT,
                        "names": self.config.EXCLUDED_SINGLE_FILES,
                    },
                    "multi_file": {
                        "names": self.config.EXCLUDED_MULTI_FILES,
                        "parts": {
                            "extensions": self.config.EXCLUDED_MULTI_PARTS_EXT,
                            "names": self.config.EXCLUDED_MULTI_PARTS_FILES,
                        },
                    },
                },
            },
            "filesystem": {
                "structure": self.config.STRUCTURE_TEMPLATES,
                "skip_hash_calculation": self.config.SKIP_HASH_CALCULATION,
                "skip_title_id_extraction": self.config.SKIP_TITLE_ID_EXTRACTION,
                "embed_switch_title_ids": self.config.EMBED_SWITCH_TITLE_IDS,
            },
            "system": {
                "platforms": self.config.PLATFORMS_BINDING,
                "versions": self.config.PLATFORMS_VERSIONS,
            },
            "emulatorjs": {
                "debug": self.config.EJS_DEBUG,
                "cache_limit": self.config.EJS_CACHE_LIMIT,
                "disable_auto_unload": self.config.EJS_DISABLE_AUTO_UNLOAD,
                "disable_batch_bootup": self.config.EJS_DISABLE_BATCH_BOOTUP,
                "auto_save_sync": self.config.EJS_ENABLE_AUTO_SAVE_SYNC,
                "netplay": {
                    "enabled": self.config.EJS_NETPLAY_ENABLED,
                    "ice_servers": self.config.EJS_NETPLAY_ICE_SERVERS,
                },
                "default_cores": self.config.EJS_DEFAULT_CORES,
                "settings": self.config.EJS_SETTINGS,
                "controls": self._format_ejs_controls_for_yaml(),
            },
            "scan": {
                "priority": {
                    "metadata": self.config.SCAN_METADATA_PRIORITY,
                    "artwork": self.config.SCAN_ARTWORK_PRIORITY,
                    **{
                        key: self.config.SCAN_ARTWORK_PRIORITY_OVERRIDES[field]
                        for key, field in ARTWORK_PRIORITY_KEYS.items()
                        if field in self.config.SCAN_ARTWORK_PRIORITY_OVERRIDES
                    },
                    "region": self.config.SCAN_REGION_PRIORITY,
                    "region_mode": self.config.SCAN_REGION_MODE,
                    "language": self.config.SCAN_LANGUAGE_PRIORITY,
                },
                "media": self.config.SCAN_MEDIA,
                "gamelist": {
                    "export": self.config.GAMELIST_AUTO_EXPORT_ON_SCAN,
                    "media": {
                        "thumbnail": str(self.config.GAMELIST_MEDIA_THUMBNAIL),
                        "image": str(self.config.GAMELIST_MEDIA_IMAGE),
                    },
                },
                "pegasus": {
                    "export": self.config.PEGASUS_AUTO_EXPORT_ON_SCAN,
                },
            },
            "converto": dataclasses.asdict(self.config.CONVERTO),
        }

        # The streaming section isn't editable at runtime, but it must survive
        # a rewrite triggered by any other setter. Only emit it when non-default
        # so we don't add empty keys to configs that never used streaming.
        if self.config.STREAMING_ENABLED or self.config.STREAMING_CONTAINERS:
            self._raw_config["streaming"] = {
                "enabled": self.config.STREAMING_ENABLED,
                "containers": self.config.STREAMING_CONTAINERS,
            }

        self._write_raw_config()

    def _write_raw_config(self) -> None:
        try:
            # Ensure the config directory exists
            os.makedirs(os.path.dirname(self.config_file), exist_ok=True)

            with open(self.config_file, "w+") as config_file:
                yaml.dump(self._raw_config, config_file)
        except PermissionError as exc:
            log.critical("Config file not writable, skipping config file update")
            raise ConfigNotWritableException from exc

    def add_platform_binding(self, fs_slug: str, slug: str) -> None:
        fs_slug = fs_slug.lower()
        platform_bindings = self.config.PLATFORMS_BINDING
        bound = platform_bindings.get(fs_slug)
        if bound == slug:
            return None
        if bound:
            log.info(f"Rebinding {hl(fs_slug)} from {hl(bound)} to {hl(slug)}")

        platform_bindings[fs_slug] = slug
        self.config.PLATFORMS_BINDING = platform_bindings
        self._update_config_file()

    def remove_platform_binding(self, fs_slug: str) -> None:
        platform_bindings = self.config.PLATFORMS_BINDING

        try:
            del platform_bindings[fs_slug.lower()]
        except KeyError:
            pass

        self.config.PLATFORMS_BINDING = platform_bindings
        self._update_config_file()

    def add_platform_version(self, fs_slug: str, slug: str) -> None:
        fs_slug = fs_slug.lower()
        platform_versions = self.config.PLATFORMS_VERSIONS
        parent = platform_versions.get(fs_slug)
        if parent == slug:
            return None
        if parent:
            log.info(f"Reparenting {hl(fs_slug)} from {hl(parent)} to {hl(slug)}")

        platform_versions[fs_slug] = slug
        self.config.PLATFORMS_VERSIONS = platform_versions
        self._update_config_file()

    def remove_platform_version(self, fs_slug: str) -> None:
        platform_versions = self.config.PLATFORMS_VERSIONS

        try:
            del platform_versions[fs_slug.lower()]
        except KeyError:
            pass

        self.config.PLATFORMS_VERSIONS = platform_versions
        self._update_config_file()

    def add_exclusion(
        self, exclusion_type: ExclusionType, exclusion_value: str
    ) -> None:
        config_item = self.config.__getattribute__(exclusion_type)
        if exclusion_value in config_item:
            log.warning(
                f"{hl(exclusion_value)} already excluded in {hl(exclusion_type, color=BLUE)}"
            )
            return None

        config_item.append(exclusion_value)
        self.config.__setattr__(exclusion_type, config_item)
        self._update_config_file()

    def remove_exclusion(
        self, exclusion_type: ExclusionType, exclusion_value: str
    ) -> None:
        config_item = self.config.__getattribute__(exclusion_type)

        try:
            config_item.remove(exclusion_value)
        except ValueError:
            pass

        self.config.__setattr__(exclusion_type, config_item)
        self._update_config_file()

    def update_scan_settings(
        self,
        *,
        metadata_priority: list[str],
        artwork_priority: list[str],
        artwork_overrides: dict[str, list[str] | None],
        region_priority: list[str],
        language_priority: list[str],
        media: list[str],
        gamelist_export: bool,
        gamelist_thumbnail: str,
        gamelist_image: str,
        pegasus_export: bool,
    ) -> None:
        """Replace the whole scan.* section and persist it to config.yml.

        `artwork_overrides` is keyed by the user-facing config key
        (cover/screenshot/manual); a None value clears that override.
        """
        self.config.SCAN_METADATA_PRIORITY = metadata_priority
        self.config.SCAN_ARTWORK_PRIORITY = artwork_priority

        overrides: dict[str, list[str]] = {}
        for key, field in ARTWORK_PRIORITY_KEYS.items():
            value = artwork_overrides.get(key)
            if value is not None:
                overrides[field] = value
        self.config.SCAN_ARTWORK_PRIORITY_OVERRIDES = overrides

        self.config.SCAN_REGION_PRIORITY = region_priority
        self.config.SCAN_LANGUAGE_PRIORITY = language_priority
        self.config.SCAN_MEDIA = media
        self.config.GAMELIST_AUTO_EXPORT_ON_SCAN = gamelist_export
        self.config.GAMELIST_MEDIA_THUMBNAIL = MetadataMediaType(gamelist_thumbnail)
        self.config.GAMELIST_MEDIA_IMAGE = MetadataMediaType(gamelist_image)
        self.config.PEGASUS_AUTO_EXPORT_ON_SCAN = pegasus_export
        self._update_config_file()

    def update_converto_settings(self, converto: ConvertoConfig) -> None:
        """Replace the whole converto.* section and persist it to config.yml."""
        self.config.CONVERTO = converto
        self._update_config_file()


config_manager = ConfigManager()
