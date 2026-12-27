from datetime import datetime
from typing import Annotated, Final

from fastapi import Body, HTTPException
from fastapi import Path as PathVar
from fastapi import Query, Request, status

from decorators.auth import protected_route
from endpoints.responses.platform import PlatformSchema
from exceptions.endpoint_exceptions import PlatformNotFoundInDatabaseException
from exceptions.fs_exceptions import PlatformAlreadyExistsException
from handler.audit_handler import AuditTarget, changed_fields, record
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    assert_can,
    get_permissions,
    get_rom_visibility_filter,
    visible_platform_or_404,
)
from handler.database import db_platform_handler, db_rom_handler
from handler.filesystem import fs_platform_handler
from handler.redis_handler import redis_lock
from handler.scan_handler import scan_platform
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from models.audit_event import AuditAction
from models.permission import PermAction, PermEntity
from models.platform import (
    CUSTOM_NAME_MAX_LENGTH,
    DESCRIPTION_MAX_LENGTH,
)
from utils.platforms import get_filesystem_platforms, get_supported_platforms
from utils.router import APIRouter

router = APIRouter(
    prefix="/platforms",
    tags=["platforms"],
)

PLATFORM_CREATE_LOCK: Final = "romm:platform-create-lock"
# Long enough for another request to finish its metadata lookup.
PLATFORM_CREATE_LOCK_TIMEOUT_SECONDS: Final = 60


@protected_route(
    router.post,
    "",
    [Scope.PLATFORMS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The body does not name a single folder."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The folder's platform was deleted during the request."
        },
        status.HTTP_409_CONFLICT: {
            "description": "The folder is in use by a platform the caller cannot see."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Another platform is still being created."
        },
    },
)
async def add_platform(
    request: Request,
    fs_slug: Annotated[
        str, Body(description="The name of the platform's folder.", embed=True)
    ],
) -> PlatformSchema:
    """Create a platform, or return the one its folder already belongs to."""

    # Nothing in the database keeps two requests from adding one folder twice.
    try:
        async with redis_lock(
            PLATFORM_CREATE_LOCK, timeout_seconds=PLATFORM_CREATE_LOCK_TIMEOUT_SECONDS
        ):
            return await _get_or_create_platform(request, fs_slug)
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Another platform is still being created",
        ) from exc


async def _get_or_create_platform(request: Request, fs_slug: str) -> PlatformSchema:
    try:
        fs_slug = await fs_platform_handler.resolve_folder(fs_slug)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid platform folder: {exc}",
        ) from exc

    existing = db_platform_handler.get_platform_by_fs_slug(fs_slug)
    if existing:
        if not get_permissions(request).can_see_platform(existing.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This platform folder is already in use",
            )
        fs_slug = existing.fs_slug

    try:
        await fs_platform_handler.add_platform(fs_slug=fs_slug)
    except PlatformAlreadyExistsException:
        log.info(f"Detected platform: {hl(fs_slug)}")

    if existing:
        if existing.missing_from_fs:
            db_platform_handler.update_platform(existing.id, {"missing_from_fs": False})
        visible = db_platform_handler.get_platform(
            existing.id, visibility=get_rom_visibility_filter(request)
        )
        return PlatformSchema.model_validate(
            visible_platform_or_404(request, visible, existing.id)
        )

    scanned_platform = await scan_platform(fs_slug, [fs_slug])
    platform = db_platform_handler.add_platform(scanned_platform)
    record(
        AuditAction.PLATFORM_CREATE,
        request,
        AuditTarget.of_platform(platform),
        {"fs_slug": fs_slug},
    )
    return PlatformSchema.model_validate(platform)


@protected_route(router.get, "", [Scope.PLATFORMS_READ])
def get_platforms(
    request: Request,
    updated_after: Annotated[
        datetime | None,
        Query(
            description="Filter platforms updated after this datetime (ISO 8601 format with timezone information)."
        ),
    ] = None,
) -> list[PlatformSchema]:
    """Retrieve platforms."""

    return [
        PlatformSchema.model_validate(p)
        for p in db_platform_handler.get_platforms(
            updated_after=updated_after,
            visibility=get_rom_visibility_filter(request),
        )
    ]


