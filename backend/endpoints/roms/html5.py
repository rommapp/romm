import mimetypes
import re
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Annotated, Final

from fastapi import HTTPException
from fastapi import Path as PathVar
from fastapi import Request, status
from fastapi.responses import Response
from starlette.responses import FileResponse

from config import DEV_MODE, ENABLE_HTML5
from config.config_manager import config_manager as cm
from decorators.auth import protected_route
from handler.audit_handler import AuditTarget, record
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions, visible_rom_or_404
from handler.database import db_rom_handler
from handler.filesystem import fs_rom_handler
from models.audit_event import AuditAction
from models.permission import PermAction, PermEntity
from models.rom import HTML5_ENTRY_NAME_PATTERN, RomFile
from utils.nginx import FileRedirectResponse
from utils.platform_slugs import UniversalPlatformSlug as UPS
from utils.router import APIRouter, RomIdPath

router = APIRouter()

INDEX_NAMES: Final = ("index.html", "index.htm")

# Keeps a game from calling other sites. It is no barrier to a hostile game, which
# shares RomM's origin and can reach the page around it.
CONTENT_SECURITY_POLICY: Final = "; ".join(
    (
        "default-src 'self' data: blob: 'unsafe-inline' 'unsafe-eval'",
        "object-src 'none'",
        "form-action 'none'",
    )
)


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def _is_browser_platform(platform_slug: str) -> bool:
    # Checked first, as reading the config parses its file and this runs per asset.
    if platform_slug == UPS.BROWSER:
        return True
    remapped = cm.get_config().PLATFORMS_VERSIONS.get(platform_slug, "")
    return remapped.lower() == UPS.BROWSER


def _game_files(files: Iterable[RomFile]) -> dict[str, RomFile]:
    """A game's files by their path inside its folder, or by name for a lone file."""
    return {
        (
            file.file_name
            if file.full_path == file.rom.full_path
            else file.file_name_for_download()
        ): file
        for file in files
    }


def find_entry(paths: Iterable[str]) -> str | None:
    """The page that starts the game: its index, or else its first top-level page."""
    pages = sorted(
        path
        for path in paths
        if "/" not in path and re.search(HTML5_ENTRY_NAME_PATTERN, path.lower())
    )
    return next(
        (page for name in INDEX_NAMES for page in pages if page.lower() == name),
        pages[0] if pages else None,
    )


def _media_type(file_name: str) -> str:
    # Not guess_type, which reads a name such as "a:b.html#c.pdf" as a URL.
    media_type, encoding = mimetypes.guess_file_type(file_name)
    return media_type if media_type and not encoding else "application/octet-stream"


@protected_route(
    router.get,
    "/{id}/html5/{path:path}",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not allowed to play games in the browser, or opened the page outside the player."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "HTML5 games are disabled, no rom the caller can see has this ID, the rom is not on the browser platform, or the game has no file at this path."
        },
    },
)
def get_html5_file(
    request: Request,
    id: RomIdPath,
    path: Annotated[
        str,
        PathVar(
            description="File path inside the game folder. Empty for the page that starts the game."
        ),
    ],
) -> Response:
    """Serve a file of an HTML5 game to the in-browser player."""
    if not ENABLE_HTML5:
        raise _not_found("HTML5 games are disabled")

    # A link to a game would run it as whoever follows it. Browsers send this header
    # only over HTTPS and on localhost.
    if request.headers.get("sec-fetch-dest") == "document":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="HTML5 games only open in the player",
        )

    perms = get_permissions(request)
    if not perms.allows(PermEntity.EMULATION, PermAction.READ, owned=True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions"
        )

    # A game fetches every asset through here, so the full rom is never loaded.
    rom = visible_rom_or_404(request, db_rom_handler.get_rom_visibility_label(id), id)
    if not _is_browser_platform(rom.platform_slug):
        raise _not_found("Not an HTML5 game")

    files = _game_files(db_rom_handler.present_rom_file_paths(id))
    entry = find_entry(files)
    if entry is None:
        raise _not_found("Not an HTML5 game")

    # Games join paths carelessly, and a web server reads repeated slashes as one.
    path = re.sub("/{2,}", "/", path).lstrip("/")
    if not path:
        names = [entry]
    elif path.endswith("/"):
        names = [f"{path}{name}" for name in INDEX_NAMES]
    else:
        names = [path]
    file = next((files[name] for name in names if name in files), None)
    if file is None:
        raise _not_found("File not found")

    if not path:
        record(
            AuditAction.ROM_PLAYER_LOAD,
            request,
            AuditTarget.of_rom(rom),
            {"file_name": entry},
        )

    disk_path = fs_rom_handler.validate_path(file.full_path)
    headers = {
        "Cache-Control": "private, no-cache",
        "Content-Security-Policy": CONTENT_SECURITY_POLICY,
        "X-Content-Type-Options": "nosniff",
    }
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
    served.headers["Content-Type"] = _media_type(file.file_name)
    return served
