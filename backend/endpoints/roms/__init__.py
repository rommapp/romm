import asyncio
import binascii
import posixpath
import re
from base64 import b64encode
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from io import BytesIO
from stat import S_IFREG
from typing import (
    Annotated,
    Any,
    Awaitable,
    Callable,
    Final,
    Literal,
    Mapping,
    Sequence,
)
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from anyio import Path, open_file
from fastapi import (
    Body,
    Depends,
    File,
    Form,
    HTTPException,
)
from fastapi import Path as PathVar
from fastapi import Query, Request, UploadFile, status
from fastapi.responses import Response
from pydantic import (
    AfterValidator,
)
from pydantic import BaseModel as PydanticBaseModel
from pydantic import Field, StringConstraints, TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from starlette.responses import FileResponse

from adapters.services.sigil import SWITCH_PLATFORM_SLUGS
from config import (
    DEV_MODE,
    DISABLE_DOWNLOAD_ENDPOINT_AUTH,
    LIBRARY_BASE_PATH,
)
from config.config_manager import MEDIA_FOLDER_TYPES, MetadataMediaType
from decorators.auth import protected_route
from endpoints.responses import BulkOperationResponse
from endpoints.responses.base import PAGE_QUERY, BaseModel, LimitOffsetPage, PageParams
from endpoints.responses.recommendation import SimilarRomSchema
from endpoints.responses.rom import (
    DetailedRomSchema,
    ManualMetadata,
    RomUserSchema,
    SimpleRomSchema,
    clean_metadata_name_lists,
)
from exceptions.endpoint_exceptions import RomNotFoundInDatabaseException
from exceptions.fs_exceptions import (
    RomAlreadyExistsException,
    RomListedByPlaylistException,
)
from handler.audit_handler import (
    AuditActor,
    AuditDraft,
    AuditTarget,
    change,
    changed_fields,
    record,
    record_download,
    record_many,
)
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    assert_can,
    get_permissions,
    get_rom_visibility_filter,
    visible_platform_or_404,
    visible_rom_or_404,
)
from handler.auth.permission_events import close_unplayable_games
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_collection_handler,
    db_platform_handler,
    db_play_session_handler,
    db_rom_handler,
    db_save_handler,
)
from handler.database.base_handler import statement_timeout, sync_session
from handler.database.roms.rom_filters import RomFilterParams, RomFiltersDict
from handler.database.roms_handler import (
    sorts_by_rom_user_column,
    user_sibling_cache_version,
    user_sort_cache_version,
)
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.filesystem.assets_handler import validate_image_upload
from handler.filesystem.resources_handler import LOCAL_FILE_SCHEMES
from handler.media.overrides import (
    accepts_upload,
    remove_override,
    rename_overrides,
    store_override,
)
from handler.metadata import (
    meta_arcadedb_handler,
    meta_csdb_handler,
    meta_demozoo_handler,
    meta_flashpoint_handler,
    meta_gog_handler,
    meta_hltb_handler,
    meta_ifdb_handler,
    meta_igdb_handler,
    meta_launchbox_handler,
    meta_moby_handler,
    meta_playmatch_handler,
    meta_pouet_handler,
    meta_ra_handler,
    meta_sgdb_handler,
    meta_ss_handler,
    meta_steam_handler,
    meta_upc_handler,
    scene_id_or_none,
)
from handler.metadata.launchbox_handler.media import (
    RECOGNIZED_VIDEO_EXTENSIONS,
    record_launchbox_media_paths,
)
from handler.metadata.ss_handler import (
    ScreenScraperExhaustedError,
    add_ss_auth_to_url,
)
from handler.recommendation import similar_roms
from handler.roms.conversion import promote_single_file_to_folder
from handler.roms.files import assert_name_free, select_files
from handler.scan.sources import (
    RESCAN_RULES,
    SCAN_CLAIMS_KEY,
    MetadataSource,
    ScanType,
    usable_answer,
)
from handler.scan_handler import (
    MEDIA_PROVIDERS,
    build_hashless_fs_rom,
    build_physical_fs_name,
    build_physical_fs_path,
    download_rom_resources,
    refresh_provider_media,
    scan_rom,
)
from islands.conversion.cache import (
    RETRY_AFTER_SECONDS,
    FormatOutcome,
    get_redirect_path,
    may_start_conversion,
    parse_formats,
    resolve_format_download,
)
from islands.snapshots.db import db_snapshot_handler
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from models.audit_event import AuditAction, AuditTargetType
from models.collection import (
    Collection,
    SmartCollection,
    VirtualCollection,
    VirtualCollectionId,
)
from models.limits import TITLE_ID_MAX_LENGTH
from models.permission import PermAction, PermEntity
from models.platform import Platform
from models.rom import (
    ARCADEDB_ID_MAX_LENGTH,
    HAS_FILE_ON_DISK_FILTERS,
    IFDB_ID_MAX_LENGTH,
    MEDIA_OVERRIDES_KEY,
    METADATA_SOURCE_COLUMNS,
    PINNED_MEDIA_KEY_MAX_LENGTH,
    PINNED_MEDIA_KEY_PATTERN,
    PINNED_MEDIA_MAX_ITEMS,
    PROVIDER_METADATA_COLUMNS,
    ROM_NAME_MAX_LENGTH,
    UPC_MAX_LENGTH,
    LockableField,
    Rom,
    RomFile,
    RomFileCategory,
    RomIdentity,
    RomUserStatus,
    SaveTargetLayout,
    apply_file_stats,
    compute_name_sort_key,
)
from utils import int_or_none, safe_str_to_bool, switch
from utils.background_tasks import fire_and_forget
from utils.database import is_statement_timeout
from utils.filesystem import check_filename_length, sanitize_filename
from utils.hashing import crc32_to_hex
from utils.json_module import loads_strict
from utils.m3u import generate_m3u_content, needs_generated_playlist
from utils.nginx import (
    FileRedirectResponse,
    ZipContentLine,
    ZipResponse,
    content_disposition,
)
from utils.router import APIRouter, OrderDirQuery, RomIdPath, as_query_dependency
from utils.screenshots import continue_playing_screenshot
from utils.ssrf import is_internal_origin_url, validate_url_syntax
from utils.uploads import check_asset_upload_size
from utils.validation import (
    MAX_ROM_IDS_PER_QUERY,
    BulkIds,
    QueryValues,
    RomIdScope,
    ValidationError,
    ValueList,
    dedupe_in_order,
    parse_comma_separated_ids,
)
from utils.zip_cache import (
    BULK_CACHE_MAX_ROMS,
    ZipFileEntry,
    get_bulk_namespace,
    get_cache_key,
    get_cached_zip,
    resolve_cached_zip,
)

from .easyrpg import router as easyrpg_router
from .files import router as files_router
from .installs import router as installs_router
from .manual import router as manual_router
from .media import router as media_router
from .notes import router as notes_router
from .patch import router as patch_router
from .screenshot import router as screenshot_router
from .soundtrack import router as soundtrack_router
from .upload import router as upload_router
from .walkthrough import router as walkthrough_router

router = APIRouter(
    prefix="/roms",
    tags=["roms"],
)
router.include_router(upload_router)
router.include_router(files_router)
router.include_router(easyrpg_router)
router.include_router(installs_router)
router.include_router(manual_router)
router.include_router(media_router)
router.include_router(walkthrough_router)
router.include_router(soundtrack_router)
router.include_router(screenshot_router)
router.include_router(notes_router)
router.include_router(patch_router)


# RomUser fields the statuses filter branches on.
STATUS_MEMBERSHIP_FIELDS = frozenset({"status", "now_playing", "backlogged", "hidden"})


def refresh_affected_smart_collections(
    rom_ids: Sequence[int], membership_only: bool = False
) -> None:
    """Follow a change into the cached smart collection membership.

    The write has already been committed, so a stale count is the worst this
    can cost, and reporting it back as a failed write would be a lie.
    """
    try:
        db_collection_handler.refresh_smart_collections_for_roms(
            rom_ids, membership_only=membership_only
        )
    except Exception as e:
        log.error(f"Couldn't refresh smart collections for {rom_ids}: {e}")


def refresh_scoped_smart_collections(collection_id: int) -> None:
    """Like `refresh_affected_smart_collections`, for the smart collections
    scoped to a collection whose visibility or existence changed."""
    try:
        db_collection_handler.refresh_smart_collections_scoped_to(collection_id)
    except Exception as e:
        log.error(f"Couldn't refresh smart collections scoped to {collection_id}: {e}")


def build_unscoped_sidecar_cache_key(
    user_id: int,
    order_by: str,
    order_dir: str,
    group_by_meta_id: bool,
    is_unscoped: bool,
) -> str | None:
    """Cache key for the unscoped char-index / rom-id-index sidecars; None for
    scoped/searched sets, which are computed live. Embeds the per-user sort
    version on RomUser-column sorts and the sibling version on grouped sets,
    so exactly the writes that move a set rotate its key.
    """
    if not is_unscoped:
        return None

    return _sidecar_cache_key(user_id, order_by, order_dir, group_by_meta_id)


def _sidecar_cache_key(
    user_id: int, order_by: str, order_dir: str, group_by_meta_id: bool
) -> str:
    user_part = f"u{user_id}"
    if sorts_by_rom_user_column(order_by, user_id):
        user_part = f"{user_part}.{user_sort_cache_version(user_id)}"
    if group_by_meta_id:
        user_part = f"{user_part}.s{user_sibling_cache_version(user_id)}"

    return f"all:{user_part}:o{order_by}:d{order_dir}:g{int(group_by_meta_id)}"


def build_grouped_page_cache_key(
    user_id: int,
    order_by: str,
    order_dir: str,
    platform_id: int,
) -> str:
    """Cache key for the sidecars of a grouped, single-platform gallery."""
    base_key = _sidecar_cache_key(user_id, order_by, order_dir, True)
    return f"{base_key}:p{platform_id}"


def build_unscoped_filter_values_cache_key(
    user_id: int, is_unscoped: bool
) -> str | None:
    """Filter values ignore ordering and grouping (their query strips both),
    so one per-user entry serves every sort."""
    return f"all:u{user_id}" if is_unscoped else None


class RomUpdateForm(BaseModel):
    igdb_id: str | None = None
    """IGDB game ID."""
    sgdb_id: str | None = None
    """SteamGridDB game ID."""
    moby_id: str | None = None
    """MobyGames game ID."""
    ss_id: str | None = None
    """ScreenScraper game ID."""
    ra_id: str | None = None
    """RetroAchievements game ID."""
    launchbox_id: str | None = None
    """LaunchBox game ID."""
    hasheous_id: str | None = None
    """Hasheous game ID."""
    tgdb_id: str | None = None
    """TheGamesDB game ID."""
    flashpoint_id: str | None = None
    """Flashpoint game ID."""
    hltb_id: str | None = None
    """HowLongToBeat game ID."""
    demozoo_id: str | None = None
    """Demozoo production ID."""
    pouet_id: str | None = None
    """Pouët production ID."""
    csdb_id: str | None = None
    """CSDb release ID."""
    steam_id: str | None = None
    """Steam app ID."""
    gog_id: str | None = None
    """GOG product ID."""
    arcadedb_id: str | None = Field(default=None, max_length=ARCADEDB_ID_MAX_LENGTH)
    """Arcade Database ID, a MAME romset's short name."""
    ifdb_id: str | None = Field(default=None, max_length=IFDB_ID_MAX_LENGTH)
    """Interactive Fiction Database (IFDB) ID."""
    libretro_id: str | None = None
    """Libretro thumbnail ID."""
    raw_igdb_metadata: str | None = None
    """Raw IGDB metadata, as a JSON string."""
    raw_moby_metadata: str | None = None
    """Raw MobyGames metadata, as a JSON string."""
    raw_ss_metadata: str | None = None
    """Raw ScreenScraper metadata, as a JSON string."""
    raw_launchbox_metadata: str | None = None
    """Raw LaunchBox metadata, as a JSON string."""
    raw_hasheous_metadata: str | None = None
    """Raw Hasheous metadata, as a JSON string."""
    raw_flashpoint_metadata: str | None = None
    """Raw Flashpoint metadata, as a JSON string."""
    raw_hltb_metadata: str | None = None
    """Raw HowLongToBeat metadata, as a JSON string."""
    raw_demozoo_metadata: str | None = None
    """Raw Demozoo metadata, as a JSON string."""
    raw_pouet_metadata: str | None = None
    """Raw Pouët metadata, as a JSON string."""
    raw_csdb_metadata: str | None = None
    """Raw CSDb metadata, as a JSON string."""
    raw_steam_metadata: str | None = None
    """Raw Steam metadata, as a JSON string."""
    raw_gog_metadata: str | None = None
    """Raw GOG metadata, as a JSON string."""
    raw_arcadedb_metadata: str | None = None
    """Raw Arcade Database metadata, as a JSON string."""
    raw_ifdb_metadata: str | None = None
    """Raw IFDB metadata, as a JSON string."""
    raw_manual_metadata: str | None = None
    """Raw manual metadata, as a JSON string."""
    name: str | None = None
    name_sort_key: str | None = None
    """A custom sort key, used instead of the one derived from the name."""
    summary: str | None = None
    fs_name: str | None = None
    """The new name of the file or folder."""
    url_cover: str | None = None
    url_manual: str | None = None
    lock_fields: str | None = None
    """Fields to lock on this rom, as a JSON array. An edit also locks each field whose value it changes, unless `unlock_fields` names it."""
    unlock_fields: str | None = None
    """Fields to unlock on this rom, as a JSON array. Other locks stay as they are."""


