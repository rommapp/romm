from typing import Annotated

from fastapi import Header, HTTPException
from fastapi import Path as PathVar
from fastapi import Request, status
from fastapi.responses import Response

from decorators.auth import protected_route
from endpoints.responses.rom import SoundtrackTrackMetaSchema, TrackMetaSchema
from endpoints.roms.upload import ROM_FILE_UPLOAD_RESPONSES, receive_rom_file
from handler.auth.constants import Scope
from handler.auth.dependencies import visible_rom_or_404
from handler.database import db_rom_handler
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.roms.smart_collections import refresh_affected_smart_collections
from handler.roms.upload import CATEGORY_UPLOAD_FOLDERS
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from models.rom import RomFileCategory
from utils.router import APIRouter, RomIdPath

router = APIRouter()


@protected_route(
    router.get,
    "/{id}/soundtracks/metadata",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
async def get_rom_soundtrack_metadata(
    request: Request,
    id: RomIdPath,
) -> list[SoundtrackTrackMetaSchema]:
    """Return compact audio metadata for every soundtrack file of a ROM."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom_visibility(id), id)

    tracks = db_rom_handler.get_rom_files_by_category(
        rom_id=rom.id, category=RomFileCategory.SOUNDTRACK
    )

    return [
        SoundtrackTrackMetaSchema(
            file_id=f.id,
            file_name=f.file_name,
            file_size_bytes=f.file_size_bytes,
            track_meta=(
                TrackMetaSchema.model_validate(f.track_meta) if f.track_meta else None
            ),
        )
        for f in tracks
    ]


@protected_route(
    router.post,
    "/{id}/soundtracks",
    [Scope.ROMS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        **ROM_FILE_UPLOAD_RESPONSES,
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
async def add_rom_soundtracks(
    request: Request,
    id: RomIdPath,
    filename: Annotated[
        str,
        Header(
            description="The name of the file being uploaded.",
            alias="x-upload-filename",
        ),
    ],
) -> Response:
    """Upload a soundtrack audio file into the ROM's soundtrack/ subfolder."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    await receive_rom_file(
        request, rom, CATEGORY_UPLOAD_FOLDERS[RomFileCategory.SOUNDTRACK], filename
    )

    return Response(status_code=status.HTTP_201_CREATED)


@protected_route(
    router.delete,
    "/{id}/soundtracks/{file_id}",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or the rom has no soundtrack with this file ID."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The soundtrack could not be removed from disk."
        },
    },
)
async def delete_rom_soundtrack(
    request: Request,
    id: RomIdPath,
    file_id: Annotated[int, PathVar(description="The ID of the rom file.", ge=1)],
) -> Response:
    """Delete a single soundtrack file from a ROM."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom_visibility_label(id), id)

    rom_file = db_rom_handler.get_rom_file_by_id(file_id)
    if (
        not rom_file
        or rom_file.rom_id != rom.id
        or rom_file.category != RomFileCategory.SOUNDTRACK
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Soundtrack file not found",
        )

    file_rel_path = rom_file.full_path

    try:
        await fs_rom_handler.remove_file(file_rel_path)
    except FileNotFoundError:
        log.warning(
            f"Soundtrack file {hl(file_rel_path)} not found on disk; "
            f"removing DB row anyway"
        )
    except Exception as exc:
        log.error(
            f"Error deleting soundtrack {hl(file_rel_path)}",
            exc_info=exc,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="There was an error deleting the soundtrack",
        ) from exc

    if rom_file.track_meta and rom_file.track_meta.cover_path:
        await fs_resource_handler.remove_soundtrack_cover(
            rom_file.track_meta.cover_path
        )

    db_rom_handler.delete_rom_file(file_id)
    refresh_affected_smart_collections([rom.id], membership_only=True)

    log.info(
        f"Deleted soundtrack {hl(rom_file.file_name)} from "
        f"{hl(rom.name or 'ROM', color=BLUE)} [{hl(rom.fs_name)}]"
    )

    return Response()
