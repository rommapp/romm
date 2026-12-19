"""What a player sees before starting: the streaming config, state picks and joinable sessions."""

import asyncio
import contextvars
import functools
from collections.abc import Awaitable, Callable, Hashable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import Query, Request, status

from decorators.auth import protected_route
from handler.auth.constants import Scope
from handler.database import (
    db_state_handler,
    db_user_handler,
)
from islands.streaming.config import (
    ResolvedContainer,
    containers_by_key,
    emulator_labels,
    first_claim_targets,
    streaming_enabled,
)
from islands.streaming.containers import webstation
from islands.streaming.endpoints.shared import (
    streamable_rom,
)
from islands.streaming.responses import (
    JoinableSessionSchema,
    JoinableSessionsResponse,
    SlotCapabilitiesSchema,
    StreamingConfigSchema,
    StreamingContainerSchema,
    StreamStatePicksSchema,
)
from islands.streaming.session_store import (
    iter_live_sessions,
)
from islands.streaming.sessions import access
from islands.streaming.sync import saves, states
from utils.router import APIRouter, RomIdPath

router = APIRouter()


def _joinable_container_label(
    grouped: dict[str, list[ResolvedContainer]], container_key: str
) -> str | None:
    """What to call the box a joinable session runs on. The container's own
    label, not the per-platform one: the row names a container, not a game."""
    entries = grouped.get(container_key)
    if not entries:
        return None
    return entries[0].container_label or entries[0].label


# One check per platform; past this many, a config waits a second timeout.
_CONFIG_CHECK_THREADS = 64


# Shared by every request, so overlapping page loads hold no more threads than one.
_config_pool = ThreadPoolExecutor(
    _CONFIG_CHECK_THREADS, thread_name_prefix="streaming-config"
)


_config_checks: dict[Hashable, asyncio.Future[Any]] = {}


def _shared_check[T](key: Hashable, fn: Callable[..., T], *args: Any) -> Awaitable[T]:
    """Run `fn` in the config pool, or join the run already asking the same."""
    loop = asyncio.get_running_loop()
    pending = _config_checks.get(key)
    # A run on another loop (a closed test client's) can't be awaited here.
    if pending is None or pending.get_loop() is not loop:
        call = functools.partial(contextvars.copy_context().run, fn, *args)
        pending = loop.run_in_executor(_config_pool, call)
        _config_checks[key] = pending
        pending.add_done_callback(functools.partial(_forget_check, key))
    # So a caller that leaves doesn't cancel the run the others wait on.
    return asyncio.shield(pending)


def _forget_check(key: Hashable, done: asyncio.Future[Any]) -> None:
    if _config_checks.get(key) is done:
        del _config_checks[key]


def _check_key(kind: str, c: ResolvedContainer) -> Hashable:
    return (kind, c.key, c.platform, c.emulator, c.core, c.experimental_cores)


@protected_route(router.get, "/config", [Scope.ROMS_READ])
async def get_config(request: Request) -> StreamingConfigSchema:
    """Return streaming configuration to the frontend"""
    # The frontend hides every streaming surface on `enabled`.
    if streaming_enabled() and not access.can_see_streaming(request):
        return StreamingConfigSchema(
            enabled=False, containers=[], emulator_labels=emulator_labels()
        )
    # One row per platform: a pool is a backend concern, the frontend picks a
    # platform and the claim decides which container serves it.
    # The record carries the platform's label and capabilities, so a
    # platform hidden from this caller must not be listed here either.
    visible = [
        c
        for c in first_claim_targets()
        if access.platform_is_visible(request, c.platform)
    ]
    # All at once, so a silent broker costs one timeout.
    specs = await asyncio.gather(*(_import_spec(c) for c in visible))
    safe_containers: list[StreamingContainerSchema] = []
    for c, spec in zip(visible, specs, strict=True):
        safe_containers.append(
            StreamingContainerSchema(
                platform=c.platform,
                host=c.host,
                label=c.label,
                # Ship slot capabilities so the frontend selector reads them
                # instead of keeping its own hardcoded per-platform copy.
                capabilities=SlotCapabilitiesSchema(**c.capabilities),
                # State namespace for this container, so the frontend can
                # filter the resume picker the same way hydration filters.
                emulator=c.emulator,
                # Whether this container syncs whole memory cards, so the
                # frontend only offers the card picker where it applies.
                supports_memory_cards=c.memory_card_sync,
                # Whether an older save archive still lands here, so the frontend
                # only offers the save picker where a pick means something.
                supports_save_picker=c.supports_save_picker,
                # A state's paired archive is not restored where this is set.
                resumes_from_archive=c.resumes_from_archive,
                # Whether the in-game Save and Load buttons reach a broker that
                # honours them, which an exit-state emulator's does not.
                supports_live_states=c.supports_live_states,
                # So the picker only offers a foreign pick the claim will take.
                import_kinds=spec.pickable_kinds() if spec is not None else [],
            )
        )

    return StreamingConfigSchema(
        enabled=streaming_enabled(),
        containers=safe_containers,
        emulator_labels=emulator_labels(),
    )