MANUAL_METADATA_ADAPTER: Final = TypeAdapter(ManualMetadata)
# Each provider's blob as a rom's response declares it.
PROVIDER_METADATA_ADAPTERS: Final[dict[str, TypeAdapter[Any]]] = {
    column: TypeAdapter(field.annotation)
    for column in PROVIDER_METADATA_COLUMNS
    if (field := DetailedRomSchema.model_fields.get(column)) and field.annotation
}
LOCKED_FIELDS_ADAPTER: Final = TypeAdapter(list[LockableField])

# The columns each lock keeps when a rom is unmatched. A locked manual keeps
# its file through the unmatch's own path_manual rule.
_LOCKED_COLUMNS: Final[dict[LockableField, tuple[str, ...]]] = {
    LockableField.NAME: ("name", "name_sort_key", "name_sort_key_custom"),
    LockableField.SUMMARY: ("summary",),
    LockableField.COVER: ("url_cover", "path_cover_s", "path_cover_l"),
    LockableField.SCREENSHOTS: ("url_screenshots", "path_screenshots"),
}

# The provider ids the edit form sets; changing one rematches the rom.
MATCH_ID_FIELDS: Final = tuple(
    f for f in RomUpdateForm.model_fields if f.endswith("_id")
)
# Every id a match can set, including ones the form doesn't expose (gamelist).
UNMATCH_ID_FIELDS: Final = (
    "sgdb_id",
    *(column.key for column in METADATA_SOURCE_COLUMNS.values()),
)
# What an edit reports as changed, each read off one or more columns.
_EDIT_AUDIT_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "name": ("name",),
    "fs_name": ("fs_name",),
    "summary": ("summary",),
    "cover": ("url_cover", "path_cover_l"),
    "manual": ("url_manual",),
    "locks": ("locked_fields",),
}


def _record_rom_update(
    request: Request, before: Rom, after: Rom, *, artwork: bool = False
) -> None:
    """Record an edit as a rematch when a provider id moved, or otherwise as the fields it changed.

    Args:
        artwork: Whether the edit changed a media folder file, which no column shows.
    """
    providers = {
        f: getattr(after, f) for f in changed_fields(before, after, MATCH_ID_FIELDS)
    }
    changed = [
        label
        for label, columns in _EDIT_AUDIT_FIELDS.items()
        if changed_fields(before, after, columns)
    ]
    if artwork:
        changed.append("artwork")
    if not providers and not changed:
        return

    data: dict[str, Any] = {"changed": changed}
    for field in ("name", "fs_name"):
        if field in changed:
            data[field] = change(before, after, field)
    if providers:
        data["providers"] = providers
    record(
        AuditAction.ROM_MATCH if providers else AuditAction.ROM_EDIT,
        request,
        AuditTarget.of_rom(after),
        data,
    )


PinnedMediaKey = Annotated[
    str,
    StringConstraints(
        max_length=PINNED_MEDIA_KEY_MAX_LENGTH, pattern=PINNED_MEDIA_KEY_PATTERN
    ),
]


class RomUserData(BaseModel):
    is_main_sibling: bool | None = None
    """Whether this rom is the main version of its game."""
    backlogged: bool | None = None
    """Whether this rom is in the backlog."""
    now_playing: bool | None = None
    """Whether this rom is currently being played."""
    hidden: bool | None = None
    """Whether this rom is hidden."""
    rating: int | None = Field(default=None, ge=0, le=10)
    """User rating for this rom (0-10)."""
    difficulty: int | None = Field(default=None, ge=0, le=10)
    """User difficulty rating for this rom (0-10)."""
    completion: int | None = Field(default=None, ge=0, le=100)
    """User completion percentage for this rom (0-100)."""
    status: RomUserStatus | None = None
    """User play status for this rom."""
    pinned_media: Annotated[
        list[PinnedMediaKey] | None, AfterValidator(dedupe_in_order)
    ] = Field(default=None, max_length=PINNED_MEDIA_MAX_ITEMS)
    """The media keys to show on the overview, in order. Null restores the default selection."""


# A default keeps the body optional, since an edit may send only query flags.
_EMPTY_ROM_UPDATE_FORM: Final = RomUpdateForm()


async def parse_rom_update_form(
    request: Request,
    form: Annotated[RomUpdateForm, Form()] = _EMPTY_ROM_UPDATE_FORM,
) -> RomUpdateForm:
    # Only sent keys count as provided; FastAPI reads an empty value as unset.
    form_keys = (await request.form()).keys() & RomUpdateForm.model_fields.keys()
    return RomUpdateForm.model_validate({key: getattr(form, key) for key in form_keys})


def parse_lock_change(form_data: RomUpdateForm, form_key: str) -> set[str]:
    """The fields a `lock_fields` or `unlock_fields` form value names."""
    raw = getattr(form_data, form_key)
    if not raw:
        return set()
    try:
        return set(LOCKED_FIELDS_ADAPTER.validate_json(raw))
    except PydanticValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"The locked fields are not valid: {exc}",
        ) from exc


def parse_raw_metadata(
    form_data: RomUpdateForm, form_key: str
) -> dict[str, Any] | None:
    if form_key not in form_data.model_fields_set:
        return None

    raw_json = getattr(form_data, form_key, None)
    if not raw_json or str(raw_json).strip() == "":
        return None

    try:
        metadata = loads_strict(str(raw_json))
    except ValueError as e:
        log.warning(f"Invalid JSON for {form_key}: {e}")
        return None

    if not isinstance(metadata, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid {form_key}: expected a JSON object",
        )
    # Manual metadata is checked strictly by its adapter instead.
    if form_key == "raw_manual_metadata":
        return metadata
    return clean_metadata_name_lists(form_key.removeprefix("raw_"), metadata)


# Provider media is stored as PNG, except videos, which keep their source extension.
STORED_MEDIA_EXTENSIONS: Final = frozenset((".png", *RECOGNIZED_VIDEO_EXTENSIONS))
STORED_MEDIA_STEM: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _is_stored_media_path(path: object, folder: str) -> bool:
    if not isinstance(path, str):
        return False
    head, name = posixpath.split(path)
    stem, ext = posixpath.splitext(name)
    return (
        head == folder
        and STORED_MEDIA_STEM.fullmatch(stem) is not None
        and ext.lower() in STORED_MEDIA_EXTENSIONS
    )


async def check_media_url(field: str, url: str | None, stored: str | None) -> None:
    """Refuse a client-supplied URL that can't be fetched, or a local-file URI or
    internal-origin URL, which only the server may record.

    Args:
        stored: The value already saved, which the client may echo back unchanged.
    """
    if not url or url == stored:
        return
    if url.lower().startswith(LOCAL_FILE_SCHEMES):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field}: local file URLs are not accepted",
        )
    try:
        validate_url_syntax(url, field)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message
        ) from exc
    if await is_internal_origin_url(url):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field}: internal addresses are not accepted",
        )


def _media_url_slots(metadata: dict[str, Any]) -> Iterator[tuple[dict[str, Any], str]]:
    for media_type in MetadataMediaType:
        yield metadata, f"{media_type.value}_url"
        for disc in metadata.get(f"{media_type.value}_extra_discs") or []:
            yield disc, "url"


def confine_provider_media(
    metadata: dict[str, Any], stored: dict[str, Any] | None, rom: Rom, form_key: str
) -> None:
    """Drop client-supplied media paths outside the rom's own media folders, and media
    URLs (or disc entries) the rom's stored provider metadata doesn't already hold.

    Args:
        metadata: The client-supplied provider dict, edited in place.
        stored: The same provider's dict as the rom holds it.
        rom: The rom being updated.
        form_key: The form field the dict came from, for errors and logs.
    """
    invalid = HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=f"Invalid {form_key}",
    )
    try:
        recorded = fs_resource_handler.recorded_media(metadata, MetadataMediaType)
    except (AttributeError, TypeError) as exc:
        raise invalid from exc
    if any(m.url is not None and not isinstance(m.url, str) for m in recorded):
        raise invalid

    for media in recorded:
        path = media.owner[media.key]
        folder = fs_resource_handler.get_media_resources_path(
            rom.platform_id, rom.id, media.media_type
        )
        if not _is_stored_media_path(path, folder):
            log.warning(f"Ignoring media path {path!r} from {form_key} of rom {rom.id}")
            media.owner[media.key] = None

    known = {owner.get(key) for owner, key in _media_url_slots(stored or {})}

    def untrusted(url: object) -> bool:
        if isinstance(url, str) and url in known:
            return False
        log.warning(f"Ignoring media URL {url!r} from {form_key} of rom {rom.id}")
        return True

    for media_type in MetadataMediaType:
        url_key = f"{media_type.value}_url"
        if metadata.get(url_key) is not None and untrusted(metadata[url_key]):
            del metadata[url_key]
        discs_key = f"{media_type.value}_extra_discs"
        if metadata.get(discs_key):
            metadata[discs_key] = [
                disc for disc in metadata[discs_key] if not untrusted(disc.get("url"))
            ]


class CustomLimitOffsetPage[T: PydanticBaseModel](LimitOffsetPage[T]):
    total: int | None = Field(ge=0)  # type: ignore[assignment]
    """The number of roms across all pages. Null when `with_total` is false, unless `with_rom_id_index` is true."""
    char_index: dict[str, int]
    """For each group of the sort, in gallery order, the position in the full result where it begins. A text sort groups by first letter, other sorts by platform, year, value or range. Empty when `with_char_index` is false, the sort has no groups, or a search ranks by relevance."""
    rom_id_index: list[int]
    """The IDs of every matching rom, in order. Empty when `with_rom_id_index` is false."""


# Month 1-12 and day 1-31, so a match is already a calendar day.
RELEASED_DAY_REGEX = re.compile(r"^(0?[1-9]|1[0-2])-(0?[1-9]|[12]\d|3[01])$")

# Each day widens the range union the index walks.
MAX_RELEASED_DAYS = 12


def parse_released_days(values: list[str] | None) -> list[tuple[int, int]]:
    """`["9-8", "2-29"]` as (month, day) pairs.

    Raises:
        HTTPException: 422 when a value is not a calendar day.
    """
    if not values:
        return []

    if len(values) > MAX_RELEASED_DAYS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"At most {MAX_RELEASED_DAYS} released_days may be requested",
        )

    days: list[tuple[int, int]] = []
    for value in values:
        matched = RELEASED_DAY_REGEX.match(value.strip())
        if not matched:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid released_days value: {value!r}, expected 'M-D'",
            )
        days.append((int(matched[1]), int(matched[2])))

    return days


ROM_FILTER_QUERY = as_query_dependency(RomFilterParams)

# How long one query of a gallery search may run.
SEARCH_STATEMENT_TIMEOUT_SECONDS = 15


