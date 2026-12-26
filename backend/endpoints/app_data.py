from typing import Annotated

from fastapi import Header, HTTPException
from fastapi import Path as PathVar
from fastapi import Query, Request, Response, status

from config import APPDATA_MAX_USER_BYTES
from decorators.auth import protected_route
from endpoints.responses.app_data import AppDataEntrySchema, AppDataUsageSchema
from handler.auth.constants import Scope
from handler.filesystem import fs_app_data_handler
from handler.filesystem.app_data_handler import (
    APP_DATA_HASH_PATTERN,
    APP_DATA_KEY_MAX_LENGTH,
    APP_DATA_MAX_VALUE_BYTES,
    APP_DATA_NAME_PATTERN,
    APP_DATA_NAMESPACE_MAX_LENGTH,
    AppDataPreconditionFailed,
    AppDataQuotaExceeded,
    etag_matches,
)
from utils.router import APIRouter

router = APIRouter(
    prefix="/users/me/appdata",
    tags=["users"],
)

NamespacePath = Annotated[
    str,
    PathVar(
        description="The app's namespace, such as its client id. It starts with a lowercase letter or digit, followed by lowercase letters, digits, `.`, `_` or `-`.",
        pattern=APP_DATA_NAME_PATTERN,
        max_length=APP_DATA_NAMESPACE_MAX_LENGTH,
    ),
]
KeyPath = Annotated[
    str,
    PathVar(
        description="The value's name within the namespace. It starts with a lowercase letter or digit, followed by lowercase letters, digits, `.`, `_` or `-`.",
        pattern=APP_DATA_NAME_PATTERN,
        max_length=APP_DATA_KEY_MAX_LENGTH,
    ),
]
IfMatchHeader = Annotated[
    str | None,
    Header(
        description="Act only if the stored value has this ETag. Send `*` to act if any value is stored."
    ),
]
RevisionHashPath = Annotated[
    str,
    PathVar(
        description="The revision's MD5 content hash.", pattern=APP_DATA_HASH_PATTERN
    ),
]

NOT_FOUND = {
    status.HTTP_404_NOT_FOUND: {
        "description": "No value is stored under this namespace and key."
    }
}
PRECONDITION_FAILED = {
    status.HTTP_412_PRECONDITION_FAILED: {
        "description": "The stored value fails the `If-Match` or `If-None-Match` condition."
    }
}


def _etag(content_hash: str) -> str:
    return f'"{content_hash}"'


@protected_route(router.get, "", [Scope.ME_READ])
async def list_app_data(
    request: Request,
    namespace: Annotated[
        str | None,
        Query(
            description="Only list the values in this namespace.",
            pattern=APP_DATA_NAME_PATTERN,
            max_length=APP_DATA_NAMESPACE_MAX_LENGTH,
        ),
    ] = None,
) -> AppDataUsageSchema:
    """List the values apps stored for you, without their contents."""
    entries = await fs_app_data_handler.list_entries(request.user)
    return AppDataUsageSchema(
        entries=[
            AppDataEntrySchema.model_validate(e)
            for e in entries
            if namespace is None or e.namespace == namespace
        ],
        used_bytes=sum(e.size_bytes for e in entries),
        max_bytes=APPDATA_MAX_USER_BYTES,
        max_value_bytes=APP_DATA_MAX_VALUE_BYTES,
    )


@protected_route(
    router.get,
    "/{namespace}/{key}",
    [Scope.ME_READ],
    response_class=Response,
    responses={
        status.HTTP_200_OK: {
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
            "description": "The stored bytes, with the ETag header set.",
        },
        status.HTTP_304_NOT_MODIFIED: {
            "description": "The stored value's ETag matches `If-None-Match`."
        },
        **NOT_FOUND,
    },
)
async def get_app_data(
    request: Request,
    namespace: NamespacePath,
    key: KeyPath,
    if_none_match: Annotated[
        str | None,
        Header(description="Skip the download if the stored value has this ETag."),
    ] = None,
) -> Response:
    """Download a stored value."""
    loaded = await fs_app_data_handler.read(request.user, namespace, key)
    if loaded is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail="No value is stored under this namespace and key.",
        )
    data, entry = loaded
    headers = {"ETag": _etag(entry.content_hash)}
    if if_none_match is not None and etag_matches(if_none_match, entry.content_hash):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(
        content=data, media_type="application/octet-stream", headers=headers
    )


