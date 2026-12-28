import shutil
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import File, Form, HTTPException
from fastapi import Path as PathVar
from fastapi import Request, UploadFile, status
from starlette.background import BackgroundTask
from starlette.responses import FileResponse

from config import ROM_PATCHER_MAX_FILE_SIZE_BYTES
from decorators.auth import protected_route
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions
from handler.auth.permissions import ResolvedPermissions
from handler.database import db_rom_handler
from handler.filesystem import fs_rom_handler
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from utils.filesystem import archive_suffix
from utils.nginx import content_disposition
from utils.rom_patcher import (
    SUPPORTED_PATCH_EXTENSIONS,
    PatcherError,
    PatcherInputError,
    apply_patch,
    patched_extension,
)
from utils.router import APIRouter

router = APIRouter()

# Read the uploaded patch in bounded chunks so a large upload can't be held
# fully in memory before the size check kicks in.
_UPLOAD_CHUNK_SIZE = 1024 * 1024


@protected_route(
    router.post,
    "/{file_id}/patch",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The request does not give exactly one patch source, the patch format is not supported, the patch is empty, the rom file or the patch is too large, or the patch does not apply."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom file or patch file the caller can see has this ID, or either file is missing from disk."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "The patcher failed on the server."
        },
    },
)
async def patch_rom(
    request: Request,
    file_id: Annotated[
        int, PathVar(description="ROM file ID (the base game file).", ge=1)
    ],
    patch_file_id: Annotated[
        int | None,
        Form(description="ID of a library patch file (RomFile) to apply."),
    ] = None,
    output_file_name: Annotated[
        str | None,
        Form(
            description="Custom output file name. If omitted, derived from ROM + patch names.",
        ),
    ] = None,
    archive_member_name: Annotated[
        str | None,
        Form(description="File inside an archived ROM to patch."),
    ] = None,
    patch_file: Annotated[
        UploadFile | None,
        File(
            description="A patch file uploaded from the client, applied without being stored in the library.",
        ),
    ] = None,
) -> FileResponse:
    """Apply a patch to a ROM file server-side and return the patched file.

    Pass the patch as `patch_file_id`, a patch already in the library, or as an
    uploaded `patch_file`, which is not stored. The patched ROM is streamed back
    as a download. An archived ROM is patched inside its archive and returned as
    a ZIP.
    """

    current_username = (
        request.user.username if request.user.is_authenticated else "unknown"
    )

    if (patch_file_id is None) == (patch_file is None):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide exactly one of a library patch file or an uploaded patch file",
        )

    perms = get_permissions(request)

    rom_file = db_rom_handler.get_rom_file_by_id(file_id)
    if not rom_file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"ROM file with id {file_id} not found",
        )
    # 404-mask file bytes of roms hidden from the caller.
    base_rom = db_rom_handler.get_rom(rom_file.rom_id)
    if not base_rom or not perms.can_see_rom(base_rom):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"ROM file with id {file_id} not found",
        )
    if rom_file.missing_from_fs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"ROM file '{rom_file.file_name}' is missing from filesystem",
        )

    # RomPatcher.js loads the whole ROM into memory, so reject oversized inputs.
    if rom_file.file_size_bytes > ROM_PATCHER_MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"ROM file is too large to patch "
                f"({rom_file.file_size_bytes} bytes, max {ROM_PATCHER_MAX_FILE_SIZE_BYTES})"
            ),
        )

    rom_path = fs_rom_handler.validate_path(rom_file.full_path)
    rom_ext = patched_extension(rom_file.file_name)
    suffix = archive_suffix(rom_file.file_name) or Path(rom_file.file_name).suffix
    rom_base = rom_file.file_name[: len(rom_file.file_name) - len(suffix)]

    tmp_dir = tempfile.mkdtemp(prefix="romm_patch_")

    try:
        if patch_file is not None:
            patch_path, patch_display_name = await _stage_uploaded_patch(
                patch_file, tmp_dir
            )
        elif patch_file_id is not None:
            patch_path, patch_display_name = _resolve_library_patch(
                patch_file_id, perms
            )
        else:
            # Unreachable: the XOR check above guarantees exactly one source.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No patch source provided",
            )

        patch_base = Path(patch_display_name).stem
        if output_file_name:
            resolved_output_name = f"{Path(output_file_name).stem}{rom_ext}"
        else:
            resolved_output_name = f"{rom_base} (patched-{patch_base}){rom_ext}"

        # Never the requested name, which a disk may be unable to hold.
        output_path = Path(tmp_dir) / f"patched{rom_ext}"

        log.info(
            f"User {hl(current_username, color=BLUE)} is patching "
            f"ROM file {hl(rom_file.file_name)} with patch {hl(patch_display_name)}"
        )

        validated = await apply_patch(
            rom_path, patch_path, output_path, archive_member_name or None
        )
    except HTTPException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    except PatcherInputError as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from e
    except PatcherError as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        # Detail may contain server paths from node/RomPatcher.js; keep it server-side.
        log.error(f"Patching failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Patching failed",
        ) from e
    except Exception as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        log.error(f"Unexpected patching error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Patching failed",
        ) from e

    output_size = output_path.stat().st_size
    log.info(
        f"Successfully patched ROM for user {hl(current_username, color=BLUE)}: "
        f"{hl(resolved_output_name)} ({output_size} bytes)"
    )
    if not validated:
        log.warning(
            f"Patch {hl(patch_display_name)} source checksum did not match "
            f"ROM {hl(rom_file.file_name)}; output may be incorrect"
        )

    return FileResponse(
        path=str(output_path),
        filename=resolved_output_name,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": content_disposition(resolved_output_name),
            "Content-Length": str(output_size),
            # Lets callers warn when the patch's source checksum didn't match the ROM.
            "X-Patch-Validated": "true" if validated else "false",
        },
        background=BackgroundTask(shutil.rmtree, tmp_dir, True),
    )