@protected_route(
    router.get,
    "",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The request sends both `rom_ids` and `ra_ids`."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": (
                f"A query for `search_term` ran longer than"
                f" {SEARCH_STATEMENT_TIMEOUT_SECONDS} seconds and was stopped."
            )
        },
    },
)
def get_roms(
    request: Request,
    filters: Annotated[RomFilterParams, Depends(ROM_FILTER_QUERY)],
    params: Annotated[PageParams, Depends(PAGE_QUERY)],
    with_char_index: Annotated[
        bool,
        Query(
            description=(
                "Whether to return `char_index`: a map from each group of the"
                " sort to the position in the full result where it starts, for a"
                ' jump bar. `{"A": 0, "B": 38}` means the first rom starting with'
                " B is at position 38. Groups are listed in gallery order. Text"
                " sorts group by first letter. `platform_id` groups by platform"
                " name. `created_at`, `updated_at` and `last_played` group by year"
                " in the zone `utc_offset` gives, and `first_release_date` by year"
                " in UTC. `rating` and `difficulty` group by value."
                " `average_rating`, `fs_size_bytes` and `hltb_main_story` group by"
                ' range, such as `10–100 MB`. Roms without a value are under `"Unknown"`.'
                " It is empty for other sorts and when a search is ranked by"
                " relevance."
            )
        ),
    ] = True,
    utc_offset: Annotated[
        int,
        Query(
            ge=-14 * 60,
            le=14 * 60,
            description=(
                "The caller's offset from UTC in minutes, positive east of"
                " Greenwich, such as `60` for Paris in winter. It sets where a year"
                " ends in the `char_index` groups of a `created_at`, `updated_at`"
                " or `last_played` sort. Send the offset in effect on 1 January."
            ),
        ),
    ] = 0,
    with_rom_id_index: Annotated[
        bool,
        Query(
            description=(
                "Whether to return `rom_id_index`: the IDs of every matching rom,"
                " in result order. With the whole ordered list up front, a client"
                " can size a scrollbar and fetch any part of the list later. The"
                " returned page is a slice of that list, and `total` is filled in"
                " at no extra cost. The list grows with the number of results, so"
                " turn it off for small lists and when fetching the next page of a"
                " list you already have."
            )
        ),
    ] = True,
    with_total: Annotated[
        bool,
        Query(
            description=(
                "Whether to count the matching roms and return the count in `total`."
                " Set it to false when you already know the count, such as when"
                " fetching the next page of a list. `total` is then null, unless"
                " `with_rom_id_index` is true, in which case it is filled in anyway."
            )
        ),
    ] = True,
    with_provider_metadata: Annotated[
        bool,
        Query(
            description=(
                "Whether to include the raw metadata from each provider, in fields"
                " such as `igdb_metadata` and `ss_metadata`. Set it to false for a"
                " smaller response. When false, those fields are null. When true,"
                " a provider with no match gives an empty object."
                " `manual_metadata` and the merged `metadatum` are always"
                " included."
            )
        ),
    ] = True,
    order_by: Annotated[
        str,
        Query(
            description=(
                "The field to sort by, such as `name`, `created_at`,"
                " `fs_size_bytes`, `first_release_date`, `average_rating`,"
                " `last_played` or `play_time_ms`. An unknown field sorts by"
                " name. When empty, results"
                " are also sorted by name, except for a search of two or more"
                " words or at least three characters, which is ranked by"
                " relevance: exact name or alias matches first, then names that"
                " start with the search term, then phrase matches."
            ),
        ),
    ] = "",
    order_dir: OrderDirQuery = "asc",
    updated_after: Annotated[
        datetime | None,
        Query(
            description="Filter roms updated after this datetime (ISO 8601 format with timezone information)."
        ),
    ] = None,
    released_days: Annotated[
        QueryValues[str],
        Query(
            description=(
                "Days of the year the rom was released on, as 'M-D' (e.g. '9-8'),"
                " matching any year. Repeat the parameter for more than one day."
                " A day no year has, such as '2-30', matches nothing."
            )
        ),
    ] = None,
    released_before_year: Annotated[
        int | None,
        Query(
            description=(
                "Exclusive upper bound on the years `released_days` matches."
                " Ignored on its own."
            ),
            ge=1,
        ),
    ] = None,
    with_files: Annotated[
        bool,
        Query(
            description=(
                "Whether to include each rom's `files`: the files that make it up,"
                " with their sizes and hashes. Off by default, since lists rarely"
                " need them."
            )
        ),
    ] = False,
    rom_ids: Annotated[
        RomIdScope,
        Query(
            description=(
                "Load exactly these roms, in this order, instead of a page."
                f" Repeat the parameter, up to {MAX_ROM_IDS_PER_QUERY} ids. Ids"
                " the caller can't see, or that no longer exist, are left out."
                " Filters don't narrow the result, the sidecars and the total"
                " are skipped, and `offset` and `limit` come back as 0 and the"
                " id count."
            ),
        ),
    ] = None,
    ra_ids: Annotated[
        RomIdScope,
        Query(
            description=(
                "Load the roms matched to these RetroAchievements game IDs,"
                " in this order, instead of a page. It works like `rom_ids`,"
                " with the same cap, and can't be combined with it. A game"
                " matched by several roms returns each of them."
            ),
        ),
    ] = None,
) -> CustomLimitOffsetPage[SimpleRomSchema]:
    """Retrieve a page of roms, or the roms named by `rom_ids` or `ra_ids`."""
    perms = get_permissions(request)

    def _transform(session: Session, items: Sequence[Rom]) -> list[SimpleRomSchema]:
        item_ids = [i.id for i in items]
        files_by_rom = (
            db_rom_handler.get_files_for_roms(item_ids, session=session)
            if with_files
            else {}
        )
        siblings_by_rom = db_rom_handler.get_siblings_for_roms(
            item_ids,
            user_id=request.user.id,
            session=session,
            visibility=perms.rom_visibility,
        )
        rom_ids_with_notes = db_rom_handler.get_rom_ids_with_notes(
            item_ids, user_id=request.user.id, session=session
        )
        play_times = db_play_session_handler.get_total_play_times(
            request.user.id, item_ids, session=session
        )
        group_play_times = (
            db_rom_handler.get_group_play_times(
                item_ids,
                request.user.id,
                visibility=perms.rom_visibility,
                session=session,
            )
            if filters.group_by_meta_id
            else {}
        )
        if with_files:
            for item in items:
                apply_file_stats(item, files_by_rom.get(item.id, []))

        # Continue-playing rail
        screenshot_by_rom: dict[int, str | None] = {}
        if filters.last_played:
            latest_saves = db_save_handler.get_latest_saves_for_roms(
                user_id=request.user.id, rom_ids=item_ids, session=session
            )
            for item in items:
                screenshot_by_rom[item.id] = continue_playing_screenshot(
                    item, latest_saves.get(item.id)
                )

        return [
            SimpleRomSchema.from_orm_with_request(
                db_rom=item,
                request=request,
                files=files_by_rom.get(item.id, []),
                siblings=siblings_by_rom.get(item.id, []),
                screenshot_path=screenshot_by_rom.get(item.id),
                has_notes=item.id in rom_ids_with_notes,
                play_time_ms=play_times.get(item.id, 0),
                group_play_time_ms=group_play_times.get(item.id),
                with_provider_metadata=with_provider_metadata,
            )
            for item in items
        ]

    def _hydrate(session: Session, page_ids: list[int]) -> list[SimpleRomSchema]:
        if not page_ids:
            return []
        # The access check on caller-supplied ids; paged ids already passed the
        # filters and the sibling grouping, so neither is re-run.
        page_rows = session.scalars(
            db_rom_handler.get_page_rows_query(
                page_ids,
                visibility=perms.rom_visibility,
                include_file_stats=not with_files,
            )
        ).all()
        rows_by_id = {rom.id: rom for rom in page_rows}
        return _transform(session, [rows_by_id[i] for i in page_ids if i in rows_by_id])

    if ra_ids is not None:
        if rom_ids is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Send rom_ids or ra_ids, not both.",
            )
        rom_ids_by_ra_id: dict[int, list[int]] = {}
        for rom_id, ra_id in db_rom_handler.get_roms_by_ra_ids(ra_ids):
            if ra_id is not None:
                rom_ids_by_ra_id.setdefault(ra_id, []).append(rom_id)
        rom_ids = [
            rom_id
            for ra_id in ra_ids
            for rom_id in sorted(rom_ids_by_ra_id.get(ra_id, []))
        ]

    if rom_ids is not None:
        # The caller already holds the ordered list, so nothing spans the set.
        with sync_session.begin() as session:
            return CustomLimitOffsetPage(
                items=_hydrate(session, rom_ids),
                total=None,
                limit=max(len(rom_ids), 1),
                offset=0,
                char_index={},
                rom_id_index=[],
            )

    # A search the user typed past keeps running on the server after the browser
    # drops it, so a cap keeps abandoned keystrokes from piling up.
    timeout = SEARCH_STATEMENT_TIMEOUT_SECONDS if filters.search_term else None
    try:
        with statement_timeout(timeout):
            parsed_released_days = parse_released_days(released_days)

            # Normalised once so the query layer and every cache key agree on case.
            order_by = order_by.lower()
            order_dir = order_dir.lower()

            unfiltered_query, sort_key = db_rom_handler.get_roms_query(
                user_id=request.user.id,
                order_by=order_by,
                order_dir=order_dir,
                search_term=filters.search_term,
            )

            filter_kwargs: dict[str, Any] = {
                "sort_key": sort_key,
                "order_by": order_by,
                "order_dir": order_dir,
                "user_id": request.user.id,
                "visibility": perms.rom_visibility,
                "updated_after": updated_after,
                "released_days": parsed_released_days,
                "released_before_year": released_before_year,
            }
            # Filter down the query
            query = db_rom_handler.filter_roms(
                query=unfiltered_query,
                filters=filters,
                **filter_kwargs,
                # Only ids, letters and counts are selected from it; the page's rows load
                # through get_page_rows_query below.
                include_related=False,
            )

            # Cache only the unscoped library scan (and a grouped single-platform set,
            # keyed by its platform): the sidecar cache key encodes user/order/grouping
            # but not the filters, so anything that narrows `query` has to gate caching
            # or a narrowed list leaks under the shared "all" key.
            is_unfiltered = (
                not filters.has_filters()
                and not updated_after
                and not parsed_released_days
            )
            is_unscoped = not filters.has_scope() and is_unfiltered

            # One key for both ordered sidecars: the same request must not read the
            # char index and the id index under different per-user versions.
            sidecar_cache_key: str | None = None
            if is_unscoped:
                sidecar_cache_key = build_unscoped_sidecar_cache_key(
                    request.user.id, order_by, order_dir, filters.group_by_meta_id, True
                )
            # The grouping window spans the whole set even for one page, so a grouped
            # single-platform gallery is cached too, one key per platform.
            elif (
                filters.group_by_meta_id
                and is_unfiltered
                and filters.has_only_platform_scope()
                and filters.platform_ids
                and len(filters.platform_ids) == 1
            ):
                sidecar_cache_key = build_grouped_page_cache_key(
                    request.user.id, order_by, order_dir, filters.platform_ids[0]
                )

            # A grouped page reads its window of the list the index request cached,
            # since the live page runs the grouping window over the whole set.
            cached_page: tuple[list[int], int] | None = None
            if (
                not with_rom_id_index
                and filters.group_by_meta_id
                and sidecar_cache_key is not None
            ):
                cached_page = db_rom_handler.get_cached_rom_id_page(
                    sidecar_cache_key, params.offset, params.limit
                )

            # Each grouped statement regroups the whole set, so one read of the ordered
            # IDs answers the page, the total and the sort groups together.
            read_ids = with_rom_id_index or (
                filters.group_by_meta_id
                and cached_page is None
                and (with_char_index or with_total)
            )

            # The ID list spans the whole result set. Callers that only need a page, such
            # as the home rails, turn off the groups, the ID list and the total.
            ordered_ids, char_index = db_rom_handler.get_gallery_index(
                query,
                unfiltered_query,
                filters,
                with_ids=read_ids,
                with_groups=with_char_index,
                utc_offset_minutes=utc_offset,
                # Only an index request builds the cached list.
                cache_key=(
                    sidecar_cache_key if with_rom_id_index or not read_ids else None
                ),
                **filter_kwargs,
            )
            char_index_dict = dict(char_index)

            # Hydrate the requested page and its additional data
            with sync_session.begin() as session:

                def resolve_total() -> int | None:
                    # A caller scrolling a gallery it already sized opts out of the count.
                    if not (with_total or with_rom_id_index):
                        return None
                    if read_ids:
                        # The IDs already span the result set, so the count is free.
                        return len(ordered_ids)
                    if cached_page is not None:
                        return cached_page[1]
                    return db_rom_handler.get_rom_count(query=query, session=session)

                if read_ids:
                    page_ids = ordered_ids[params.offset : params.offset + params.limit]
                elif cached_page is not None:
                    page_ids = cached_page[0]
                else:
                    # Ordering the entity itself carries every JSON metadata blob
                    # through the sort, for a page that keeps `limit` of them.
                    page_ids = list(
                        session.scalars(
                            query.with_only_columns(Rom.id)
                            .offset(params.offset)
                            .limit(params.limit)
                        ).all()
                    )

                return CustomLimitOffsetPage(
                    items=_hydrate(session, page_ids),
                    total=resolve_total(),
                    limit=params.limit,
                    offset=params.offset,
                    char_index=char_index_dict,
                    rom_id_index=ordered_ids if with_rom_id_index else [],
                )
    except DBAPIError as exc:
        if not is_statement_timeout(exc):
            raise
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The search took too long. Try a longer or more specific search.",
        ) from exc


@protected_route(router.get, "/identifiers", [Scope.ROMS_READ])
def get_rom_identifiers(
    request: Request,
) -> list[int]:
    """Retrieve rom identifiers."""
    perms = get_permissions(request)
    return db_rom_handler.get_rom_ids(
        user_id=request.user.id,
        visibility=perms.rom_visibility,
    )


@protected_route(router.get, "/random", [Scope.ROMS_READ])
def get_random_rom(
    request: Request,
    platform_ids: Annotated[
        QueryValues[int],
        Query(
            description=(
                "Platform internal ids. Multiple values are allowed by repeating the"
                " parameter, and the pick will match any of the values."
            ),
        ),
    ] = None,
    collection_id: Annotated[
        int | None,
        Query(description="The ID of the collection.", ge=1),
    ] = None,
    virtual_collection_id: Annotated[
        VirtualCollectionId,
        Query(description="The ID of the virtual collection."),
    ] = None,
    smart_collection_id: Annotated[
        int | None,
        Query(description="The ID of the smart collection.", ge=1),
    ] = None,
) -> SimpleRomSchema | None:
    """Retrieve one rom picked at random, or null when the scope holds none.

    Sampled on the primary key instead of paged to, so the pick doesn't get
    slower as the library grows.
    """
    perms = get_permissions(request)

    base_query, _ = db_rom_handler.get_roms_query(user_id=request.user.id)
    query = db_rom_handler.filter_roms(
        query=base_query,
        # This route scopes the pick; it exposes no filters of its own.
        filters=RomFilterParams(
            platform_ids=platform_ids,
            collection_id=collection_id,
            virtual_collection_id=virtual_collection_id,
            smart_collection_id=smart_collection_id,
        ),
        user_id=request.user.id,
        visibility=perms.rom_visibility,
        include_related=False,
    )

    rom_id = db_rom_handler.get_random_rom_id(query=query)
    if rom_id is None:
        return None

    rom = db_rom_handler.get_rom_simple(rom_id)
    if not rom:
        return None

    # The fetch is by raw id, so it re-checks the row it actually loaded rather
    # than trusting the filter that chose the id: a rom that moved to a hidden
    # platform in between was picked under its old one. Reads no database, and
    # null keeps a hidden rom indistinguishable from an empty scope.
    if not perms.can_see_rom(rom):
        return None

    return SimpleRomSchema.from_orm_with_request(rom, request)


