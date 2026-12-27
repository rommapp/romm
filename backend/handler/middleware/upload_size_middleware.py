import re
from re import Pattern
from typing import Final

from fastapi import status
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# A bulk action on tens of thousands of ROM ids is the largest ordinary body. Each
# wrong value in a list costs a validation error, so a higher limit costs CPU.
MAX_BODY_BYTES: Final = 1024 * 1024
# A sync manifest of 10,000 saves with long names.
MAX_SYNC_MANIFEST_BYTES: Final = 8 * 1024 * 1024
# Signing in, registering and naming the platforms to set up all fit in this.
MAX_ANONYMOUS_BODY_BYTES: Final = 64 * 1024

# The routes that take files or a sync manifest, each held to a limit of its own, if any.
OWN_LIMIT_PATHS: Final[list[Pattern[str]]] = [
    re.compile(pattern)
    for pattern in (
        r"^/api/(saves|states)(/\d+)?/?$",
        r"^/api/saves/\d+/content/?$",
        r"^/api/(screenshots|snapshots|firmware)/?$",
        r"^/api/sync/retroarch(/|$)",
        r"^/api/sync/negotiate/?$",
        r"^/api/memory-cards/\d+/versions/?$",
        r"^/api/collections(/\d+)?/?$",
        r"^/api/users/\d+/?$",
        r"^/api/roms/\d+(/patch)?/?$",
        r"^/api/roms/\d+/(manuals|walkthroughs|soundtracks|screenshots)(/files)?/?$",
        r"^/api/roms/upload/(?!start/?$)[^/]+/?$",
    )
]
# The one upload a kiosk visitor's read scopes allow, held to the patcher's own limit.
KIOSK_UPLOAD_PATH: Final[Pattern[str]] = re.compile(r"^/api/roms/\d+/patch/?$")


async def _with_body_limit(
    app: ASGIApp,
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    max_size: int,
    too_large: HTTPException,
) -> None:
    """Run the app, answering `too_large` once the body is declared or streams past `max_size`."""
    content_length = Headers(scope=scope).get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError:
            response = JSONResponse(
                {"detail": "Invalid Content-Length header"}, status_code=400
            )
            await response(scope, receive, send)
            return

        if declared_size > max_size:
            response = JSONResponse(
                {"detail": too_large.detail},
                status_code=too_large.status_code,
                headers=too_large.headers,
            )
            await response(scope, receive, send)
            return

    received = 0

    async def limited_receive() -> Message:
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            # FastAPI re-raises an HTTPException from body parsing, so the
            # app's exception handling turns this into the response.
            if received > max_size:
                raise too_large
        return message

    await app(scope, limited_receive, send)


def _too_large(max_size: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        detail=f"Request body exceeds the maximum allowed size of {max_size} bytes",
    )


class UploadSizeLimitMiddleware:
    """Reject oversized uploads on the given paths before they are spooled.

    FastAPI spools `UploadFile` bodies before the endpoint runs, so only a
    check here, on Content-Length and on the streamed bytes, bounds them.
    """

    UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH"})

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_size: int,
        paths: list[Pattern[str]],
    ) -> None:
        self.app = app
        self.max_size = max_size
        self.paths = paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or not self.max_size
            or scope["method"] not in self.UNSAFE_METHODS
            or not any(pattern.match(scope["path"]) for pattern in self.paths)
        ):
            await self.app(scope, receive, send)
            return

        await _with_body_limit(
            self.app,
            scope,
            receive,
            send,
            max_size=self.max_size,
            too_large=_too_large(self.max_size),
        )


class BodySizeLimitMiddleware:
    """Bound every API request body, but for a signed-in user's on `own_limit_paths`.

    FastAPI reads and parses a body before the route checks who sent it, so a
    caller without an account gets a lower limit, on the upload routes too.
    Runs inside AuthenticationMiddleware, which tells the two apart.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_size: int = MAX_BODY_BYTES,
        anonymous_max_size: int = MAX_ANONYMOUS_BODY_BYTES,
        own_limit_paths: list[Pattern[str]] = OWN_LIMIT_PATHS,
    ) -> None:
        self.app = app
        self.max_size = max_size
        self.anonymous_max_size = anonymous_max_size
        self.own_limit_paths = own_limit_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        user = scope.get("user")
        if not getattr(user, "is_authenticated", False):
            max_size = self.anonymous_max_size
            too_large = HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
                headers={"WWW-Authenticate": "Bearer"},
            )
        elif getattr(user, "is_kiosk_guest", False) and not KIOSK_UPLOAD_PATH.match(
            scope["path"]
        ):
            max_size = self.anonymous_max_size
            too_large = _too_large(max_size)
        elif any(pattern.match(scope["path"]) for pattern in self.own_limit_paths):
            await self.app(scope, receive, send)
            return
        else:
            max_size = self.max_size
            too_large = _too_large(max_size)

        await _with_body_limit(
            self.app, scope, receive, send, max_size=max_size, too_large=too_large
        )
