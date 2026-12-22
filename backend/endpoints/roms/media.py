from typing import Annotated

from anyio import Path
from fastapi import Depends, HTTPException
from fastapi import Path as PathVar
from fastapi import Query, Request, status
from fastapi.responses import Response
from pydantic import Field
from starlette.responses import FileResponse

from config import DEV_MODE, DISABLE_DOWNLOAD_ENDPOINT_AUTH
from config.config_manager import MetadataMediaType
from decorators.auth import protected_route
from endpoints.responses.base import LimitOffsetPage, PageParams
from endpoints.responses.rom import RomMediaSetSchema
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions, visible_rom_or_404
from handler.database import db_rom_handler, db_rom_media_override_handler
from handler.database.base_handler import sync_session
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.media.stored import describe_media, rom_media_candidates
from utils.media_types import guess_media_file_type
from utils.nginx import FileRedirectResponse
from utils.router import APIRouter, RomIdPath, as_query_dependency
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
    MetadataMediaType, PathVar(description="The kind of artwork, such as `bezel`.")
]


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
            detail=f"The rom has no {media_type.value} in its media folder.",
        )

    # Served inline with a type taken from the stored name; nosniff stops browsers
    # overriding it.
    content_type = guess_media_file_type(override.file_path)
    headers = {"X-Content-Type-Options": "nosniff"}
    source = fs_rom_handler.validate_path(override.file_path)
    if DEV_MODE:
        return FileResponse(
            path=source,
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