def _resolve_library_patch(
    patch_file_id: int, perms: ResolvedPermissions
) -> tuple[Path, str]:
    """Resolve a patch that already lives in the library to a filesystem path."""
    patch_file = db_rom_handler.get_rom_file_by_id(patch_file_id)
    if not patch_file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Patch file with id {patch_file_id} not found",
        )
    # The patch file's bytes are read too; mask it if its rom is hidden.
    patch_rom_parent = db_rom_handler.get_rom(patch_file.rom_id)
    if not patch_rom_parent or not perms.can_see_rom(patch_rom_parent):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Patch file with id {patch_file_id} not found",
        )
    if patch_file.missing_from_fs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Patch file '{patch_file.file_name}' is missing from filesystem",
        )

    patch_ext = Path(patch_file.file_name).suffix.lower()
    if patch_ext not in SUPPORTED_PATCH_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported patch format '{patch_ext}'. Supported: {', '.join(sorted(SUPPORTED_PATCH_EXTENSIONS))}",
        )
    if patch_file.file_size_bytes > ROM_PATCHER_MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Patch file is too large to patch "
                f"({patch_file.file_size_bytes} bytes, max {ROM_PATCHER_MAX_FILE_SIZE_BYTES})"
            ),
        )

    return fs_rom_handler.validate_path(patch_file.full_path), patch_file.file_name


async def _stage_uploaded_patch(
    patch_file: UploadFile, tmp_dir: str
) -> tuple[Path, str]:
    """Stream an uploaded patch into ``tmp_dir`` after validating it.

    The upload is never stored in the library; it lives only in the temp dir,
    which the response's background task removes once streaming completes.
    """
    display_name = patch_file.filename or "uploaded-patch"
    patch_ext = Path(display_name).suffix.lower()
    if patch_ext not in SUPPORTED_PATCH_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported patch format '{patch_ext}'. Supported: {', '.join(sorted(SUPPORTED_PATCH_EXTENSIONS))}",
        )

    # Fixed on-disk name (never the client filename) avoids any path traversal.
    patch_path = Path(tmp_dir) / f"uploaded_patch{patch_ext}"
    size = 0
    with patch_path.open("wb") as buffer:
        while chunk := await patch_file.read(_UPLOAD_CHUNK_SIZE):
            size += len(chunk)
            if size > ROM_PATCHER_MAX_FILE_SIZE_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Patch file is too large to patch "
                        f"(max {ROM_PATCHER_MAX_FILE_SIZE_BYTES} bytes)"
                    ),
                )
            buffer.write(chunk)

    if size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded patch file is empty",
        )

    return patch_path, display_name
