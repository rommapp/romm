from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request, status
from pydantic import Field

from decorators.auth import protected_route
from endpoints.responses.base import LimitOffsetPage, PageParams
from endpoints.responses.rom import RomMediaSetSchema
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions
from handler.database import db_rom_handler
from handler.database.base_handler import sync_session
from handler.filesystem import fs_resource_handler
from handler.media.stored import describe_media, rom_media_candidates
from utils.router import APIRouter, as_query_dependency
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