def _bulk_download_target(
    platform_id: int | None,
    collection_id: int | None,
    smart_collection_id: int | None,
    virtual_collection_id: str | None,
) -> AuditTarget | None:
    """What a bulk download took whole, or None for a hand-picked list of roms."""
    if platform_id:
        platform = db_platform_handler.get_platform(platform_id)
        return AuditTarget.of_platform(platform) if platform else None
    if virtual_collection_id:
        name, _ = VirtualCollection.from_id(virtual_collection_id)
        return AuditTarget(
            AuditTargetType.VIRTUAL_COLLECTION, virtual_collection_id, name
        )
    collection: Collection | SmartCollection | None
    if collection_id:
        collection = db_collection_handler.get_collection(
            collection_id, visibility=UNRESTRICTED
        )
    elif smart_collection_id:
        collection = db_collection_handler.get_smart_collection(smart_collection_id)
    else:
        return None
    return AuditTarget.of_collection(collection) if collection else None


@protected_route(
    router.get,
    "/download",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The `rom_ids` value is not a comma-separated list of IDs, or the request names no roms, platform or collection."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see matches the request."
        },
    },
)
async def download_roms(
    request: Request,
    rom_ids: Annotated[
        str | None,
        Query(
            description="Comma-separated list of ROM IDs to download as a zip file.",
        ),
    ] = None,
    platform_id: Annotated[
        int | None,
        Query(description="Download every ROM in this platform as a zip file."),
    ] = None,
    collection_id: Annotated[
        int | None,
        Query(description="Download every ROM in this collection as a zip file.", ge=1),
    ] = None,
    virtual_collection_id: Annotated[
        VirtualCollectionId,
        Query(
            description="Download every ROM in this virtual collection as a zip file.",
        ),
    ] = None,
    smart_collection_id: Annotated[
        int | None,
        Query(
            description="Download every ROM in this smart collection as a zip file.",
            ge=1,
        ),
    ] = None,
    filename: Annotated[
        str | None,
        Query(
            description="Name for the zip file (optional).",
        ),
    ] = None,
) -> Response:
    """Download a list of roms as a zip file."""

    current_username = (
        request.user.username if request.user.is_authenticated else "unknown"
    )
    visibility = get_rom_visibility_filter(request)

    # Resolve the target ROM IDs
    if platform_id or collection_id or virtual_collection_id or smart_collection_id:
        rom_id_list = db_rom_handler.get_rom_ids(
            user_id=request.user.id,
            platform_ids=[platform_id] if platform_id else None,
            collection_id=collection_id,
            virtual_collection_id=virtual_collection_id,
            smart_collection_id=smart_collection_id,
            visibility=visibility,
            **HAS_FILE_ON_DISK_FILTERS,
        )
    elif rom_ids:
        try:
            rom_id_list = parse_comma_separated_ids(rom_ids, "ROM ID")
        except ValidationError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=e.message
            ) from e
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No ROM IDs or platform/collection selector provided",
        )

    if not rom_id_list:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No ROMs found to download",
        )

    rom_objects = db_rom_handler.get_roms_by_ids(rom_id_list)

    # Drop roms hidden from the caller so they can't be pulled by direct id.
    rom_objects = [rom for rom in rom_objects if visibility.allows(rom)]

    if not rom_objects:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No ROMs found with the provided IDs",
        )

    # Check if all requested ROMs were found
    found_ids = {rom.id for rom in rom_objects}
    missing_ids = set(rom_id_list) - found_ids
    if missing_ids:
        log.warning(
            f"User {hl(current_username, color=BLUE)} requested ROMs with IDs {missing_ids} that were not found"
        )

    log.info(
        f"User {hl(current_username, color=BLUE)} is downloading {len(rom_objects)} ROMs as zip"
    )

    def served(response: Response) -> Response:
        # Recorded once there's a response, so a download that failed isn't logged.
        record_download(
            request,
            lambda: _bulk_download_target(
                platform_id,
                collection_id,
                smart_collection_id,
                virtual_collection_id,
            ),
            f"bulk:{binascii.crc32(','.join(map(str, sorted(found_ids))).encode())}",
            {"count": len(rom_objects), "rom_ids": sorted(found_ids)},
            action=AuditAction.ROM_BULK_DOWNLOAD,
        )
        return response

    all_entries = []
    for rom in rom_objects:
        rom_files = sorted(rom.files, key=lambda x: x.file_name)
        for file in rom_files:
            all_entries.append(
                ZipFileEntry(
                    download_name=file.full_path,
                    full_path=file.full_path,
                    file_size_bytes=file.file_size_bytes,
                    updated_at_epoch=file.updated_at.timestamp(),
                )
            )

    if filename:
        file_name = sanitize_filename(filename)
    else:
        content_summary = "\n".join(
            f"{e.download_name}:{e.file_size_bytes}" for e in all_entries
        ).encode()
        file_name = f"{len(rom_objects)} ROMs ({crc32_to_hex(binascii.crc32(content_summary))}).zip"

    range_header = request.headers.get("range")
    if range_header and len(rom_objects) <= BULK_CACHE_MAX_ROMS:
        redirect_path = await resolve_cached_zip(
            get_bulk_namespace([r.id for r in rom_objects]),
            all_entries,
            log_label=f"bulk download ({len(rom_objects)} ROMs)",
        )
        if redirect_path:
            return served(
                FileRedirectResponse(
                    download_path=redirect_path,
                    filename=file_name,
                )
            )

    content_lines = [
        ZipContentLine(
            crc32=None,
            size_bytes=e.file_size_bytes,
            encoded_location=quote(f"/library/{e.full_path}"),
            filename=e.download_name,
        )
        for e in all_entries
    ]

    return served(
        ZipResponse(
            content_lines=content_lines,
            filename=file_name,
        )
    )


@protected_route(
    router.get,
    "/by-metadata-provider",
    [] if DISABLE_DOWNLOAD_ENDPOINT_AUTH else [Scope.ROMS_READ],
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "No metadata ID is given."},
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see matches the metadata IDs."
        },
    },
)
def get_rom_by_metadata_provider(
    request: Request,
    igdb_id: Annotated[int | None, Query(description="IGDB ID to search by")] = None,
    moby_id: Annotated[
        int | None, Query(description="MobyGames ID to search by")
    ] = None,
    ss_id: Annotated[
        int | None, Query(description="ScreenScraper ID to search by")
    ] = None,
    ra_id: Annotated[
        int | None, Query(description="RetroAchievements ID to search by")
    ] = None,
    launchbox_id: Annotated[
        int | None, Query(description="LaunchBox ID to search by")
    ] = None,
    hasheous_id: Annotated[
        int | None, Query(description="Hasheous ID to search by")
    ] = None,
    tgdb_id: Annotated[int | None, Query(description="TGDB ID to search by")] = None,
    flashpoint_id: Annotated[
        str | None, Query(description="Flashpoint ID to search by")
    ] = None,
    hltb_id: Annotated[int | None, Query(description="HLTB ID to search by")] = None,
    steam_id: Annotated[
        int | None, Query(description="Steam app ID to search by")
    ] = None,
    gog_id: Annotated[
        int | None, Query(description="GOG product ID to search by")
    ] = None,
) -> DetailedRomSchema:
    """Retrieve a rom by metadata ID."""

    if (
        not igdb_id
        and not moby_id
        and not ss_id
        and not ra_id
        and not launchbox_id
        and not hasheous_id
        and not tgdb_id
        and not flashpoint_id
        and not hltb_id
        and not steam_id
        and not gog_id
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one metadata ID must be provided",
        )

    rom = db_rom_handler.get_rom_by_metadata_id(
        igdb_id=igdb_id,
        moby_id=moby_id,
        ss_id=ss_id,
        ra_id=ra_id,
        launchbox_id=launchbox_id,
        hasheous_id=hasheous_id,
        tgdb_id=tgdb_id,
        flashpoint_id=flashpoint_id,
        hltb_id=hltb_id,
        steam_id=steam_id,
        gog_id=gog_id,
        visibility=get_rom_visibility_filter(request),
    )
    rom = visible_rom_or_404(request, rom, "ROM not found with given metadata IDs")

    return DetailedRomSchema.from_orm_with_request(rom, request)


@protected_route(
    router.get,
    "/by-hash",
    [] if DISABLE_DOWNLOAD_ENDPOINT_AUTH else [Scope.ROMS_READ],
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "No hash is given."},
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see matches the hashes."
        },
    },
)
def get_rom_by_hash(
    request: Request,
    crc_hash: Annotated[str | None, Query(description="CRC hash value")] = None,
    md5_hash: Annotated[str | None, Query(description="MD5 hash value")] = None,
    sha1_hash: Annotated[str | None, Query(description="SHA1 hash value")] = None,
    ra_hash: Annotated[
        str | None, Query(description="RetroAchievements hash value")
    ] = None,
) -> DetailedRomSchema:
    """Find a rom by the hash of the rom or one of its files."""
    if not crc_hash and not md5_hash and not sha1_hash and not ra_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one metadata hash value must be provided",
        )

    rom = db_rom_handler.get_rom_by_hash(
        crc_hash=crc_hash,
        md5_hash=md5_hash,
        sha1_hash=sha1_hash,
        ra_hash=ra_hash,
        visibility=get_rom_visibility_filter(request),
    )
    rom = visible_rom_or_404(
        request, rom, "No ROM or file found with given hash values"
    )

    return DetailedRomSchema.from_orm_with_request(rom, request)


@protected_route(router.get, "/filters", [Scope.ROMS_READ])
def get_rom_filters(request: Request) -> RomFiltersDict:
    """List the values the filter dropdowns offer across the whole library, counting only roms the caller can see."""
    from handler.database import db_rom_handler

    return db_rom_handler.get_rom_filters(get_rom_visibility_filter(request))


@protected_route(router.get, "/filter-values", [Scope.ROMS_READ])
def get_gallery_filter_values(
    request: Request,
    filters: Annotated[RomFilterParams, Depends(ROM_FILTER_QUERY)],
) -> RomFiltersDict:
    """List the options for the gallery's filter dropdowns from every rom the caller can see in the current platform, collection or search, ignoring the other filters so that selecting a value never removes the other options from its dropdown."""
    perms = get_permissions(request)
    unfiltered_query, _ = db_rom_handler.get_roms_query(
        user_id=request.user.id,
        search_term=filters.search_term,
    )
    scoped_query = db_rom_handler.filter_roms(
        query=unfiltered_query,
        filters=filters.scope_only(),
        user_id=request.user.id,
        visibility=perms.rom_visibility,
        # The filter values only select ids from this query.
        include_related=False,
    )
    # The only RomUser column these values read is `hidden`, and changing it
    # already bumps the global version, so the key needs no per-user version.
    return db_rom_handler.with_filter_values(
        query=scoped_query,
        cache_key=build_unscoped_filter_values_cache_key(
            request.user.id, not filters.has_scope()
        ),
    )