@protected_route(
    router.get,
    "/{namespace}/{key}/revisions/{content_hash}",
    [Scope.ME_READ],
    response_class=Response,
    responses={
        status.HTTP_200_OK: {
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
            "description": "The archived revision's bytes, with the ETag header set.",
        },
        status.HTTP_304_NOT_MODIFIED: {
            "description": "The archived revision's ETag matches `If-None-Match`."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No revision has this content hash for the namespace and key."
        },
    },
)
async def get_app_data_revision(
    request: Request,
    namespace: NamespacePath,
    key: KeyPath,
    content_hash: RevisionHashPath,
    if_none_match: Annotated[
        str | None,
        Header(description="Skip the download if the archived revision has this ETag."),
    ] = None,
) -> Response:
    """Download an archived app-data revision."""
    loaded = await fs_app_data_handler.read_revision(
        request.user, namespace, key, content_hash
    )
    if loaded is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail="No revision is stored under this namespace, key and content hash.",
        )
    data, entry = loaded
    headers = {"ETag": _etag(entry.content_hash)}
    if if_none_match is not None and etag_matches(if_none_match, entry.content_hash):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(
        content=data, media_type="application/octet-stream", headers=headers
    )


@protected_route(
    router.put,
    "/{namespace}/{key}",
    [Scope.ME_WRITE],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
    responses={
        status.HTTP_201_CREATED: {
            "model": AppDataEntrySchema,
            "description": "The value was stored under a new key.",
        },
        **PRECONDITION_FAILED,
        status.HTTP_413_CONTENT_TOO_LARGE: {
            "description": "The value is over the size limit for one value, or would take your stored values past their total size or number of values."
        },
    },
)
async def put_app_data(
    request: Request,
    response: Response,
    namespace: NamespacePath,
    key: KeyPath,
    if_match: IfMatchHeader = None,
    if_none_match: Annotated[
        str | None,
        Header(
            description="Send `*` to write only if no value is stored under this key yet."
        ),
    ] = None,
) -> AppDataEntrySchema:
    """Store the raw request body as a value, replacing any stored under the same key."""
    data = await request.body()
    if len(data) > APP_DATA_MAX_VALUE_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            detail="The value is larger than the limit for one value.",
        )
    try:
        entry, created = await fs_app_data_handler.write(
            request.user, namespace, key, data, if_match, if_none_match
        )
    except AppDataPreconditionFailed as exc:
        raise HTTPException(
            status.HTTP_412_PRECONDITION_FAILED,
            detail="The stored value fails the If-Match or If-None-Match condition.",
        ) from exc
    except AppDataQuotaExceeded as exc:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            detail="The value would take your app data past its total size or number of values.",
        ) from exc
    response.headers["ETag"] = _etag(entry.content_hash)
    if created:
        response.status_code = status.HTTP_201_CREATED
    return AppDataEntrySchema.model_validate(entry)


@protected_route(
    router.delete,
    "/{namespace}/{key}",
    [Scope.ME_WRITE],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**NOT_FOUND, **PRECONDITION_FAILED},
)
async def delete_app_data(
    request: Request,
    namespace: NamespacePath,
    key: KeyPath,
    if_match: IfMatchHeader = None,
) -> None:
    """Delete a stored value."""
    try:
        deleted = await fs_app_data_handler.delete(
            request.user, namespace, key, if_match
        )
    except AppDataPreconditionFailed as exc:
        raise HTTPException(
            status.HTTP_412_PRECONDITION_FAILED,
            detail="The stored value fails the If-Match condition.",
        ) from exc
    if not deleted:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail="No value is stored under this namespace and key.",
        )
