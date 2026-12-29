import os
from typing import Annotated

from fastapi import Header, HTTPException
from fastapi import Path as PathVar
from fastapi import Request, status
from fastapi.responses import Response
from starlette.requests import ClientDisconnect
from streaming_form_data import StreamingFormDataParser
from streaming_form_data.targets import FileTarget, NullTarget

from decorators.auth import protected_route
from endpoints.roms.upload import ROM_FILE_UPLOAD_RESPONSES, receive_rom_file
from handler.auth.constants import Scope
from handler.auth.dependencies import visible_rom_or_404
from handler.database import db_rom_handler
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.filesystem.resources_handler import (
    ALLOWED_MANUAL_EXTENSIONS,
    LOCAL_FILE_SCHEMES,
)
from handler.roms.upload import CATEGORY_UPLOAD_FOLDERS
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from models.rom import RomFileCategory
from utils.router import APIRouter, RomIdPath
from utils.ssrf import validate_url_for_http_request
from utils.validation import ValidationError

router = APIRouter()


def _is_allowed_manual_file(file_name: str) -> bool:
    _, ext = os.path.splitext(file_name)
    return ext.lower() in ALLOWED_MANUAL_EXTENSIONS


@protected_route(
    router.post,
    "/{id}/manuals",
    [Scope.ROMS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The file is not a supported manual type, or its name is not a valid file name."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The manual could not be saved."
        },
    },
)
async def add_rom_manuals(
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
    """Upload manuals for a rom."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    if not _is_allowed_manual_file(filename):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unsupported manual file type. Allowed: "
                f"{', '.join(sorted(ALLOWED_MANUAL_EXTENSIONS))}"
            ),
        )

    # The stored filename is always `{rom.id}{ext}`; we only use `filename` as
    # the form-field key, but normalise it to a safe basename first.
    try:
        safe_field_name = fs_resource_handler._sanitize_filename(filename)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid upload filename: {exc}",
        ) from exc

    ext = os.path.splitext(filename)[1].lower()
    manuals_path = f"{rom.fs_resources_path}/manual"
    file_location = fs_resource_handler.validate_path(f"{manuals_path}/{rom.id}{ext}")
    log.info(f"Uploading manual to {hl(str(file_location))}")

    await fs_resource_handler.make_directory(manuals_path)

    parser = StreamingFormDataParser(headers=request.headers)
    parser.register("x-upload-platform", NullTarget())
    parser.register(safe_field_name, FileTarget(str(file_location)))

    def cleanup_partial_file() -> None:
        if file_location.exists():
            file_location.unlink()

    try:
        async for chunk in request.stream():
            parser.data_received(chunk)
    except ClientDisconnect:
        log.error("Client disconnected during upload")
        cleanup_partial_file()
        raise
    except Exception as exc:
        log.error("Error uploading files", exc_info=exc)
        cleanup_partial_file()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="There was an error uploading the manual",
        ) from exc

    # Drop a prior manual under another extension (the glob matches `{rom.id}.*`),
    # only once the upload has landed so a failed one keeps the old manual.
    for allowed_ext in ALLOWED_MANUAL_EXTENSIONS:
        if allowed_ext == ext:
            continue
        stale = fs_resource_handler.validate_path(
            f"{manuals_path}/{rom.id}{allowed_ext}"
        )
        if stale.exists():
            stale.unlink()

    # An uploaded manual and a scraped one share this path, so only the lock
    # tells them apart.
    db_rom_handler.update_rom(
        id,
        {
            "path_manual": f"{manuals_path}/{rom.id}{ext}",
            "locked_fields": rom.locked_fields_with("url_manual"),
        },
    )

    return Response(status_code=status.HTTP_201_CREATED)


@protected_route(
    router.post,
    "/{id}/manuals/redownload",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The rom has no scraped manual URL, or one that can't be fetched."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The manual could not be downloaded or saved."
        },
    },
)
async def redownload_rom_manual(
    request: Request,
    id: RomIdPath,
) -> Response:
    """Re-download a rom's manual from its scraped URL (e.g. screenscraper.fr)."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    if not rom.url_manual:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No scraped manual URL available for this ROM",
        )
    if not rom.url_manual.startswith(LOCAL_FILE_SCHEMES):
        try:
            validate_url_for_http_request(rom.url_manual, "manual URL")
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message
            ) from exc

    try:
        path_manual = await fs_resource_handler.get_manual(
            rom=rom,
            overwrite=True,
            url_manual=str(rom.url_manual),
        )
        # Asking for the provider's manual back is a handover.
        db_rom_handler.update_rom(
            id,
            {
                "path_manual": path_manual,
                "locked_fields": rom.locked_fields_without("url_manual"),
            },
        )
        log.info(
            f"Re-downloaded manual for {hl(rom.name or 'ROM', color=BLUE)} "
            f"[{hl(rom.fs_name)}]"
        )
    except Exception as exc:
        log.error("Error re-downloading manual", exc_info=exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="There was an error re-downloading the manual",
        ) from exc

    return Response()


