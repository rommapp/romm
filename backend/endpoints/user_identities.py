from typing import Annotated

from fastapi import (
    File,
    HTTPException,
)
from fastapi import Path as PathVar
from fastapi import Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse

import handler.user_identity_handler as user_identity_handler
from decorators.auth import protected_route
from endpoints.responses.user_identity import UserIdentitySchema
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions, visible_platform_or_404
from handler.database import db_platform_handler, db_user_identity_handler
from handler.filesystem import fs_user_identity_handler
from handler.filesystem.assets_handler import check_upload_archive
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
    identity = await user_identity_handler.upload_identity(
        request.user,
        db_platform,
        file,
        _payload_file_name(file),
        name,
        format_version,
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
    updated = await user_identity_handler.update_identity(
        identity,
        file,
        _payload_file_name(file) if file is not None else None,
        name,
        format_version,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=IDENTITY_NOT_FOUND
        )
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
    if not await user_identity_handler.delete_identity(identity):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=IDENTITY_NOT_FOUND
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