@protected_route(
    router.get,
    "/{id}/simple",
    [] if DISABLE_DOWNLOAD_ENDPOINT_AUTH else [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
def get_rom_simple(
    request: Request,
    id: RomIdPath,
) -> SimpleRomSchema:
    """Retrieve a rom by ID with the lightweight schema, which leaves out the caller's saves, states, screenshots, collections and notes."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom_simple(id), id)

    return SimpleRomSchema.from_orm_with_request(rom, request)


@protected_route(
    router.get,
    "/{id}/similar",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
def get_similar_roms(
    request: Request,
    id: RomIdPath,
    limit: Annotated[
        int, Query(ge=1, le=50, description="Maximum similar roms to return")
    ] = 12,
) -> list[SimilarRomSchema]:
    """Games in this library that resemble the given one.

    Read from the precomputed similarity graph, so unlike IGDB's own related
    games every result is a title the server actually holds.
    """

    visible_rom_or_404(request, db_rom_handler.get_rom_simple(id), id)

    permissions = get_permissions(request)
    similar = similar_roms(id, limit=limit, permissions=permissions)
    rom_ids = [item.rom.id for item in similar]
    with sync_session.begin() as session:
        play_times = db_play_session_handler.get_total_play_times(
            request.user.id, rom_ids, session=session
        )
        siblings_by_rom = db_rom_handler.get_siblings_for_roms(
            rom_ids,
            user_id=request.user.id,
            session=session,
            visibility=permissions.rom_visibility,
        )
    return [
        SimilarRomSchema(
            rom=SimpleRomSchema.from_orm_with_request(
                item.rom,
                request,
                siblings=siblings_by_rom.get(item.rom.id, []),
                play_time_ms=play_times.get(item.rom.id, 0),
            ),
            score=item.score,
            reasons=item.reasons,  # type: ignore[arg-type]
        )
        for item in similar
    ]


@protected_route(
    router.get,
    "/{id}",
    [] if DISABLE_DOWNLOAD_ENDPOINT_AUTH else [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
def get_rom(
    request: Request,
    id: RomIdPath,
) -> DetailedRomSchema:
    """Retrieve a rom by ID."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    return DetailedRomSchema.from_orm_with_request(rom, request)


CONTENT_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    status.HTTP_202_ACCEPTED: {
        "description": "The requested format is converting; retry after Retry-After."
    },
    status.HTTP_400_BAD_REQUEST: {
        "description": "`file_ids` is not a comma-separated list of integers, or a category filter names an unknown category."
    },
    status.HTTP_404_NOT_FOUND: {
        "description": "No rom the caller can see has this ID, or none of the rom's files match the filters."
    },
    status.HTTP_406_NOT_ACCEPTABLE: {
        "description": "No requested format can be served, or a format is requested for more than one file."
    },
}

FormatQuery = Annotated[
    str | None,
    Query(
        alias="format",
        description="Comma-separated formats the client can read, such as "
        "`zso,iso`. The stored file is served when its format is listed. "
        "Otherwise, a converted copy is served: 202 with Retry-After while it converts, 406 when no "
        "listed format can be produced. Single-file downloads only.",
    ),
]

_CATEGORY_NAMES: Final = ", ".join(f"`{category}`" for category in RomFileCategory)

IncludeCategoriesQuery = Annotated[
    str | None,
    Query(
        description="Comma-separated list of file categories to download, such as "
        "`game,update`. Files without a category count as `game`. "
        "When combined with `file_ids`, a file must match both. "
        f"The categories are {_CATEGORY_NAMES}.",
    ),
]

ExcludeCategoriesQuery = Annotated[
    str | None,
    Query(
        description="Comma-separated list of file categories to leave out, such as "
        "`manual,soundtrack`. It takes the same categories as `include_categories`, "
        "and a category in both lists is left out.",
    ),
]


async def _negotiate_format(
    request: Request,
    rom: Rom,
    files: list[RomFile],
    raw_formats: str | None,
    *,
    start: bool,
) -> Response | None:
    """The response a `?format=` download gets, or None to serve the stored file."""
    formats = parse_formats(raw_formats or "")
    if not formats:
        return None
    if len(files) != 1:
        raise HTTPException(
            status_code=status.HTTP_406_NOT_ACCEPTABLE,
            detail="A format can only be requested for a single file",
        )

    file = files[0]
    resolution = await resolve_format_download(
        rom,
        file,
        formats,
        allowed=may_start_conversion(request),
        start=start,
        touch=start,
    )
    if resolution.outcome == FormatOutcome.ORIGINAL:
        return None
    if resolution.outcome == FormatOutcome.PENDING:
        return Response(
            status_code=status.HTTP_202_ACCEPTED,
            headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        )
    if resolution.outcome == FormatOutcome.UNAVAILABLE or resolution.path is None:
        raise HTTPException(
            status_code=status.HTTP_406_NOT_ACCEPTABLE,
            detail=f"{file.file_name} can't be served as {', '.join(formats)}",
        )

    converted = resolution.path
    if DEV_MODE:
        return FileResponse(
            path=converted,
            filename=converted.name,
            headers={
                "Content-Disposition": content_disposition(converted.name),
                "Content-Type": "application/octet-stream",
            },
        )
    return FileRedirectResponse(
        download_path=get_redirect_path(converted), filename=converted.name
    )


def _parse_file_ids(value: str | None) -> set[int] | None:
    """The ids in a comma-separated list, or a 400 if it isn't one."""
    if not value:
        return None
    try:
        return set(parse_comma_separated_ids(value, "file ID"))
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message
        ) from exc


def _parse_categories(value: str | None) -> list[RomFileCategory] | None:
    """The sorted categories in a comma-separated list, or a 400 if one is unknown."""
    if not value:
        return None
    names = {name.strip() for name in value.split(",") if name.strip()}
    if unknown := names - set(RomFileCategory):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown file category: {', '.join(sorted(unknown))}. "
            f"Must be one of: {', '.join(RomFileCategory)}.",
        )
    return [RomFileCategory(name) for name in sorted(names)]


def _select_content_files(
    rom: Rom,
    file_ids: str | None,
    include_categories: str | None,
    exclude_categories: str | None,
) -> list[RomFile]:
    """The rom's files that match every given filter, or a 404 if none do."""
    files = select_files(
        rom.files,
        ids=_parse_file_ids(file_ids),
        include=_parse_categories(include_categories),
        exclude=_parse_categories(exclude_categories),
    )
    if not files:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No files found for ROM {rom.id}",
        )
    return files


