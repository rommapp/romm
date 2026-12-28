import asyncio
import logging.config
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.authentication import AuthenticationMiddleware
from startup import main

import endpoints.sockets.activity  # noqa
import endpoints.sockets.devices  # noqa
import endpoints.sockets.logs  # noqa
import endpoints.sockets.scan  # noqa
import endpoints.sockets.sync  # noqa
import islands.netplay.endpoints.sockets  # noqa
from config import (
    DEV_HOST,
    DEV_PORT,
    DISABLE_CSRF_PROTECTION,
    IS_PYTEST_RUN,
    MAX_ASSET_UPLOAD_SIZE_BYTES,
    MAX_SOCKET_MESSAGE_BYTES,
    OIDC_ENABLED,
    ROM_PATCHER_MAX_FILE_SIZE_BYTES,
    ROMM_AUTH_SECRET_KEY,
    ROMM_CORS_ALLOWED_ORIGINS,
    ROMM_SESSION_SECURE_COOKIE,
    cors_allow_credentials,
)
from endpoints.activity import router as activity_router
from endpoints.app_data import pinned_router as app_data_pinned_router
from endpoints.app_data import router as app_data_router
from endpoints.audit_events import router as audit_events_router
from endpoints.auth import router as auth_router
from endpoints.client_tokens import router as client_tokens_router
from endpoints.collections import router as collections_router
from endpoints.configs import router as configs_router
from endpoints.device import router as device_router
from endpoints.device.auth import router as device_auth_router
from endpoints.error_handlers import add_error_handlers
from endpoints.export import router as export_router
from endpoints.feeds import router as feeds_router
from endpoints.firmware import router as firmware_router
from endpoints.heartbeat import router as heartbeat_router
from endpoints.logs import router as logs_router
from endpoints.memory_cards import router as memory_cards_router
from endpoints.notifications import router as notifications_router
from endpoints.permissions import router as permissions_router
from endpoints.platform import router as platform_router
from endpoints.play_sessions import router as play_sessions_router
from endpoints.recommendations import router as recommendations_router
from endpoints.roms import router as rom_router
from endpoints.saves import router as saves_router
from endpoints.screenshots import router as screenshots_router
from endpoints.search import router as search_router
from endpoints.states import router as states_router
from endpoints.stats import router as stats_router
from endpoints.sync import router as sync_router
from endpoints.tasks import router as tasks_router
from endpoints.user import router as user_router
from handler.activity_handler import activity_handler
from handler.auth.constants import SESSION_COOKIE_NAME
from handler.auth.hybrid_auth import HybridAuthBackend
from handler.auth.middleware.csrf_middleware import CSRFMiddleware
from handler.auth.middleware.redis_session_middleware import RedisSessionMiddleware
from handler.filesystem.app_data_handler import APP_DATA_MAX_VALUE_BYTES
from handler.middleware.upload_size_middleware import (
    MAX_SYNC_MANIFEST_BYTES,
    BodySizeLimitMiddleware,
    UploadSizeLimitMiddleware,
)
from handler.socket_handler import netplay_socket_handler, socket_handler
from islands.music.endpoints.playlists import router as music_playlists_router
from islands.music.endpoints.tracks import router as music_router
from islands.netplay.endpoints.rooms import router as netplay_router
from islands.notification_channels.endpoints.channels import (
    router as notification_channels_router,
)
from islands.snapshots.endpoints.channels import router as channels_router
from islands.snapshots.endpoints.snapshots import router as snapshots_router
from islands.streaming.endpoints import router as streaming_router
from islands.streaming.responses import SOCKET_PAYLOADS as STREAMING_SOCKET_PAYLOADS
from islands.streaming.session_store import start_restart_grace
from logger.formatter import LOGGING_CONFIG
from utils import get_version
from utils.context import (
    ctx_httpx_client,
    initialize_context,
    set_context_middleware,
)
from utils.memory_cards import MEMORY_CARD_MAX_BYTES
from utils.openapi import publish_socket_payloads
from utils.sentry import init_sentry