@protected_route(
    router.post,
    "/{id}/manuals/files",
    [Scope.ROMS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        **ROM_FILE_UPLOAD_RESPONSES,
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        },
    },
)
async def add_rom_manual_file(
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
    """Upload a manual document into the ROM's own manual/ subfolder."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    await receive_rom_file(
        request, rom, CATEGORY_UPLOAD_FOLDERS[RomFileCategory.MANUAL], filename
    )

    return Response(status_code=status.HTTP_201_CREATED)


@protected_route(
    router.delete,
    "/{id}/manuals/files/{file_id}",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or the rom has no manual file with this file ID."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The manual file could not be removed from disk."
        },
    },
)
async def delete_rom_manual_file(
    request: Request,
    id: RomIdPath,
    file_id: Annotated[int, PathVar(description="The ID of the rom file.", ge=1)],
) -> Response:
    """Delete a single manual file from a ROM's manual/ subfolder."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom_visibility_label(id), id)

    rom_file = db_rom_handler.get_rom_file_by_id(file_id)
    if (
        not rom_file
        or rom_file.rom_id != rom.id
        or rom_file.category != RomFileCategory.MANUAL
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Manual file not found",
        )

    file_rel_path = rom_file.full_path

    try:
        await fs_rom_handler.remove_file(file_rel_path)
    except FileNotFoundError:
        log.warning(
            f"Manual file {hl(file_rel_path)} not found on disk; "
            f"removing DB row anyway"
        )
    except Exception as exc:
        log.error(f"Error deleting manual file {hl(file_rel_path)}", exc_info=exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="There was an error deleting the manual file",
        ) from exc

    db_rom_handler.delete_rom_file(file_id)

    log.info(
        f"Deleted manual file {hl(rom_file.file_name)} from "
        f"{hl(rom.name or 'ROM', color=BLUE)} [{hl(rom.fs_name)}]"
    )

    return Response()


@protected_route(
    router.delete,
    "/{id}/manuals",
    [Scope.ROMS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or the rom has no manual."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The manual could not be removed from disk."
        },
    },
)
async def delete_rom_manuals(
    request: Request,
    id: RomIdPath,
) -> Response:
    """Delete manuals for a rom."""

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(id), id)

    if not fs_resource_handler.manual_exists(rom):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No manual found for this ROM",
        )

    cleared = {
        "path_manual": "",
        "url_manual": "",
        "locked_fields": rom.locked_fields_without("url_manual"),
    }

    try:
        await fs_resource_handler.remove_manual(rom)
        db_rom_handler.update_rom(id, cleared)

        log.info(
            f"Deleted manual for {hl(rom.name or 'ROM', color=BLUE)} [{hl(rom.fs_name)}]"
        )
    except FileNotFoundError:
        log.warning(
            f"Manual file not found for {hl(rom.name or 'ROM', color=BLUE)} [{hl(rom.fs_name)}]"
        )
        # Still update the database even if file doesn't exist
        db_rom_handler.update_rom(id, cleared)
    except Exception as exc:
        log.error(
            f"Error deleting manual for {hl(rom.name or 'ROM', color=BLUE)} [{hl(rom.fs_name)}]",
            exc_info=exc,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="There was an error deleting the manual",
        ) from exc

    return Response()