def _import_spec(c: ResolvedContainer) -> Awaitable[webstation.ImportSpec | None]:
    return _shared_check(
        _check_key("spec", c), webstation.import_spec, c, c.emulator, c.platform
    )


@protected_route(
    router.get,
    "/states/{rom_id}",
    [Scope.ROMS_READ, Scope.ASSETS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, or no container serves its platform."
        },
    },
)
async def get_state_picks(
    request: Request, rom_id: RomIdPath
) -> StreamStatePicksSchema:
    """The ROM's states the resume picker offers, checked as the claim checks a
    pick, and the save channel a launch with no pick boots."""
    rom, candidates = streamable_rom(request, rom_id)
    # The claim validates the pick against the pool's first container too.
    c = candidates[0]
    spec, core, shared = await asyncio.gather(
        _import_spec(c),
        _shared_check(_check_key("core", c), states.state_core_for, c),
        asyncio.to_thread(
            db_state_handler.get_rom_shared_states,
            rom_id=rom.id,
            user_id=request.user.id,
        ),
    )
    picks = states.state_picks(
        shared,
        c.emulator,
        core,
        imports_states=spec is not None and spec.resume_slot() is not None,
    )
    # route-errors: ignore, the broker's answer is passed in, so it is never asked.
    default_channel_id = await asyncio.to_thread(
        saves.default_lane_id,
        request.user.id,
        rom.id,
        c,
        imports_raw=spec is not None and spec.accepts("save"),
    )
    return StreamStatePicksSchema(
        **picks._asdict(), default_channel_id=default_channel_id
    )


@protected_route(router.get, "/sessions/joinable", [Scope.ROMS_READ])
async def list_joinable_sessions(
    request: Request,
    rom_id: int | None = Query(default=None, ge=1),
) -> JoinableSessionsResponse:
    """Active multiplayer sessions any user may ask to join.

    Deliberately not admin-gated, unlike GET /sessions: it exposes only
    sessions whose host opted into multiplayer at launch, and only the fields
    a Join button needs. Sessions the caller is already hosting are left out.
    """
    if not access.can_join_streaming(request):
        return JoinableSessionsResponse(sessions=[])

    grouped = containers_by_key()

    sessions: list[JoinableSessionSchema] = []
    async for container_key, s in iter_live_sessions():
        if rom_id is not None and s.get("rom_id") != rom_id:
            continue
        joinable, rom = access.joinable_session_rom(request, s)
        if not joinable:
            continue

        user_id = s.get("user_id")
        host = db_user_handler.get_user(user_id) if user_id is not None else None
        sessions.append(
            JoinableSessionSchema(
                container=container_key,
                label=_joinable_container_label(grouped, container_key),
                platform=s.get("platform"),
                rom_id=s.get("rom_id"),
                rom_name=s.get("rom_name"),
                host_username=host.username if host else None,
                claimed_at=s.get("claimed_at"),
                # Enough of the ROM to draw a cover tile without a second
                # request per session.
                platform_id=rom.platform_id if rom else None,
                platform_display_name=rom.platform_display_name if rom else None,
                path_cover_small=rom.path_cover_small if rom else None,
                path_cover_large=rom.path_cover_large if rom else None,
                url_cover=rom.url_cover if rom else None,
            )
        )
    return JoinableSessionsResponse(sessions=sessions)
