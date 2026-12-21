from typing import Annotated

from anyio import Path
from fastapi import Depends, File, HTTPException
from fastapi import Path as PathVar
from fastapi import Query, Request, UploadFile, status
from fastapi.responses import Response
from pydantic import Field
from starlette.responses import FileResponse

from config import DEV_MODE, DISABLE_DOWNLOAD_ENDPOINT_AUTH
from decorators.auth import protected_route
from endpoints.responses.base import LimitOffsetPage, PageParams
from endpoints.responses.rom import DetailedRomSchema, RomMediaSetSchema
from handler.audit_handler import AuditTarget, record
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions, visible_rom_or_404
from handler.database import db_rom_handler, db_rom_media_override_handler
from handler.database.base_handler import sync_session
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.media.overrides import (
    InvalidMediaFileException,
    remove_override,
    store_override,
)
from handler.media.stored import describe_media, rom_media_candidates
from models.audit_event import AuditAction
from models.rom import Rom, RomMediaType
from utils.media_types import guess_media_file_type
from utils.nginx import FileRedirectResponse
from utils.router import APIRouter, RomIdPath, as_query_dependency
from utils.uploads import check_asset_upload_size
from utils.validation import MAX_ROM_IDS_PER_QUERY, RomIdScope

router = APIRouter()


class MediaPageParams(PageParams):
    # Each rom costs a stat per media file, so pages stay smaller than the list's.
    limit: int = Field(50, ge=1, le=MAX_ROM_IDS_PER_QUERY)
    """The number of roms to return. Defaults to 50."""


MEDIA_PAGE_QUERY = as_query_dependency(MediaPageParams)


@protected_route(
    router.get,
    "/media",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The request names neither `rom_ids` nor `platform_id`."
        },
    },
)
def get_roms_media(
    request: Request,
    params: Annotated[MediaPageParams, Depends(MEDIA_PAGE_QUERY)],
    rom_ids: Annotated[
        RomIdScope,
        Query(
            description=(
                "Describe these roms. Repeat the parameter, up to"
                f" {MAX_ROM_IDS_PER_QUERY} ids. Ids the caller can't see, or that"
                " no longer exist, are left out."
            ),
        ),
    ] = None,
    platform_id: Annotated[
        int | None,
        Query(gt=0, description="Describe the roms of this platform."),
    ] = None,
    include_shadowed: Annotated[
        bool,
        Query(
            description=(
                "Whether to also list the copies RomM doesn't show, such as a"
                " gamelist box art when ScreenScraper has one too."
            ),
        ),
    ] = False,
) -> LimitOffsetPage[RomMediaSetSchema]:
    """List the media files stored for a set of roms, with their size, format and modification time.

    By default each kind of media lists only the copy RomM shows, so the sizes add up to what a client needs to download. Roms come back in id order. When both `rom_ids` and `platform_id` are given, only the roms matching both are listed.
    """
    if rom_ids is None and platform_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Name the roms with rom_ids, platform_id or both.",
        )

    perms = get_permissions(request)
    with sync_session.begin() as session:
        roms, total = db_rom_handler.get_roms_for_media(
            visibility=perms.rom_visibility,
            rom_ids=rom_ids,
            platform_id=platform_id,
            limit=params.limit,
            offset=params.offset,
            session=session,
        )
        files_by_rom = db_rom_handler.get_library_media_files_for_roms(
            [rom.id for rom in roms], session=session
        )
        candidates_by_rom = {
            rom.id: [
                candidate
                for candidate in rom_media_candidates(rom, files_by_rom[rom.id])
                if include_shadowed or not candidate.shadowed
            ]
            for rom in roms
        }

    # The stats run after the session closes, so slow disks don't hold a connection.
    media_by_rom = describe_media(
        candidates_by_rom, fs_resource_handler.lexical_path_validator()
    )
    return LimitOffsetPage.create(
        [
            RomMediaSetSchema(
                rom_id=rom_id,
                total_bytes=sum(m.size_bytes for m in media),
                media=media,
            )
            for rom_id, media in media_by_rom.items()
        ],
        params,
        total=total,
    )


MediaTypePath = Annotated[
    RomMediaType, PathVar(description="The kind of artwork, such as `bezel`.")
]


def _media_folder_rom(request: Request, id: int) -> Rom:
    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)
    if rom.never_has_file:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The rom has no file in the library, so it has no media folder.",
        )
    return rom


def _record_artwork_edit(request: Request, rom: Rom) -> None:
    record(
        AuditAction.ROM_EDIT, request, AuditTarget.of_rom(rom), {"changed": ["artwork"]}
    )


@protected_route(
    router.get,
    "/{id}/media/{media_type}",
    [] if DISABLE_DOWNLOAD_ENDPOINT_AUTH else [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or its media folder holds no file of this kind."
        },
    },
)
async def get_rom_media_file(
    request: Request, id: RomIdPath, media_type: MediaTypePath
) -> Response:
    """Serve the file a rom's platform media folder holds for one kind of artwork."""
    visible_rom_or_404(request, db_rom_handler.get_rom_visibility(id), id)
    override = db_rom_media_override_handler.get_override(id, media_type)
    if override is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"The rom has no {media_type.value} in its media folder",
        )

    # Served inline under a type set from the stored name, which nosniff keeps.
    content_type = guess_media_file_type(override.file_path)
    headers = {"X-Content-Type-Options": "nosniff"}
    if DEV_MODE:
        return FileResponse(
            path=fs_rom_handler.validate_path(override.file_path),
            media_type=content_type,
            content_disposition_type="inline",
            headers=headers,
        )
    return FileRedirectResponse(
        download_path=Path(f"/library/{override.file_path}"),
        disposition="inline",
        media_type=content_type,
        headers=headers,
    )


@protected_route(
    router.post,
    "/{id}/media/{media_type}",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The rom has no file in the library, or the file's extension doesn't suit the kind of artwork."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
        status.HTTP_413_CONTENT_TOO_LARGE: {
            "description": "The file is larger than the server allows."
        },
    },
)
async def upload_rom_media_file(
    request: Request,
    id: RomIdPath,
    media_type: MediaTypePath,
    file: Annotated[UploadFile, File(description="The image, or video for `video`.")],
) -> DetailedRomSchema:
    """Put a file, named after the rom as ES-DE expects, in its platform media folder, where it replaces any other file of the kind and shows ahead of every metadata provider's."""
    check_asset_upload_size(file, "The file")
    rom = _media_folder_rom(request, id)
    try:
        await store_override(
            rom.platform, rom, media_type, file.file, file.filename or ""
        )
    except InvalidMediaFileException as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    _record_artwork_edit(request, rom)
    return DetailedRomSchema.from_orm_with_request(
        visible_rom_or_404(request, db_rom_handler.get_rom(id), id), request
    )


@protected_route(
    router.delete,
    "/{id}/media/{media_type}",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The rom has no file in the library."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or its media folder holds no file of this kind."
        },
    },
)
async def delete_rom_media_file(
    request: Request, id: RomIdPath, media_type: MediaTypePath
) -> DetailedRomSchema:
    """Delete the files a rom's platform media folder holds for one kind of artwork, so the metadata providers' shows again."""
    rom = _media_folder_rom(request, id)
    override = db_rom_media_override_handler.get_override(id, media_type)
    if override is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"The rom has no {media_type.value} in its media folder",
        )

    await remove_override(rom.platform, rom, override)
    _record_artwork_edit(request, rom)
    return DetailedRomSchema.from_orm_with_request(
        visible_rom_or_404(request, db_rom_handler.get_rom(id), id), request
    )