logging.config.dictConfig(LOGGING_CONFIG)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    async with initialize_context():
        app.state.httpx_client = ctx_httpx_client.get()
        await start_restart_grace()

        # Relay backend log lines to admin Socket.IO clients in real time.
        log_forwarder_task: asyncio.Task[None] | None = None
        if not IS_PYTEST_RUN:
            from endpoints.sockets.logs import start_log_forwarder

            log_forwarder_task = asyncio.create_task(start_log_forwarder())

        try:
            yield
        finally:
            await activity_handler.flush_refresh()
            if log_forwarder_task is not None:
                log_forwarder_task.cancel()
                # Await the cancellation so the forwarder's cleanup (pubsub
                # close, lock release) finishes before shutdown completes.
                with suppress(asyncio.CancelledError):
                    await log_forwarder_task


init_sentry()

API_DESCRIPTION = """\
Each route lists the errors it can return. A few come from middleware that runs
before any route, so the routes don't list them:

- **403**: a request that changes data does not send the token from the
  `romm_csrftoken` cookie in the `x-csrftoken` header. A request that signs in
  with a Bearer or Basic `Authorization` header and has no signed-in session is
  exempt, and so are the token routes such as `/api/token`.
- **400** or **413**: an upload to `/api/saves`, `/api/states`, `/api/screenshots`,
  `/api/snapshots`, `/api/sync/retroarch`, `/api/memory-cards` or
  `/api/users/me/appdata` has a
  `Content-Length` header that is not a number (400), or a body larger than the
  server allows (413).
- **401** or **413**: a body over 64 KiB without valid credentials (401), or one over
  1 MiB (8 MiB on `/api/sync/negotiate`) on a route that takes no files (413).
- **400** or **413**: a form with more than 100 text fields or a field over 1 MiB
  (400), or with more than 2 MiB of text in all (413). Files don't count.
"""

app = FastAPI(
    title="RomM API",
    description=API_DESCRIPTION,
    version=get_version(),
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url="/api/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ROMM_CORS_ALLOWED_ORIGINS,
    allow_credentials=cors_allow_credentials(ROMM_CORS_ALLOWED_ORIGINS),
    allow_methods=["*"],
    allow_headers=["*"],
    # App data clients read the ETag to send it back in If-Match.
    expose_headers=["ETag"],
)

# Bounds asset upload requests before their multipart body is spooled to disk
app.add_middleware(
    UploadSizeLimitMiddleware,
    max_size=MAX_ASSET_UPLOAD_SIZE_BYTES,
    paths=[
        re.compile(r"^/api/saves"),
        re.compile(r"^/api/states"),
        re.compile(r"^/api/screenshots"),
        re.compile(r"^/api/snapshots"),
        re.compile(r"^/api/sync/retroarch"),
        re.compile(r"^/api/roms/\d+/?$"),
        re.compile(r"^/api/collections"),
        re.compile(r"^/api/users/\d+/?$"),
    ],
)

# Memory cards are bounded by what a broker will take, which is lower than the
# asset ceiling. Bounding them here too keeps a card the endpoint would refuse
# from being spooled to disk in full first.
app.add_middleware(
    UploadSizeLimitMiddleware,
    max_size=min(MEMORY_CARD_MAX_BYTES, MAX_ASSET_UPLOAD_SIZE_BYTES),
    paths=[re.compile(r"^/api/memory-cards")],
)

app.add_middleware(
    UploadSizeLimitMiddleware,
    max_size=APP_DATA_MAX_VALUE_BYTES,
    paths=[re.compile(r"^/api/users/me/appdata/")],
)

app.add_middleware(
    UploadSizeLimitMiddleware,
    max_size=ROM_PATCHER_MAX_FILE_SIZE_BYTES,
    paths=[re.compile(r"^/api/roms/\d+/patch/?$")],
)

app.add_middleware(
    UploadSizeLimitMiddleware,
    max_size=MAX_SYNC_MANIFEST_BYTES,
    paths=[re.compile(r"^/api/sync/negotiate/?$")],
)

