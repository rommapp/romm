import mimetypes
import re
from pathlib import PurePosixPath
from typing import Annotated
from urllib.parse import quote

from fastapi import HTTPException
from fastapi import Path as PathVar
from fastapi import Request, status
from fastapi.responses import Response, StreamingResponse
from starlette.responses import FileResponse

from config import DEV_MODE, DISABLE_HTML5
from decorators.auth import protected_route
from endpoints.responses.rom import Html5LaunchSchema
from handler import html5
from handler.audit_handler import AuditTarget, record
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions, visible_rom_or_404
from handler.auth.permissions import ResolvedPermissions, resolve_permissions
from handler.database import db_rom_handler
from handler.filesystem import fs_rom_handler
from models.audit_event import AuditAction
from models.permission import PermAction, PermEntity
from utils.nginx import FileRedirectResponse
from utils.router import APIRouter, RomIdPath

router = APIRouter()

_OCTET_STREAM = "application/octet-stream"


def _not_found(detail: str = "File not found") -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def _can_play(perms: ResolvedPermissions) -> bool:
    return perms.allows(PermEntity.EMULATION, PermAction.READ, owned=True)


def _media_type(file_name: str) -> str:
    # Not guess_type, which reads a name such as "a:b.html#c.pdf" as a URL.
    media_type, encoding = mimetypes.guess_file_type(file_name)
    return media_type if media_type and not encoding else _OCTET_STREAM


@protected_route(
    router.post,
    "/{id}/html5",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not allowed to play games in the browser."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "HTML5 games are disabled, no rom the caller can see has this ID, or the rom has no page to start."
        },
    },
)
def launch_html5_game(request: Request, id: RomIdPath) -> Html5LaunchSchema:
    """Start an HTML5 game, returning the address to open in a sandboxed frame."""
    if DISABLE_HTML5:
        raise _not_found("HTML5 games are disabled")
    if not _can_play(get_permissions(request)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
        )

    rom = visible_rom_or_404(request, db_rom_handler.get_rom_visibility_label(id), id)
    files = html5.game_files(db_rom_handler.present_rom_file_paths(id))
    entry = html5.find_entry(files)
    if entry is None:
        raise _not_found("Not an HTML5 game")

    token = html5.create_token(
        html5.Html5Launch(
            user_id=request.user.id,
            rom_id=id,
            folder=files[entry].file_path,
            credential=html5.credential_of(request.user),
        )
    )
    record(
        AuditAction.ROM_PLAYER_LOAD,
        request,
        AuditTarget.of_rom(rom),
        {"file_name": entry},
    )
    return Html5LaunchSchema(url=f"/api/roms/{id}/html5/{token}/{quote(entry)}")


@router.get(
    "/{id}/html5/{token}/{path:path}",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The launch has expired, its user can no longer play the rom, or the game has no file at this path."
        },
    },
)
def get_html5_file(
    request: Request,
    id: RomIdPath,
    token: Annotated[str, PathVar(description="The token of the launch.")],
    path: Annotated[str, PathVar(description="File path inside the game folder.")],
) -> Response:
    """Serve a file of a launched HTML5 game. The token stands in for a sign-in."""
    launch = html5.resolve_token(token)
    if DISABLE_HTML5 or launch is None or launch.rom_id != id:
        raise _not_found()

    # Checked on every file, so a revoked user or a hidden rom ends a running game.
    user = html5.launch_user(launch)
    rom = db_rom_handler.get_rom_visibility(id)
    if user is None or rom is None:
        raise _not_found()
    perms = resolve_permissions(user)
    if not _can_play(perms) or not perms.rom_visibility.allows(rom):
        raise _not_found()

    # Games join paths carelessly, and a web server reads repeated slashes as one.
    path = re.sub("/{2,}", "/", path).lstrip("/")
    is_folder = not path or path.endswith("/")
    for name in html5.INDEX_NAMES if is_folder else ("",):
        file = db_rom_handler.present_rom_file_at(id, f"{launch.folder}/{path}{name}")
        if file is not None:
            break
    else:
        raise _not_found()

    disk_path = fs_rom_handler.validate_path(file.full_path)
    headers = {
        # The frame's origin is opaque, so its fetches and modules are cross-origin.
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "private, max-age=3600",
        "Content-Security-Policy": html5.CONTENT_SECURITY_POLICY,
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }
    if html5.is_page(file.file_name):
        if not disk_path.is_file():
            raise _not_found()
        # A page the game fetches is data to it, such as a template it parses.
        fetched = request.headers.get("Sec-Fetch-Dest") == "empty"
        # No charset, so the page's own declaration decides.
        response = StreamingResponse(
            html5.stream_page(disk_path, bridged=not fetched),
            headers={**headers, "Vary": "Sec-Fetch-Dest"},
        )
        response.headers["Content-Type"] = "text/html"
        return response

    media_type = _media_type(file.file_name)
    served: Response
    if DEV_MODE:
        served = FileResponse(path=disk_path, headers=headers)
    else:
        served = FileRedirectResponse(
            download_path=PurePosixPath("/library", file.full_path),
            disposition="inline",
            headers=headers,
        )
    # Set last, as a response adds a UTF-8 charset that overrides the page's own.
    served.headers["Content-Type"] = media_type
    return served
