import os
from datetime import datetime
from typing import Annotated

from fastapi import Body, File, HTTPException
from fastapi import Path as PathVar
from fastapi import Query, Request, UploadFile, status
from fastapi.responses import FileResponse

from decorators.auth import protected_route
from endpoints.responses.platform import PlatformSchema, UserIdentitySchema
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
from handler.database import (
    db_platform_handler,
    db_rom_handler,
    db_user_identity_handler,
)
from handler.filesystem import fs_asset_handler, fs_platform_handler
from handler.filesystem.assets_handler import build_asset_file_response
from handler.scan_handler import scan_platform
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from models.audit_event import AuditAction
from models.permission import PermAction, PermEntity
from models.platform import (
    CUSTOM_NAME_MAX_LENGTH,
    DESCRIPTION_MAX_LENGTH,
    Platform,
)
from models.user_identity import UserIdentity
from utils.platforms import get_filesystem_platforms, get_supported_platforms
from utils.router import APIRouter
from utils.uploads import check_asset_upload_size

router = APIRouter(
    prefix="/platforms",
    tags=["platforms"],
)


@protected_route(
    router.post,
    "",
    [Scope.PLATFORMS_WRITE],
    status_code=status.HTTP_201_CREATED,
)
async def add_platform(
    request: Request,
    fs_slug: Annotated[str, Body(description="Platform slug.", embed=True)],
) -> PlatformSchema:
    """Create a platform."""

    try:
        await fs_platform_handler.add_platform(fs_slug=fs_slug)
    except PlatformAlreadyExistsException:
        log.info(f"Detected platform: {hl(fs_slug)}")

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


PlatformIdPath = Annotated[int, PathVar(description="Platform id.", ge=1)]
IDENTITY_NOT_FOUND = (
    "No platform the caller can see has this ID, or the caller has no identity for it."
)


def _visible_platform(request: Request, id: int) -> Platform:
    return visible_platform_or_404(request, db_platform_handler.get_platform(id), id)


def _identity_or_404(request: Request, id: int) -> UserIdentity:
    _visible_platform(request, id)
    identity = db_user_identity_handler.get_identity(request.user.id, id)
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=IDENTITY_NOT_FOUND
        )
    return identity


@protected_route(
    router.put,
    "/{id}/identity",
    [Scope.ASSETS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The name of the uploaded file is not a valid file name."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No platform the caller can see has this ID."
        },
        status.HTTP_413_CONTENT_TOO_LARGE: {
            "description": "The payload is larger than the server allows for an asset."
        },
    },
)
async def upload_platform_identity(
    request: Request,
    id: PlatformIdPath,
    file: UploadFile = File(..., description="The identity payload."),  # noqa: B008
) -> UserIdentitySchema:
    """Upload the caller's identity payload for a platform, replacing any earlier one."""

    platform = _visible_platform(request, id)
    check_asset_upload_size(file, "Identity payload")
    try:
        file_name = fs_asset_handler._sanitize_filename(file.filename or "")
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid upload filename: {exc}",
        ) from exc

    folder, stored_name = fs_asset_handler.build_identity_file_path(
        request.user, platform.id
    )
    await fs_asset_handler.write_file(file=file, path=folder, filename=stored_name)
    stored_path = os.path.join(folder, stored_name)
    identity = db_user_identity_handler.upsert_identity(
        UserIdentity(
            user_id=request.user.id,
            platform_id=platform.id,
            file_name=file_name,
            file_size_bytes=await fs_asset_handler.get_file_size(stored_path),
            content_hash=await fs_asset_handler.compute_file_md5(stored_path),
        )
    )
    return UserIdentitySchema.model_validate(identity)


@protected_route(
    router.get,
    "/{id}/identity",
    [Scope.ASSETS_READ],
    responses={status.HTTP_404_NOT_FOUND: {"description": IDENTITY_NOT_FOUND}},
)
def get_platform_identity(request: Request, id: PlatformIdPath) -> UserIdentitySchema:
    """Retrieve the caller's identity payload details for a platform."""

    return UserIdentitySchema.model_validate(_identity_or_404(request, id))


@protected_route(
    router.get,
    "/{id}/identity/content",
    [Scope.ASSETS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No platform the caller can see has this ID, the caller has no identity for it, or its file is missing from the filesystem."
        }
    },
)
def get_platform_identity_content(request: Request, id: PlatformIdPath) -> FileResponse:
    """Download the caller's identity payload for a platform, under its uploaded name."""

    identity = _identity_or_404(request, id)
    folder, stored_name = fs_asset_handler.build_identity_file_path(request.user, id)
    payload = fs_asset_handler.validate_path(os.path.join(folder, stored_name))
    if not payload.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Identity payload is missing from the filesystem",
        )
    return build_asset_file_response(payload, identity.file_name)


@protected_route(
    router.delete,
    "/{id}/identity",
    [Scope.ASSETS_WRITE],
    responses={status.HTTP_404_NOT_FOUND: {"description": IDENTITY_NOT_FOUND}},
)
async def delete_platform_identity(request: Request, id: PlatformIdPath) -> None:
    """Delete the caller's identity payload for a platform."""

    _visible_platform(request, id)
    if not db_user_identity_handler.delete_identity(request.user.id, id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=IDENTITY_NOT_FOUND
        )
    folder, stored_name = fs_asset_handler.build_identity_file_path(request.user, id)
    try:
        await fs_asset_handler.remove_file(os.path.join(folder, stored_name))
    except FileNotFoundError:
        pass