@protected_route(
    router.head,
    "/{id}/content/{file_name}",
    [] if DISABLE_DOWNLOAD_ENDPOINT_AUTH else [Scope.ROMS_READ],
    responses=CONTENT_RESPONSES,
)
async def head_rom_content(
    request: Request,
    id: RomIdPath,
    file_name: Annotated[str, PathVar(description="File name to download")],
    file_ids: Annotated[
        str | None,
        Query(
            description="Comma-separated list of file ids to download for multi-part roms."
        ),
    ] = None,
    include_categories: IncludeCategoriesQuery = None,
    exclude_categories: ExcludeCategoriesQuery = None,
    formats: FormatQuery = None,
) -> Response:
    """Retrieve head information for a rom file download."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    files = _select_content_files(rom, file_ids, include_categories, exclude_categories)

    # Report what a GET would serve, but never start a conversion.
    if negotiated := await _negotiate_format(request, rom, files, formats, start=False):
        return negotiated

    # Serve the file directly in development mode for emulatorjs
    if DEV_MODE:
        if len(files) == 1:
            file = files[0]
            rom_path = f"{LIBRARY_BASE_PATH}/{file.full_path}"
            if not await Path(rom_path).is_file():
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"File {file.file_name} not found on disk for ROM {id}",
                )
            return FileResponse(
                path=rom_path,
                filename=file.file_name,
                headers={
                    "Content-Disposition": content_disposition(file.file_name),
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(file.file_size_bytes),
                },
            )

        return Response(
            headers={
                "Content-Type": "application/zip",
                "Content-Disposition": content_disposition(f"{file_name}.zip"),
            },
        )

    # Otherwise proxy through nginx
    if len(files) == 1:
        return FileRedirectResponse(
            download_path=Path(f"/library/{files[0].full_path}"),
        )

    hidden_folder = safe_str_to_bool(request.query_params.get("hidden_folder", ""))
    entries = [ZipFileEntry.from_rom_file(f, hidden_folder) for f in files]
    namespace = str(rom.id)
    cache_key = get_cache_key(namespace, entries, hidden_folder)
    cached = get_cached_zip(namespace, cache_key)
    if cached:
        return Response(
            headers={
                "Content-Type": "application/zip",
                "Content-Length": str(cached.stat.st_size),
                "Accept-Ranges": "bytes",
                "Content-Disposition": content_disposition(f"{file_name}.zip"),
            },
        )

    return Response(
        media_type="application/zip",
        headers={
            "Content-Disposition": content_disposition(f"{file_name}.zip"),
        },
    )


@protected_route(
    router.get,
    "/{id}/content/{file_name}",
    [] if DISABLE_DOWNLOAD_ENDPOINT_AUTH else [Scope.ROMS_READ],
    responses=CONTENT_RESPONSES,
)
async def get_rom_content(
    request: Request,
    id: RomIdPath,
    file_name: Annotated[str, PathVar(description="Zip file output name")],
    file_ids: Annotated[
        str | None,
        Query(
            description="Comma-separated list of file ids to download for multi-part roms."
        ),
    ] = None,
    include_categories: IncludeCategoriesQuery = None,
    exclude_categories: ExcludeCategoriesQuery = None,
    purpose: Annotated[
        Literal["download", "play"],
        Query(
            description="`play` when a player fetches the rom to run it, which is "
            "recorded as a player load rather than a download."
        ),
    ] = "download",
    formats: FormatQuery = None,
) -> Response:
    """Download a rom.

    This endpoint serves the content of the requested rom, as:
    - A single file for single file roms.
    - A zipped file for multi-part roms, including a .m3u file if applicable.
    """

    current_username = (
        request.user.username if request.user.is_authenticated else "unknown"
    )
    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    if not rom.has_file_on_disk:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"ROM {id} has no file to download",
        )

    # https://muos.dev/help/addcontent#what-about-multi-disc-content
    hidden_folder = safe_str_to_bool(request.query_params.get("hidden_folder", ""))

    files = _select_content_files(rom, file_ids, include_categories, exclude_categories)

    log.info(
        f"User {hl(current_username, color=BLUE)} is downloading {hl(rom.fs_name)}"
    )

    filters = (file_ids, include_categories, exclude_categories)

    def served(response: Response) -> Response:
        # Recorded once there's a response, so a fetch that failed isn't logged.
        # The marker is the client's word, so a player's fetch is still recorded.
        record_download(
            request,
            AuditTarget.of_rom(rom),
            f"rom:{purpose}:{rom.id}:{':'.join(value or '' for value in filters)}",
            {
                "file_name": (
                    files[0].file_name if len(files) == 1 else f"{file_name}.zip"
                ),
                "file_ids": [f.id for f in files] if any(filters) else None,
                "include_categories": _parse_categories(include_categories),
                "exclude_categories": _parse_categories(exclude_categories),
                "size_bytes": sum(f.file_size_bytes for f in files),
            },
            action=(
                AuditAction.ROM_PLAYER_LOAD
                if purpose == "play"
                else AuditAction.ROM_DOWNLOAD
            ),
        )
        return response

    if negotiated := await _negotiate_format(request, rom, files, formats, start=True):
        return (
            served(negotiated)
            if negotiated.status_code == status.HTTP_200_OK
            else negotiated
        )

    m3u_content = (
        generate_m3u_content(files, hidden_folder)
        if needs_generated_playlist(files)
        else None
    )

    # Serve the file directly in development mode for emulatorjs
    if DEV_MODE:
        if len(files) == 1:
            file = files[0]
            rom_path = f"{LIBRARY_BASE_PATH}/{file.full_path}"
            if not await Path(rom_path).is_file():
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"File {file.file_name} not found on disk for ROM {id}",
                )
            return served(
                FileResponse(
                    path=rom_path,
                    filename=file.file_name,
                    headers={
                        "Content-Disposition": content_disposition(file.file_name),
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(file.file_size_bytes),
                    },
                )
            )

        async def build_zip_in_memory() -> bytes:
            # Initialize in-memory buffer
            zip_buffer = BytesIO()
            now = datetime.now()

            with ZipFile(zip_buffer, "w") as zip_file:
                # Add content files
                for file in files:
                    file_path = f"{LIBRARY_BASE_PATH}/{file.full_path}"
                    try:
                        # Read entire file into memory
                        async with await open_file(file_path, "rb") as f:
                            content = await f.read()

                        # Create ZIP info with compression
                        zip_info = ZipInfo(
                            filename=file.file_name_for_download(hidden_folder),
                            date_time=now.timetuple()[:6],
                        )
                        zip_info.external_attr = S_IFREG | 0o600
                        zip_info.compress_type = (
                            ZIP_DEFLATED if file.file_size_bytes > 0 else ZIP_STORED
                        )

                        # Write file to ZIP
                        zip_file.writestr(zip_info, content)

                    except FileNotFoundError:
                        log.error(f"File {hl(file_path)} not found!")
                        raise

                if m3u_content is not None:
                    m3u_filename = f"{rom.fs_name}.m3u"
                    m3u_info = ZipInfo(
                        filename=m3u_filename, date_time=now.timetuple()[:6]
                    )
                    m3u_info.external_attr = S_IFREG | 0o600
                    m3u_info.compress_type = ZIP_STORED
                    zip_file.writestr(m3u_info, m3u_content)

            # Get the completed ZIP file bytes
            zip_buffer.seek(0)
            return zip_buffer.getvalue()

        zip_data = await build_zip_in_memory()

        # Streams the zip file to the client
        return served(
            Response(
                content=zip_data,
                media_type="application/zip",
                headers={
                    "Content-Disposition": content_disposition(f"{file_name}.zip"),
                },
            )
        )

    # Otherwise proxy through nginx
    if len(files) == 1:
        return served(
            FileRedirectResponse(
                download_path=Path(f"/library/{files[0].full_path}"),
            )
        )

    # Multi-file path: serve cached ZIP for Range requests (resumable),
    # fall through to mod_zip streaming for non-Range requests.
    range_header = request.headers.get("range")
    if range_header:
        redirect_path = await resolve_cached_zip(
            str(rom.id),
            [ZipFileEntry.from_rom_file(f, hidden_folder) for f in files],
            hidden_folder=hidden_folder,
            m3u_content=m3u_content,
            m3u_filename=None if m3u_content is None else f"{file_name}.m3u",
            log_label=f"ROM {rom.id}",
        )
        if redirect_path:
            return served(
                FileRedirectResponse(
                    download_path=redirect_path,
                    filename=f"{file_name}.zip",
                )
            )

    content_lines = [
        ZipContentLine(
            crc32=None,  # The CRC hash stored for compressed files is for the uncompressed content
            size_bytes=f.file_size_bytes,
            encoded_location=quote(f"/library/{f.full_path}"),
            filename=f.file_name_for_download(hidden_folder),
        )
        for f in files
    ]

    if m3u_content is not None:
        m3u_base64_content = b64encode(m3u_content).decode()
        m3u_line = ZipContentLine(
            crc32=crc32_to_hex(binascii.crc32(m3u_content)),
            size_bytes=len(m3u_content),
            encoded_location=f"/decode?value={m3u_base64_content}",
            filename=f"{file_name}.m3u",
        )
        content_lines.append(m3u_line)

    return served(
        ZipResponse(
            content_lines=content_lines,
            filename=f"{file_name}.zip",
        )
    )


class PhysicalRomCreateForm(BaseModel):
    platform_id: int = Field(..., ge=1)
    """Platform the game belongs to."""
    name: str | None = Field(default=None, max_length=ROM_NAME_MAX_LENGTH)
    """Game name to match metadata against."""
    upc: str | None = Field(default=None, max_length=UPC_MAX_LENGTH)
    """UPC/EAN/barcode of the physical copy."""
    metadata_sources: ValueList[str] | None = None
    """Metadata providers to match against; defaults to all enabled."""


@protected_route(
    router.post,
    "/physical",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "No name is given and the UPC does not match a game title."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No platform the caller can see has this ID."
        },
        status.HTTP_409_CONFLICT: {
            "description": "A game with this name has already been added to the platform."
        },
    },
)
async def create_physical_rom(
    request: Request,
    form_data: Annotated[PhysicalRomCreateForm, Body()],
) -> DetailedRomSchema:
    """Manually add a physical game and auto-link its metadata (a single quick scan)."""
    # A platform hidden from the caller must not accept writes.
    platform = visible_platform_or_404(
        request,
        db_platform_handler.get_platform(form_data.platform_id),
        f"Platform with id {form_data.platform_id} not found",
    )

    match_name = (form_data.name or "").strip()
    if not match_name and form_data.upc:
        match_name = (await meta_upc_handler.resolve_upc_to_title(form_data.upc)) or ""
        if not match_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Could not resolve the provided UPC to a game title",
            )

    if not match_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A name or a resolvable UPC is required",
        )

    fs_name = build_physical_fs_name(match_name)
    fs_path = build_physical_fs_path(platform)

    try:
        rom = db_rom_handler.add_rom(
            Rom(
                platform_id=platform.id,
                fs_name=fs_name,
                fs_path=fs_path,
                fs_size_bytes=0,
                name=match_name,
                is_physical=True,
                upc=form_data.upc,
                url_cover="",
                url_manual="",
                url_screenshots=[],
            )
        )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{match_name!r} has already been added to this platform",
        ) from exc

    metadata_sources = form_data.metadata_sources or [s.value for s in MetadataSource]

    # The row above is already committed, but the caller sees one create. A
    # failure part-way has to take it back out: the unique index would otherwise
    # answer the retry with a 409 pointing at a metadata-less row the user never
    # asked to keep.
    resources_path = rom.fs_resources_path
    try:
        scanned_rom = await scan_rom(
            scan_type=ScanType.QUICK,
            platform=platform,
            rom=rom,
            fs_rom=build_hashless_fs_rom(fs_name, fs_path, flat=True),
            metadata_sources=metadata_sources,
            newly_added=True,
        )

        added_rom = db_rom_handler.add_rom(scanned_rom)

        await download_rom_resources(
            added_rom=added_rom,
            previous_url_cover=rom.url_cover,
            previous_url_manual=rom.url_manual,
            previous_url_screenshots=rom.url_screenshots,
            metadata_sources=metadata_sources,
        )
        db_snapshot_handler.link_channels_to_physical_rom(added_rom)
    except Exception:
        db_rom_handler.delete_rom(rom.id)
        try:
            await fs_resource_handler.remove_directory(resources_path)
        except FileNotFoundError:
            pass
        raise

    db_rom_handler.invalidate_filter_values_cache()
    refresh_affected_smart_collections([added_rom.id])
    record(
        AuditAction.ROM_CREATE,
        request,
        AuditTarget.of_rom(added_rom),
        {"physical": True},
    )

    return DetailedRomSchema.from_orm_with_request(added_rom, request)


# Ids the form takes as text; the scene archives also accept a production URL.
_STRING_MATCH_ID_FIELDS: Final = frozenset(
    {"flashpoint_id", "libretro_id", "arcadedb_id", "ifdb_id"}
)
_SCENE_MATCH_ID_FIELDS: Final = frozenset({"demozoo_id", "pouet_id", "csdb_id"})
# The providers whose raw metadata the edit form can overwrite.
_RAW_METADATA_FORM_KEYS: Final = tuple(
    f
    for f in RomUpdateForm.model_fields
    if f.startswith("raw_") and f != "raw_manual_metadata"
)
_MEDIA_RAW_METADATA_FORM_KEYS: Final = frozenset(
    f"raw_{column}" for column, *_ in MEDIA_PROVIDERS
)


def _parse_match_id(field: str, value: str | None) -> int | str | None:
    if field in _STRING_MATCH_ID_FIELDS:
        return (value or "").strip() or None
    if field in _SCENE_MATCH_ID_FIELDS:
        parsed = scene_id_or_none(value, field.removesuffix("_id"))
    else:
        parsed = int_or_none(value)
    # No provider issues a zero or negative id, so one clears the match.
    return parsed if parsed is not None and parsed > 0 else None


async def _refetch_launchbox(rom: Rom, launchbox_id: Any) -> Mapping[str, object]:
    launchbox_rom = await meta_launchbox_handler.get_rom_by_id(
        launchbox_id, fs_name=rom.fs_name, platform_slug=rom.platform_slug
    )
    metadata = launchbox_rom.get("launchbox_metadata")
    if launchbox_rom.get("launchbox_id") and metadata:
        record_launchbox_media_paths(rom, metadata)
    return launchbox_rom


async def _refetch_ss(rom: Rom, ss_id: Any) -> Mapping[str, object]:
    try:
        return await meta_ss_handler.get_rom_by_id(rom, ss_id)
    except ScreenScraperExhaustedError as exc:
        return exc.fallback


async def _refetch_sgdb(rom: Rom, sgdb_id: Any) -> Mapping[str, object]:
    # The match's cover is left out, since the edit posts the one the user picked.
    metadata = await meta_sgdb_handler.get_metadata(rom, sgdb_id)
    return {"sgdb_id": sgdb_id, "sgdb_metadata": metadata or {}}


@dataclass(frozen=True)
class _MatchRefetch:
    """How an edit that changes one provider's id pulls that provider's metadata."""

    source: MetadataSource
    fetch: Callable[[Rom, Any], Awaitable[Mapping[str, object]]]

    @property
    def id_field(self) -> str:
        return RESCAN_RULES[self.source].id_field

    @property
    def metadata_field(self) -> str | None:
        return RESCAN_RULES[self.source].metadata_field


# Applied in order, so a later provider's name, summary or cover wins.
_MATCH_REFETCHES: Final = (
    _MatchRefetch(
        MetadataSource.FLASHPOINT,
        lambda _rom, i: meta_flashpoint_handler.get_rom_by_id(i),
    ),
    _MatchRefetch(MetadataSource.LAUNCHBOX, _refetch_launchbox),
    _MatchRefetch(
        MetadataSource.RA,
        lambda rom, i: meta_ra_handler.get_rom_by_id(rom, ra_id=i, ra_hash=rom.ra_hash),
    ),
    _MatchRefetch(
        MetadataSource.MOBY, lambda _rom, i: meta_moby_handler.get_rom_by_id(i)
    ),
    _MatchRefetch(MetadataSource.SS, _refetch_ss),
    _MatchRefetch(MetadataSource.SGDB, _refetch_sgdb),
    _MatchRefetch(
        MetadataSource.STEAM, lambda _rom, i: meta_steam_handler.get_rom_by_id(i)
    ),
    _MatchRefetch(
        MetadataSource.GOG, lambda rom, i: meta_gog_handler.get_rom_by_id(rom, i)
    ),
    _MatchRefetch(
        MetadataSource.IGDB, lambda rom, i: meta_igdb_handler.get_rom_by_id(rom, i)
    ),
    _MatchRefetch(
        MetadataSource.DEMOZOO, lambda _rom, i: meta_demozoo_handler.get_rom_by_id(i)
    ),
    _MatchRefetch(
        MetadataSource.POUET, lambda _rom, i: meta_pouet_handler.get_rom_by_id(i)
    ),
    _MatchRefetch(
        MetadataSource.CSDB, lambda _rom, i: meta_csdb_handler.get_rom_by_id(i)
    ),
    _MatchRefetch(
        MetadataSource.HLTB, lambda _rom, i: meta_hltb_handler.get_rom_by_id(i)
    ),
    _MatchRefetch(
        MetadataSource.ARCADEDB,
        lambda _rom, i: meta_arcadedb_handler.get_rom_by_id(i),
    ),
    _MatchRefetch(
        MetadataSource.IFDB, lambda _rom, i: meta_ifdb_handler.get_rom_by_id(i)
    ),
)


def _match_changed(rom: Rom, cleaned_data: dict[str, Any], id_field: str) -> bool:
    """Whether the edit set, replaced or cleared this provider's id."""
    return (cleaned_data[id_field] or None) != (getattr(rom, id_field) or None)


async def _refetch_changed_matches(
    rom: Rom, cleaned_data: dict[str, Any]
) -> frozenset[str]:
    """Refetch each provider whose id the edit set or replaced, and drop the
    metadata of each provider whose id it cleared or whose refetch missed.

    Returns:
        The id fields that were refetched.
    """
    refetched: set[str] = set()
    for refetch in _MATCH_REFETCHES:
        if not _match_changed(rom, cleaned_data, refetch.id_field):
            continue
        new_id = cleaned_data[refetch.id_field]
        if new_id:
            fetched = usable_answer(refetch.source, await refetch.fetch(rom, new_id))
            if fetched.get(refetch.id_field):
                cleaned_data.update(fetched)
            elif refetch.metadata_field:
                # The typed id is kept, so the previous game's metadata must not
                # ride along; raw metadata sent with the same edit still stands.
                cleaned_data.setdefault(refetch.metadata_field, {})
            refetched.add(refetch.id_field)
        else:
            cleaned_data[refetch.id_field] = None
            if refetch.metadata_field:
                cleaned_data[refetch.metadata_field] = {}
    return frozenset(refetched)


def _rename_conflict(new_name: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Can't rename: {new_name} already exists",
    )


def _check_media_edit(
    rom: Rom,
    media_file: UploadFile | None,
    media_type: MetadataMediaType | None,
    remove_media: list[MetadataMediaType],
) -> None:
    """Refuse a media folder edit before any of the update is saved."""
    if other_kinds := {media_type, *remove_media} - {None, *MEDIA_FOLDER_TYPES}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"A media folder file can't be a {', '.join(sorted(str(k) for k in other_kinds))}.",
        )
    if rom.never_has_file:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The rom has no file in the library, so it has no media folder.",
        )
    if media_file is None:
        return
    if media_type is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A media_file requires a media_type.",
        )
    check_asset_upload_size(media_file, "The media file")
    if not accepts_upload(media_type, media_file.filename or ""):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"A {media_type.value} can't be {media_file.filename or 'a file without an extension'}.",
        )


async def _apply_media_edit(
    rom: Rom,
    media_file: UploadFile | None,
    media_type: MetadataMediaType | None,
    remove_media: list[MetadataMediaType],
) -> None:
    for removed in dict.fromkeys(remove_media):
        if removed == media_type and media_file is not None:
            continue
        await remove_override(rom.platform, rom, removed)
    if media_file is not None and media_type is not None:
        await store_override(
            rom.platform, rom, media_type, media_file.file, media_file.filename or ""
        )