# Last, so it runs before the limits above and turns away a signed-out caller.
app.add_middleware(BodySizeLimitMiddleware)

if not IS_PYTEST_RUN and not DISABLE_CSRF_PROTECTION:
    # CSRF protection (except endpoints listed in exempt_urls)
    app.add_middleware(
        CSRFMiddleware,
        cookie_name="romm_csrftoken",
        secret=ROMM_AUTH_SECRET_KEY,
        cookie_secure=ROMM_SESSION_SECURE_COOKIE,
        cookieless_urls=[re.compile(r"^/api/heartbeat/live$")],
        exempt_urls=[
            re.compile(r"^/api/token.*"),
            re.compile(r"^/api/client-tokens/exchange"),
            re.compile(r"^/api/client-tokens/pair/.+/status"),
            re.compile(r"^/api/auth/device/init/?$"),
            re.compile(r"^/api/auth/device/token/?$"),
            re.compile(r"^/ws"),
            re.compile(r"^/netplay"),
        ],
    )

# Handles both basic and oauth authentication
app.add_middleware(
    AuthenticationMiddleware,
    backend=HybridAuthBackend(),
)

# Enables support for sessions on requests
app.add_middleware(
    RedisSessionMiddleware,
    session_cookie=SESSION_COOKIE_NAME,
    same_site="lax" if OIDC_ENABLED else "strict",
    https_only=ROMM_SESSION_SECURE_COOKIE,
)

# Sets context vars in request-response cycle
app.middleware("http")(set_context_middleware)

add_error_handlers(app)

app.include_router(heartbeat_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(activity_router, prefix="/api")
app.include_router(audit_events_router, prefix="/api")
app.include_router(user_router, prefix="/api")
app.include_router(app_data_router, prefix="/api")
app.include_router(app_data_pinned_router, prefix="/api")
app.include_router(client_tokens_router, prefix="/api")
app.include_router(notifications_router, prefix="/api")
app.include_router(notification_channels_router, prefix="/api")
app.include_router(device_router, prefix="/api")
app.include_router(device_auth_router, prefix="/api")
app.include_router(play_sessions_router, prefix="/api")
app.include_router(platform_router, prefix="/api")
app.include_router(rom_router, prefix="/api")
app.include_router(recommendations_router, prefix="/api")
app.include_router(music_router, prefix="/api")
app.include_router(music_playlists_router, prefix="/api")
app.include_router(search_router, prefix="/api")
app.include_router(saves_router, prefix="/api")
app.include_router(states_router, prefix="/api")
app.include_router(snapshots_router, prefix="/api")
app.include_router(channels_router, prefix="/api")
app.include_router(sync_router, prefix="/api")
app.include_router(tasks_router, prefix="/api")
app.include_router(feeds_router, prefix="/api")
app.include_router(configs_router, prefix="/api")
app.include_router(stats_router, prefix="/api")
app.include_router(logs_router, prefix="/api")
app.include_router(screenshots_router, prefix="/api")
app.include_router(firmware_router, prefix="/api")
app.include_router(collections_router, prefix="/api")
app.include_router(export_router, prefix="/api")
app.include_router(netplay_router, prefix="/api")
app.include_router(permissions_router, prefix="/api")
app.include_router(memory_cards_router, prefix="/api")
app.include_router(streaming_router, prefix="/api")

app.mount("/ws", socket_handler.socket_app)
app.mount("/netplay", netplay_socket_handler.socket_app)

publish_socket_payloads(app, STREAMING_SOCKET_PAYLOADS)


# NOTE: This code is only executed when running the application directly,
# not by deployments using gunicorn.
if __name__ == "__main__":
    import alembic.config

    # Run migrations
    alembic.config.main(argv=["upgrade", "head"])

    # Run startup tasks
    asyncio.run(main())

    # Run application
    uvicorn.run(
        "main:app",
        host=DEV_HOST,
        port=DEV_PORT,
        reload=True,
        access_log=False,
        ws_max_size=MAX_SOCKET_MESSAGE_BYTES,
    )
