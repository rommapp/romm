"""Admin views of every container and session, and the force-release sweep."""

import asyncio

from fastapi import HTTPException, Query, Request, status

from decorators.auth import protected_route
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    is_scoped_admin,
)
from handler.database import (
    db_user_handler,
)
from islands.streaming.config import (
    container_for_session,
    container_names,
    containers_by_key,
    streaming_enabled,
)
from islands.streaming.containers import commands
from islands.streaming.notices import record_termination
from islands.streaming.responses import (
    AdminContainerSchema,
    AdminContainersResponse,
    AdminSessionSchema,
    AdminSessionsResponse,
    ContainerSessionSchema,
    ForceReleaseResponse,
)
from islands.streaming.session_store import (
    get_session,
    iter_live_sessions,
    iter_session_keys,
    release_own_session,
    session_is_desktop,
)
from islands.streaming.sessions import lifecycle
from logger.logger import log
from utils.router import APIRouter

router = APIRouter()


@protected_route(
    router.get,
    "/containers",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The caller is not an admin."}
    },
)
async def list_containers(request: Request) -> AdminContainersResponse:
    """Admin view, one row per configured container with whatever it is running.

    One row per container rather than per platform: a container serves many
    platforms but hosts one session, so the platform rows the frontend gets
    from `/streaming/config` are the wrong unit for operating the fleet.
    """
    if not is_scoped_admin(request, Scope.USERS_READ):
        raise HTTPException(status_code=403, detail="Forbidden")

    containers: list[AdminContainerSchema] = []
    names = container_names()
    for container_key, entries in containers_by_key().items():
        first = entries[0]
        held = await get_session(container_key) if container_key else None
        # A drain marker holds the key with no owner. Reported as its own state
        # rather than as a session, since there is nobody to name or release.
        draining = bool(held and held.get("draining"))
        session = None if draining else held
        user_id = session.get("user_id") if session else None
        user = db_user_handler.get_user(user_id) if isinstance(user_id, int) else None
        containers.append(
            AdminContainerSchema(
                container=container_key,
                name=names.get(container_key, ""),
                label=first.container_label or first.label,
                host=first.host,
                platforms=[e.platform for e in entries],
                supports_desktop=first.protocol.supports_desktop,
                # A container whose host has no scheme has an empty key and can
                # never be claimed, so surface it rather than listing it as idle.
                configured=bool(container_key),
                draining=draining,
                session=(
                    ContainerSessionSchema(
                        platform=session.get("platform"),
                        rom_id=session.get("rom_id"),
                        rom_name=session.get("rom_name"),
                        desktop=session_is_desktop(session),
                        claimed_at=session.get("claimed_at"),
                        user_id=user_id,
                        username=user.username if user else None,
                    )
                    if session
                    else None
                ),
            )
        )
    return AdminContainersResponse(enabled=streaming_enabled(), containers=containers)


@protected_route(
    router.get,
    "/sessions",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The caller is not an admin."}
    },
)
async def list_sessions(request: Request) -> AdminSessionsResponse:
    """Admin view, active sessions across all configured containers.

    Entries carry the platform the session was claimed under so an admin
    client can release one through `DELETE /sessions/{platform}`.
    """
    if not is_scoped_admin(request, Scope.USERS_READ):
        raise HTTPException(status_code=403, detail="Forbidden")

    grouped = containers_by_key()

    sessions: list[AdminSessionSchema] = []
    async for container_key, s in iter_live_sessions():
        container = container_for_session(grouped, container_key, s.get("platform"))
        user_id = s.get("user_id")
        user = db_user_handler.get_user(user_id) if user_id is not None else None
        sessions.append(
            AdminSessionSchema(
                container=container_key,
                label=container.label if container else None,
                platform=s.get("platform"),
                rom_id=s.get("rom_id"),
                rom_name=s.get("rom_name"),
                desktop=session_is_desktop(s),
                claimed_at=s.get("claimed_at"),
                user_id=user_id,
                username=user.username if user else None,
            )
        )
    return AdminSessionsResponse(sessions=sessions)


@protected_route(
    router.delete,
    "/sessions",
    [Scope.ROMS_USER_WRITE],
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The caller is not an admin."}
    },
)
async def force_release_all(
    request: Request,
    reason: str | None = Query(
        default=None,
        max_length=200,
        description="Why the sessions are ending. Every displaced player sees this text, with the admin's name.",
    ),
) -> ForceReleaseResponse:
    """Admin, force-release all active sessions.

    `reason` is surfaced to every displaced player alongside the admin's name.
    """
    if not is_scoped_admin(request, Scope.USERS_WRITE):
        raise HTTPException(status_code=403, detail="Forbidden")

    # Map container keys back to configs so each broker can be told to stop -
    # deleting only the Redis keys would leave the games running.
    grouped = containers_by_key()

    # route-errors: ignore, the gather below logs each teardown's error instead of raising it.
    async def _teardown(container_key: str) -> None:
        session = await get_session(container_key)
        container = container_for_session(
            grouped, container_key, session.get("platform") if session else None
        )
        if session is None:
            # The row went between the scan and the read; stop the emulator
            # anyway rather than leave it running.
            if container is not None:
                await asyncio.to_thread(commands.stop, container)
            return
        if container is None:
            # The config is gone, so there is nothing to stop. Still tell the
            # player why the stream vanished, and free the key.
            try:
                await record_termination(
                    session,
                    container_key,
                    ended_by=request.user.username,
                    reason=reason,
                    ended_by_user_id=request.user.id,
                )
                await lifecycle.close_session_record(container_key, session)
            finally:
                await release_own_session(container_key, session)
            return
        # Same teardown as releasing one session from the admin panel, without
        # waiting on a swap: it checks the claim before laying the next game.
        proceed, token = await lifecycle.drain_for_teardown(container_key, session)
        if not proceed:
            return
        await lifecycle.teardown_released_session(
            container,
            session,
            container_key,
            container.platform,
            token=token,
            acting_user_id=request.user.id,
            acting_username=request.user.username,
            reason=reason,
        )

    released = []
    teardowns = []
    async for container_key in iter_session_keys():
        # A drain marker is a teardown already running: it hands the container
        # back once the exit state is out of it, and cutting that short would
        # lose the state and free the container mid-pull.
        marker = await get_session(container_key)
        if marker is not None and marker.get("draining"):
            continue
        released.append(container_key)
        teardowns.append(_teardown(container_key))

    # Tear down concurrently so one slow or stuck broker cannot serialize the
    # whole sweep behind its timeout.
    results = await asyncio.gather(*teardowns, return_exceptions=True)
    for container_key, result in zip(released, results, strict=False):
        if isinstance(result, BaseException):
            log.warning("force-release failed for %s, %s", container_key, result)

    log.info("all sessions force-released by admin, %s", released)
    return ForceReleaseResponse(status="released", platforms=released)