@protected_route(
    router.put,
    "/{id}",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The new file name is not valid, a cover, manual or screenshot URL is not accepted, the artwork is not a supported image, or a media folder edit names a kind of artwork the media folders don't hold, a rom with no file, or a file that doesn't suit its kind."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
        status.HTTP_409_CONFLICT: {
            "description": "A file or folder with the new file name already exists."
        },
        status.HTTP_413_CONTENT_TOO_LARGE: {
            "description": "The media file is larger than the server allows."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The file could not be renamed on disk, or the update could not be saved."
        },
    },
)
async def update_rom(
    request: Request,
    id: RomIdPath,
    form_data: Annotated[RomUpdateForm, Depends(parse_rom_update_form)],
    artwork: Annotated[
        UploadFile | None,
        File(description="Custom artwork to set as cover."),
    ] = None,
    remove_cover: Annotated[
        bool,
        Query(description="Whether to remove the cover image for this rom."),
    ] = False,
    media_file: Annotated[
        UploadFile | None,
        File(
            description="An image, or a video for `video`, to put in the rom's platform media folder as its `media_type` artwork, ahead of every metadata provider's."
        ),
    ] = None,
    media_type: Annotated[
        MetadataMediaType | None,
        Query(
            description="The kind of artwork `media_file` is. Screenshots, manuals and `video_normalized` are refused: screenshots and manuals have uploads of their own."
        ),
    ] = None,
    remove_media: Annotated[
        QueryValues[MetadataMediaType],
        Query(
            description="The kinds of artwork whose files to delete from the rom's platform media folder, so the metadata providers' show again. The kinds `media_type` refuses are refused here too."
        ),
    ] = None,
    unmatch_metadata: Annotated[
        bool,
        Query(description="Whether to remove the metadata matches for this game."),
    ] = False,
    match_requested: Annotated[
        bool,
        Query(
            alias="rematch",
            description="Whether the edit is a match to a provider entry, even the current one. A match keeps the stored value of each locked field and locks nothing.",
        ),
    ] = False,
) -> DetailedRomSchema:
    """Update a rom."""
    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)
    edits_media = media_file is not None or bool(remove_media)
    if edits_media:
        _check_media_edit(rom, media_file, media_type, remove_media or [])

    if unmatch_metadata:
        unmatched = {f: getattr(rom, f) for f in UNMATCH_ID_FIELDS if getattr(rom, f)}
        unmatch_target = AuditTarget.of_rom(rom)
        db_rom_handler.update_rom(
            id,
            {
                **dict.fromkeys(UNMATCH_ID_FIELDS),
                "name": rom.fs_name,
                "name_sort_key": compute_name_sort_key(rom.fs_name),
                "name_sort_key_custom": False,
                "summary": "",
                "url_screenshots": [],
                "path_screenshots": [],
                "path_cover_s": "",
                "path_cover_l": "",
                "url_cover": "",
                "url_manual": "",
                # A scan reads a manual left with no url as an upload and keeps it.
                "path_manual": (
                    ""
                    if rom.url_manual and not rom.is_field_locked("url_manual")
                    else rom.path_manual
                ),
                "slug": "",
                **{c: {} for c in PROVIDER_METADATA_COLUMNS},
                "revision": None,
                "version": None,
            }
            | {
                column: getattr(rom, column)
                for field in rom.locked_fields or []
                if field in _LOCKED_COLUMNS
                for column in _LOCKED_COLUMNS[LockableField(field)]
            },
        )

        # A file left at a provider's path would pass for the next match's media.
        await refresh_provider_media(
            rom, {column: {} for column, *_ in MEDIA_PROVIDERS}
        )

        refreshed = db_rom_handler.get_rom(id)
        if not refreshed:
            raise RomNotFoundInDatabaseException(id)
        if refreshed.min_age != rom.min_age:
            fire_and_forget(close_unplayable_games([id]))
        rom = refreshed

        db_rom_handler.invalidate_filter_values_cache()
        refresh_affected_smart_collections([id])
        record(
            AuditAction.ROM_UNMATCH,
            request,
            unmatch_target,
            {"providers": unmatched},
        )
        return DetailedRomSchema.from_orm_with_request(rom, request)

    # Rejected before any provider fetch or download, which a refused name would waste.
    try:
        new_fs_name = sanitize_filename(str(form_data.fs_name or rom.fs_name))
        if new_fs_name != rom.fs_name:
            check_filename_length(new_fs_name)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid file name: {exc}",
        ) from exc
    if new_fs_name != rom.fs_name:
        try:
            assert_name_free(rom, new_fs_name)
        except RomAlreadyExistsException as exc:
            raise _rename_conflict(new_fs_name) from exc
    await check_media_url("url_cover", form_data.url_cover, rom.url_cover)
    await check_media_url("url_manual", form_data.url_manual, rom.url_manual)
    to_lock = parse_lock_change(form_data, "lock_fields")
    to_unlock = parse_lock_change(form_data, "unlock_fields")

    provided_fields = form_data.model_fields_set
    cleaned_data: dict[str, Any] = {
        field: (
            _parse_match_id(field, getattr(form_data, field))
            if field in provided_fields
            else getattr(rom, field)
        )
        for field in MATCH_ID_FIELDS
    }
    held = (set(rom.locked_fields or []) | to_lock) - to_unlock
    # A match posts the provider's values, which locked fields reject as they
    # do during a scan.
    rematch = match_requested or any(
        _match_changed(rom, cleaned_data, f) for f in MATCH_ID_FIELDS
    )
    form_fields = provided_fields - held if rematch else provided_fields

    for form_key in _RAW_METADATA_FORM_KEYS:
        raw_metadata = parse_raw_metadata(form_data, form_key)
        provider = form_key.removeprefix("raw_").removesuffix("_metadata")
        if cleaned_data[f"{provider}_id"] and raw_metadata is not None:
            if form_key in _MEDIA_RAW_METADATA_FORM_KEYS:
                confine_provider_media(
                    raw_metadata, getattr(rom, f"{provider}_metadata"), rom, form_key
                )
            # The rom's responses validate the stored blob, so it has to fit them.
            try:
                PROVIDER_METADATA_ADAPTERS[f"{provider}_metadata"].validate_python(
                    raw_metadata
                )
            except PydanticValidationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Invalid {form_key}: {exc}",
                ) from exc
            stored = getattr(rom, f"{provider}_metadata")
            # The scan's claims are hidden from the editor, so they outlive an edit
            # for as long as the match stands.
            if (
                cleaned_data[f"{provider}_id"] == getattr(rom, f"{provider}_id")
                and isinstance(stored, dict)
                and SCAN_CLAIMS_KEY in stored
            ):
                raw_metadata = {
                    **raw_metadata,
                    SCAN_CLAIMS_KEY: stored[SCAN_CLAIMS_KEY],
                }
            cleaned_data[f"{provider}_metadata"] = raw_metadata
    raw_manual_metadata = parse_raw_metadata(form_data, "raw_manual_metadata")
    if raw_manual_metadata is not None:
        try:
            manual: dict[str, Any] = dict(
                MANUAL_METADATA_ADAPTER.validate_python(raw_manual_metadata)
            )
            # Media folder overrides are set by uploads and scans, never by the editor.
            manual.pop(MEDIA_OVERRIDES_KEY, None)
            if media := (rom.manual_metadata or {}).get(MEDIA_OVERRIDES_KEY):
                manual[MEDIA_OVERRIDES_KEY] = media
            cleaned_data["manual_metadata"] = manual
        except PydanticValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid manual metadata: {exc}",
            ) from exc

    refetched = await _refetch_changed_matches(rom, cleaned_data)

    if "url_screenshots" in held:
        cleaned_data.pop("url_screenshots", None)
    url_screenshots = cleaned_data.get("url_screenshots", [])
    # Files are named by position, so a reorder is a change too.
    screenshots_changed = url_screenshots != (rom.url_screenshots or [])
    if url_screenshots:
        try:
            path_screenshots = await fs_resource_handler.get_rom_screenshots(
                rom=rom,
                overwrite=screenshots_changed,
                url_screenshots=[add_ss_auth_to_url(u) for u in url_screenshots],
            )
            cleaned_data.update(
                {"path_screenshots": path_screenshots, "url_screenshots": []}
            )
        except ValidationError as e:
            log.error(f"Invalid screenshot URL in update_rom: {str(e)}")
            raise HTTPException(status_code=400, detail=str(e)) from e

    # The form's value wins, then a held lock, then a refetched value, then the
    # stored one.
    def edited_value(field: str) -> Any:
        if field in form_fields:
            return getattr(form_data, field)
        if field in held:
            return getattr(rom, field)
        return cleaned_data.get(field) or getattr(rom, field)

    name_value = edited_value("name")
    cleaned_data.update({"name": name_value, "summary": edited_value("summary")})

    if "name_sort_key" in provided_fields:
        # The edit form always echoes the current key back, so only act when the
        # user actually changed it: a value is a custom override, an empty value
        # reverts to deriving from the (possibly new) name. When unchanged, leave
        # it out so update_rom re-derives only if the stored key isn't custom.
        submitted = (form_data.name_sort_key or "").strip()
        if submitted != (rom.name_sort_key or "").strip():
            cleaned_data["name_sort_key"] = (
                compute_name_sort_key(submitted, articles=())
                if submitted
                else compute_name_sort_key(name_value)
            )
            cleaned_data["name_sort_key_custom"] = bool(submitted)

    cleaned_data.update({"fs_name": new_fs_name})

    # Re-parse tags from the filename so region/language/revision/version/tags
    # stay in sync whenever the fs_name changes.
    if new_fs_name != rom.fs_name:
        parsed_tags = fs_rom_handler.parse_tags(new_fs_name)
        cleaned_data.update(
            {
                "regions": parsed_tags.regions,
                "languages": parsed_tags.languages,
                "tags": parsed_tags.other_tags,
                "revision": parsed_tags.revision,
                "version": parsed_tags.version,
            }
        )

    # An edit locks each field it changes and any uploaded cover.
    edited: set[str] = set()

    if remove_cover:
        cleaned_data.update(await fs_resource_handler.remove_cover(rom))
        cleaned_data.update({"url_cover": ""})
    else:
        if artwork is not None and artwork.filename is not None:
            file_ext = validate_image_upload(
                artwork, label="Artwork", allow_converted=True
            )
            artwork_content = BytesIO(await artwork.read())
            (
                path_cover_l,
                path_cover_s,
            ) = await fs_resource_handler.store_artwork(rom, artwork_content, file_ext)

            cleaned_data.update(
                {
                    "url_cover": "",
                    "path_cover_s": path_cover_s,
                    "path_cover_l": path_cover_l,
                }
            )
            edited.add(LockableField.COVER)
        else:
            url_cover = edited_value("url_cover")
            try:
                path_cover_s, path_cover_l = await fs_resource_handler.get_cover(
                    entity=rom,
                    overwrite=url_cover != rom.url_cover,
                    url_cover=add_ss_auth_to_url(url_cover),
                )
                cleaned_data.update(
                    {
                        "url_cover": url_cover,
                        "path_cover_s": path_cover_s,
                        "path_cover_l": path_cover_l,
                    }
                )
            except ValidationError as e:
                log.error(f"Invalid cover URL in update_rom: {str(e)}")
                raise HTTPException(status_code=400, detail=str(e)) from e

    url_manual = form_data.url_manual if "url_manual" in form_fields else rom.url_manual
    try:
        path_manual = await fs_resource_handler.get_manual(
            rom=rom,
            overwrite=url_manual != rom.url_manual,
            url_manual=add_ss_auth_to_url(url_manual),
        )
        cleaned_data.update(
            {
                "url_manual": url_manual,
                "path_manual": path_manual,
            }
        )
    except ValidationError as e:
        log.error(f"Invalid manual URL in update_rom: {str(e)}")
        raise HTTPException(status_code=400, detail=str(e)) from e

    if not rematch:
        edited |= {
            field
            for field in (LockableField.NAME, LockableField.SUMMARY)
            if field in form_fields
            and (cleaned_data[field] or "") != (getattr(rom, field) or "")
        }
        # The client posts the stored urls on every save, so only a changed one
        # is the user's own.
        edited |= {
            field
            for field in (LockableField.COVER, LockableField.MANUAL)
            if field in form_fields
            and cleaned_data[field]
            and cleaned_data[field] != getattr(rom, field)
        }
    locks = held | (edited - to_unlock)
    if remove_cover and LockableField.COVER not in to_lock:
        locks.discard(LockableField.COVER)
    cleaned_data["locked_fields"] = sorted(locks)

    if "ra_id" in refetched:
        await fs_resource_handler.store_ra_badges(
            cleaned_data.get("ra_metadata", {}).get("achievements", [])
        )
    if "steam_id" in refetched:
        await fs_resource_handler.store_steam_achievement_icons(
            rom, (cleaned_data.get("steam_metadata") or {}).get("achievements", [])
        )

    # A changed or cleared match changes which provider supplies shared media.
    rematched = False
    pending_media: dict[str, dict[str, Any] | None] = {}
    for column, source, _ in MEDIA_PROVIDERS:
        id_key = RESCAN_RULES[MetadataSource(source)].id_field
        # A gamelist match can't be edited.
        if id_key not in cleaned_data:
            continue
        if _match_changed(rom, cleaned_data, id_key):
            rematched = True
            pending_media[column] = cleaned_data.get(column)
        elif column in cleaned_data:
            pending_media[column] = cleaned_data[column]
    if rematched:
        cleaned_data.update(await refresh_provider_media(rom, pending_media))

    log.debug(
        f"Updating {hl(cleaned_data.get('name', ''), color=BLUE)} [{hl(cleaned_data.get('fs_name', ''))}] with data {cleaned_data}"
    )

    # The file moves first so a failed move leaves the row untouched.
    should_update_fs = new_fs_name != rom.fs_name
    if should_update_fs:
        try:
            await fs_rom_handler.rename_fs_rom(
                old_name=rom.fs_name,
                new_name=new_fs_name,
                fs_path=rom.fs_path,
            )
        except RomAlreadyExistsException as exc:
            log.error(exc)
            raise _rename_conflict(new_fs_name) from exc
        except (OSError, ValueError) as exc:
            log.error(f"Failed to rename ROM {id} on disk: {exc}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to rename ROM {id} on disk",
            ) from exc

    try:
        db_rom_handler.update_rom(id, cleaned_data)
    except IntegrityError as exc:
        log.error(f"Failed to update ROM {id}: {exc}")
        if should_update_fs:
            await fs_rom_handler.rename_fs_rom(
                old_name=new_fs_name, new_name=rom.fs_name, fs_path=rom.fs_path
            )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update ROM {id}",
        ) from exc

    if url_screenshots:
        await fs_resource_handler.remove_screenshots_past(rom, len(url_screenshots))

    if should_update_fs:
        for file in rom.files:
            moved = fs_rom_handler.moved_file_location(
                file, rom.fs_path, rom.fs_name, new_fs_name
            )
            if moved:
                db_rom_handler.update_rom_file(file.id, moved)

    # Refetch the rom from the database
    refreshed = db_rom_handler.get_rom(id)
    if not refreshed:
        raise RomNotFoundInDatabaseException(id)
    moves_media = should_update_fs and bool(refreshed.media_overrides)
    if moves_media:
        await rename_overrides(refreshed)
    if edits_media:
        # After any rename, so the files take the rom's new name.
        await _apply_media_edit(refreshed, media_file, media_type, remove_media or [])
    if moves_media or edits_media:
        refreshed = db_rom_handler.get_rom(id)
        if not refreshed:
            raise RomNotFoundInDatabaseException(id)
    if refreshed.min_age != rom.min_age:
        fire_and_forget(close_unplayable_games([id]))
    _record_rom_update(request, rom, refreshed, artwork=edits_media)
    rom = refreshed

    if meta_playmatch_handler.is_manual_match(form_data.model_fields_set):
        fire_and_forget(meta_playmatch_handler.submit_manual_match_suggestion(rom))

    db_rom_handler.invalidate_filter_values_cache()
    refresh_affected_smart_collections([id])
    return DetailedRomSchema.from_orm_with_request(rom, request)