@protected_route(router.get, "/identifiers", [Scope.PLATFORMS_READ])
def get_platform_identifiers(
    request: Request,
) -> list[int]:
    """Retrieve platform identifiers."""

    perms = get_permissions(request)
    return db_platform_handler.get_platform_ids(
        hidden_platform_ids=perms.hidden_platform_ids,
    )


@protected_route(router.get, "/supported", [Scope.PLATFORMS_READ])
def get_supported_platforms_endpoint(request: Request) -> list[PlatformSchema]:
    """Retrieve the list of supported platforms."""

    return get_supported_platforms(get_rom_visibility_filter(request))


@protected_route(router.get, "/filesystem", [Scope.PLATFORMS_READ])
async def get_filesystem_platforms_endpoint(request: Request) -> list[PlatformSchema]:
    """Retrieve platform folders on disk that have no database row yet."""

    return await get_filesystem_platforms()


@protected_route(
    router.get,
    "/{id}",
    [Scope.PLATFORMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No platform the caller can see has this ID."
        }
    },
)
def get_platform(
    request: Request,
    id: Annotated[int, PathVar(description="Platform id.", ge=1)],
) -> PlatformSchema:
    """Retrieve a platform by ID."""

    platform = db_platform_handler.get_platform(
        id, visibility=get_rom_visibility_filter(request)
    )
    platform = visible_platform_or_404(request, platform, id)
    return PlatformSchema.model_validate(platform)


@protected_route(
    router.put,
    "/{id}",
    [Scope.PLATFORMS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No platform the caller can see has this ID."
        }
    },
)
async def update_platform(
    request: Request,
    id: Annotated[int, PathVar(description="Platform id.", ge=1)],
    custom_name: Annotated[
        str | None,
        Body(
            embed=True,
            max_length=CUSTOM_NAME_MAX_LENGTH,
            description="Custom platform name.",
        ),
    ] = None,
    description: Annotated[
        str | None,
        Body(
            embed=True,
            max_length=DESCRIPTION_MAX_LENGTH,
            description="Custom platform description.",
        ),
    ] = None,
) -> PlatformSchema:
    """Update a platform."""

    platform_db = visible_platform_or_404(
        request, db_platform_handler.get_platform(id), id
    )

    submitted = {"custom_name": custom_name, "description": description}
    changed = changed_fields(
        platform_db, {k: v for k, v in submitted.items() if v is not None}, submitted
    )
    if custom_name is not None:
        platform_db.custom_name = custom_name
    if description is not None:
        platform_db.description = description
    platform_db = db_platform_handler.add_platform(platform_db)
    # The cached platform-sort groups hold display names.
    if "custom_name" in changed:
        db_rom_handler.invalidate_filter_values_cache()
    if changed:
        record(
            AuditAction.PLATFORM_EDIT,
            request,
            AuditTarget.of_platform(platform_db),
            {"changed": changed},
        )

    visibility = get_rom_visibility_filter(request)
    if not visibility.is_unrestricted:
        # Re-read for the caller's totals; the saved row carries everyone's.
        refreshed = db_platform_handler.get_platform(id, visibility=visibility)
        if not refreshed:
            raise PlatformNotFoundInDatabaseException(id)
        platform_db = refreshed
    return PlatformSchema.model_validate(platform_db)


@protected_route(
    router.delete,
    "/{id}",
    [Scope.PLATFORMS_WRITE],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not allowed to delete platforms."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No platform the caller can see has this ID."
        },
    },
)
async def delete_platform(
    request: Request,
    id: Annotated[int, PathVar(description="Platform id.", ge=1)],
) -> None:
    """Delete a platform by ID."""

    perms = get_permissions(request)
    platform = visible_platform_or_404(
        request, db_platform_handler.get_platform(id), id
    )
    assert_can(perms, PermEntity.PLATFORMS, PermAction.DELETE)

    log.info(
        f"Deleting {hl(platform.name, color=BLUE)} [{hl(platform.fs_slug)}] from database"
    )
    db_platform_handler.delete_platform(id)
    record(
        AuditAction.PLATFORM_DELETE,
        request,
        AuditTarget.of_platform(platform),
        {"fs_slug": platform.fs_slug},
    )
