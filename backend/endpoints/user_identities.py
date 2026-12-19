from typing import Annotated, Any

from fastapi import (
    File,
    HTTPException,
)
from fastapi import Path as PathVar
from fastapi import Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse

from decorators.auth import protected_route
from endpoints.responses.user_identity import UserIdentitySchema
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions, visible_platform_or_404
from handler.database import db_platform_handler, db_user_identity_handler
from handler.filesystem import fs_user_identity_handler
from handler.filesystem.assets_handler import check_upload_archive
from models.base import with_file_name_parts
from models.platform import Platform
from models.user import User
from models.user_identity import IDENTITY_NAME_MAX_LENGTH, UserIdentity
from utils.router import APIRouter
from utils.uploads import check_asset_upload_size

router = APIRouter(
    prefix="/user_identities",
    tags=["user_identities"],
)

IdentityIdPath = Annotated[int, PathVar(description="The user identity's ID.")]
IdentityFileNamePath = Annotated[
    str,
    PathVar(
        description="A filename to end the URL with; it does not rename the download."
    ),
]
IdentityFile = File(..., description="Identity payload to upload.")
IdentityFileUpdate = File(default=None, description="Replacement identity payload.")
IDENTITY_NOT_FOUND = "No identity with this ID belongs to the caller."


def _owned_identity_or_404(request: Request, id: int) -> UserIdentity:
    identity = db_user_identity_handler.get_user_identity(id)
    if identity is None or identity.user_id != request.user.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=IDENTITY_NOT_FOUND
        )
    visible_platform_or_404(request, identity.platform, IDENTITY_NOT_FOUND)
    return identity


def _payload_file_name(file: UploadFile) -> str:
    check_asset_upload_size(file, "Identity payload")
    check_upload_archive(file, "Identity payload")
    try:
        return fs_user_identity_handler._sanitize_filename(file.filename or "")
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid upload filename: {exc}",
        ) from exc


async def _write_payload(
    file: UploadFile, user: User, platform: Platform, file_name: str
) -> dict[str, Any]:
    file_path = fs_user_identity_handler.get_identity_fs_structure(user, platform)
    await fs_user_identity_handler.write_file(
        file=file, path=file_path, filename=file_name
    )
    hashes = await fs_user_identity_handler.calculate_file_hashes(file_path, file_name)
    file_size = await fs_user_identity_handler.get_file_size(f"{file_path}/{file_name}")
    return {
        "file_name": file_name,
        "file_path": file_path,
        "file_size_bytes": file_size,
        "content_hash": hashes["md5_hash"],
    }


async def _remove_old_payload(identity: UserIdentity, new_file_name: str) -> None:
    if identity.file_name == new_file_name:
        return
    try:
        await fs_user_identity_handler.remove_file(identity.full_path)
    except FileNotFoundError:
        pass


@protected_route(
    router.post,
    "",
    [Scope.USER_IDENTITIES_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The uploaded filename is invalid."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No platform visible to the caller has this ID."
        },
    },
)
async def add_user_identity(
    request: Request,
    platform_id: int,
    name: Annotated[str, Query(max_length=IDENTITY_NAME_MAX_LENGTH)] = "",
    format_version: Annotated[int | None, Query(ge=1)] = None,
    file: UploadFile = IdentityFile,
) -> UserIdentitySchema:
    """Upload or replace the caller's identity payload for a platform."""
    db_platform = visible_platform_or_404(
        request,
        db_platform_handler.get_platform(platform_id),
        f"Platform with ID {platform_id} not found",
    )
    file_name = _payload_file_name(file)
    async with fs_user_identity_handler.identity_lock(request.user, db_platform):
        existing = db_user_identity_handler.get_user_identity_by_owner_platform(
            request.user.id, db_platform.id
        )
        payload = await _write_payload(file, request.user, db_platform, file_name)

        if existing:
            updated = db_user_identity_handler.update_user_identity(
                existing.id,
                with_file_name_parts(
                    {
                        **payload,
                        "name": name or existing.name,
                        "format_version": format_version or existing.format_version,
                    }
                ),
            )
            await _remove_old_payload(existing, updated.file_name)
            return UserIdentitySchema.model_validate(updated)

        identity = db_user_identity_handler.add_user_identity(
            UserIdentity(
                user_id=request.user.id,
                platform_id=db_platform.id,
                name=name or db_platform.custom_name or db_platform.name,
                format_version=format_version or 1,
                **payload,
            )
        )
        return UserIdentitySchema.model_validate(identity)