@protected_route(
    router.post,
    "/{id}/convert-to-folder",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
        status.HTTP_409_CONFLICT: {
            "description": "A folder with the new name already exists, or an `.m3u` beside the file lists it."
        },
    },
)
async def convert_rom_to_folder(
    request: Request,
    id: RomIdPath,
) -> DetailedRomSchema:
    """Promote a single-file ROM to a folder ROM in place.

    Keeps the same id and all relations; no rescan. A no-op (clean success) if
    the ROM is already folder-based.
    """
    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    try:
        rom = await promote_single_file_to_folder(rom)
    except (RomAlreadyExistsException, RomListedByPlaylistException) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    return DetailedRomSchema.from_orm_with_request(rom, request)


@protected_route(
    router.post,
    "/delete",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not allowed to delete roms."
        },
    },
)
async def delete_roms(
    request: Request,
    roms: Annotated[
        BulkIds,
        Body(
            description="List of rom ids to delete from database.",
            embed=True,
        ),
    ],
    delete_from_fs: Annotated[
        BulkIds,
        Body(
            description="List of rom ids to delete from filesystem.",
            default_factory=list,
            embed=True,
        ),
    ],
) -> BulkOperationResponse:
    """Delete roms."""

    perms = get_permissions(request)
    assert_can(perms, PermEntity.ROMS, PermAction.DELETE)

    deleted_ids: list[int] = []
    failed_ids = []
    errors = []
    actor = AuditActor.from_request(request)
    audit_drafts: list[AuditDraft] = []

    targets = await asyncio.to_thread(db_rom_handler.get_rom_deletion_targets, roms)
    ids_on_disk = set(delete_from_fs)

    for id in roms:
        rom = targets.get(id)

        # Hidden roms are masked as not-found rather than reported deletable.
        if not rom or not perms.can_see_rom(rom):
            failed_ids.append(id)
            errors.append(f"ROM with ID {id} not found")
            continue

        removed = False
        try:
            if id in ids_on_disk:
                log.info(f"Deleting {hl(rom.fs_name)} from filesystem")
                try:
                    rom_path = f"{rom.fs_path}/{rom.fs_name}"
                    full_path = fs_rom_handler.validate_path(rom_path)
                    if full_path.is_dir():
                        await fs_rom_handler.remove_directory(rom_path)
                        removed = True
                    else:
                        await fs_rom_handler.remove_file(rom_path)
                        removed = True
                        # Clean up empty parent directory if it becomes empty
                        parent = full_path.parent
                        if (
                            parent != fs_rom_handler.base_path
                            and parent.is_dir()
                            and not any(parent.iterdir())
                        ):
                            try:
                                await fs_rom_handler.remove_directory(
                                    str(parent.relative_to(fs_rom_handler.base_path))
                                )
                            except OSError as dir_err:
                                log.warning(
                                    f"Couldn't clean up empty parent directory for {hl(rom.fs_name)}: {dir_err}"
                                )
                except FileNotFoundError:
                    log.warning(
                        f"Rom file {hl(rom.fs_name)} not found for platform {hl(rom.platform_display_name, color=BLUE)}[{hl(rom.platform_slug)}], deleting database entry only"
                    )

            log.info(
                f"Deleting {hl(str(rom.name or 'ROM'), color=BLUE)} [{hl(rom.fs_name)}] from database"
            )
            await asyncio.to_thread(db_rom_handler.delete_rom, id)
            # Recorded as soon as the row is gone, whatever becomes of its resources.
            audit_drafts.append(
                AuditDraft(
                    AuditAction.ROM_DELETE,
                    actor,
                    AuditTarget.of_rom(rom),
                    {
                        "deleted_from_fs": removed,
                        "platform": rom.platform_display_name,
                    },
                )
            )

            try:
                await fs_resource_handler.remove_directory(rom.fs_resources_path)
            except FileNotFoundError:
                log.warning(
                    f"Couldn't find resources to delete for {hl(str(rom.name or 'ROM'), color=BLUE)}"
                )

            deleted_ids.append(id)
        except Exception as e:
            log.error(f"Failed to delete ROM {id}: {e}", exc_info=True)
            failed_ids.append(id)
            errors.append(f"Failed to delete ROM {id}")

    await asyncio.to_thread(record_many, audit_drafts)
    if deleted_ids:
        # Deleted ROMs would otherwise linger in the cached smart collection
        # membership until the next scan.
        await asyncio.to_thread(refresh_affected_smart_collections, deleted_ids)

    return {
        "successful_items": len(deleted_ids),
        "failed_ids": failed_ids,
        "errors": errors,
    }


class RomLocksScope(BaseModel):
    rom_ids: BulkIds | None = None
    """The roms covered. With neither this nor `platform_id`, every rom in the library is covered."""
    platform_id: int | None = None
    """The platform whose roms are covered."""


class RomLocksUpdate(RomLocksScope):
    fields: ValueList[LockableField] = Field(min_length=1)
    """The fields to lock or unlock."""
    locked: bool
    """True locks the fields, false unlocks them."""


class RomLocksSummary(BaseModel):
    total: int
    """The number of roms covered."""
    locked: dict[LockableField, int]
    """The number of covered roms that lock each field."""


def _locks_platform(request: Request, platform_id: int | None) -> Platform | None:
    """The platform a bulk lock request names, or a 404 when the caller cannot see it."""
    if platform_id is None:
        return None
    return visible_platform_or_404(
        request, db_platform_handler.get_platform(platform_id), platform_id
    )


_LOCKS_PLATFORM_NOT_FOUND: Final[dict[int | str, dict[str, Any]]] = {
    status.HTTP_404_NOT_FOUND: {
        "description": "No platform the caller can see has `platform_id`."
    },
}


@protected_route(
    router.post,
    "/locks/summary",
    [Scope.ROMS_READ],
    responses=_LOCKS_PLATFORM_NOT_FOUND,
)
def summarize_rom_locks(request: Request, body: RomLocksScope) -> RomLocksSummary:
    """Count how many of the listed roms, a platform's roms, or the whole library lock each field."""
    _locks_platform(request, body.platform_id)
    total, counts = db_rom_handler.count_locked_fields(
        visibility=get_rom_visibility_filter(request),
        rom_ids=body.rom_ids,
        platform_id=body.platform_id,
    )
    return RomLocksSummary(
        total=total, locked={field: counts[field] for field in LockableField}
    )


@protected_route(
    router.post,
    "/locks",
    [Scope.ROMS_WRITE],
    responses=_LOCKS_PLATFORM_NOT_FOUND,
)
def update_rom_locks(request: Request, body: RomLocksUpdate) -> BulkOperationResponse:
    """Lock or unlock fields on the listed roms, a platform's roms, or the whole library.

    A locked field keeps its value through scans and rematches.
    """
    platform = _locks_platform(request, body.platform_id)
    covered = db_rom_handler.set_locked_fields(
        body.fields,
        body.locked,
        visibility=get_rom_visibility_filter(request),
        rom_ids=body.rom_ids,
        platform_id=body.platform_id,
    )
    if covered:
        record(
            AuditAction.ROM_LOCK,
            request,
            AuditTarget.of_platform(platform) if platform else None,
            {
                "count": len(covered),
                "locked": body.locked,
                "fields": sorted(set(body.fields)),
            },
        )
    # A hidden rom is reported like a missing one.
    failed_ids = sorted(set(body.rom_ids or []) - set(covered))
    return {
        "successful_items": len(covered),
        "failed_ids": failed_ids,
        "errors": [f"ROM with ID {id} not found" for id in failed_ids],
    }


@protected_route(
    router.put,
    "/{id}/props",
    [Scope.ROMS_USER_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The request sets both `update_last_played` and `remove_last_played`."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
async def update_rom_user(
    request: Request,
    id: RomIdPath,
    data: Annotated[RomUserData, Body()],
    update_last_played: Annotated[
        bool, Query(description="Set last played timestamp to now.")
    ] = False,
    remove_last_played: Annotated[
        bool, Query(description="Clear the last played timestamp.")
    ] = False,
) -> RomUserSchema:
    """Update rom data associated to the current user."""
    visible_rom_or_404(request, db_rom_handler.get_rom_visibility(id), id)

    db_rom_user = db_rom_handler.get_rom_user(
        id, request.user.id
    ) or db_rom_handler.add_rom_user(id, request.user.id)

    if update_last_played and remove_last_played:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="update_last_played and remove_last_played are mutually exclusive.",
        )

    cleaned_data = data.model_dump(exclude_unset=True)

    if update_last_played:
        cleaned_data.update({"last_played": datetime.now(timezone.utc)})
    elif remove_last_played:
        cleaned_data.update({"last_played": None})

    rom_user = db_rom_handler.update_rom_user(db_rom_user.id, cleaned_data)

    if "hidden" in cleaned_data:
        db_rom_handler.invalidate_filter_values_cache()

    # The statuses filter reads all four of these, and `hidden` also drops the
    # ROM from every user-scoped query, so any of them can move membership.
    if STATUS_MEMBERSHIP_FIELDS & cleaned_data.keys():
        refresh_affected_smart_collections([id], membership_only=True)

    return RomUserSchema.model_validate(rom_user)


class RomIdentityData(BaseModel):
    """Binary identity a client extracted for a ROM that RomM cannot read itself."""

    title_id: str | None = Field(default=None, max_length=TITLE_ID_MAX_LENGTH)
    """The game's ID on its own platform, such as `0100ABCD12340000` or `SLUS-20152`."""
    save_target: str | None = Field(default=None, max_length=TITLE_ID_MAX_LENGTH)
    """On-disk name the emulator gives this game's saves."""
    save_target_layout: SaveTargetLayout | None = None
    """How to read `save_target` when locating saves on disk."""


@protected_route(
    router.put,
    "/{id}/identity",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
async def update_rom_identity(
    request: Request,
    id: RomIdPath,
    data: Annotated[RomIdentityData, Body()],
) -> DetailedRomSchema:
    """Store binary identity a client extracted from a ROM the scan cannot read."""
    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    cleaned_data = data.model_dump(exclude_unset=True)

    if cleaned_data.get("title_id"):
        # Normalizing rewrites the whole triple, so it is merged onto the stored
        # identity first rather than onto an otherwise-empty one.
        merged = replace(RomIdentity.from_rom(rom), **cleaned_data)
        cleaned_data = switch.normalize_identity(
            rom.platform_slug in SWITCH_PLATFORM_SLUGS, merged
        ).as_rom_attrs()

    updated_row = db_rom_handler.update_rom(id, cleaned_data)

    # The rom is already loaded with the relationships the schema reads.
    for key, value in cleaned_data.items():
        setattr(rom, key, value)
    rom.updated_at = updated_row.updated_at

    return DetailedRomSchema.from_orm_with_request(rom, request)