@protected_route(router.get, "", [Scope.USER_IDENTITIES_READ])
def get_user_identities(
    request: Request,
    platform_id: int | None = None,
) -> list[UserIdentitySchema]:
    """List the identities owned by the caller."""
    perms = get_permissions(request)
    return [
        UserIdentitySchema.model_validate(identity)
        for identity in db_user_identity_handler.list_user_identities(
            user_id=request.user.id,
            platform_ids=[platform_id] if platform_id is not None else None,
            hidden_platform_ids=perms.hidden_platform_ids,
        )
    ]


@protected_route(
    router.get,
    "/{id}",
    [Scope.USER_IDENTITIES_READ],
    responses={status.HTTP_404_NOT_FOUND: {"description": IDENTITY_NOT_FOUND}},
)
def get_user_identity(request: Request, id: IdentityIdPath) -> UserIdentitySchema:
    """Get one identity's metadata."""
    return UserIdentitySchema.model_validate(_owned_identity_or_404(request, id))


@protected_route(
    router.get,
    "/{id}/content/{file_name}",
    [Scope.USER_IDENTITIES_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The identity or its payload is missing."
        }
    },
)
def get_user_identity_content(
    request: Request, id: IdentityIdPath, file_name: IdentityFileNamePath
) -> FileResponse:
    """Download an identity payload."""
    identity = _owned_identity_or_404(request, id)
    payload_path = fs_user_identity_handler.validate_path(identity.full_path)
    if identity.missing_from_fs or not payload_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Identity payload is missing from the filesystem",
        )
    return FileResponse(path=payload_path, filename=identity.file_name)


@protected_route(
    router.put,
    "/{id}",
    [Scope.USER_IDENTITIES_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The uploaded filename is invalid."
        },
        status.HTTP_404_NOT_FOUND: {"description": IDENTITY_NOT_FOUND},
    },
)
async def update_user_identity(
    request: Request,
    id: IdentityIdPath,
    name: Annotated[str | None, Query(max_length=IDENTITY_NAME_MAX_LENGTH)] = None,
    format_version: Annotated[int | None, Query(ge=1)] = None,
    file: UploadFile | None = IdentityFileUpdate,
) -> UserIdentitySchema:
    """Replace an identity's payload or metadata without changing its ID."""
    identity = _owned_identity_or_404(request, id)
    file_name = _payload_file_name(file) if file is not None else None
    async with fs_user_identity_handler.identity_lock(request.user, identity.platform):
        identity = _owned_identity_or_404(request, id)
        update_data: dict[str, Any] = {}
        if name is not None:
            update_data["name"] = name
        if format_version is not None:
            update_data["format_version"] = format_version
        if file is not None and file_name is not None:
            payload = await _write_payload(
                file, request.user, identity.platform, file_name
            )
            update_data.update(payload)
        if not update_data:
            return UserIdentitySchema.model_validate(identity)

        updated = db_user_identity_handler.update_user_identity(
            identity.id, with_file_name_parts(update_data)
        )
        if file is not None:
            await _remove_old_payload(identity, updated.file_name)
        return UserIdentitySchema.model_validate(updated)


@protected_route(
    router.delete,
    "/{id}",
    [Scope.USER_IDENTITIES_WRITE],
    responses={status.HTTP_404_NOT_FOUND: {"description": IDENTITY_NOT_FOUND}},
)
async def delete_user_identity(request: Request, id: IdentityIdPath) -> Response:
    """Delete an identity and its payload; save links become NULL."""
    identity = _owned_identity_or_404(request, id)
    async with fs_user_identity_handler.identity_lock(request.user, identity.platform):
        identity = _owned_identity_or_404(request, id)
        db_user_identity_handler.delete_user_identity(identity.id)
        try:
            await fs_user_identity_handler.remove_file(identity.full_path)
        except FileNotFoundError:
            pass
        return Response(status_code=status.HTTP_204_NO_CONTENT)
