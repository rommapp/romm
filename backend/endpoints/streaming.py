"""Streaming session routes.

Reads gate on ROMS_READ; anything that creates, controls or releases a session
gates on ROMS_USER_WRITE, matching the play-session routes. ROMS_USER_WRITE is
always-on for authenticated users, so this costs no real user anything, but it
is absent from READ_SCOPES -- which is all KIOSK_MODE hands an anonymous
visitor. Without it, kiosk visitors (who all share one synthetic user, so
session ownership cannot separate them) could claim sessions and overwrite
each other's save states.

On top of the scopes, the `streaming` permission grant decides who sees
streaming, joins a session (read) and starts one (read and write).
"""

import asyncio
import contextvars
import functools
import json
import secrets
import time
from collections.abc import Awaitable, Callable, Hashable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any, Literal, NamedTuple

from fastapi import BackgroundTasks, Body, HTTPException, Query, Request, status
from pydantic import Field

from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from endpoints.responses.streaming import (
    AdminContainerSchema,
    AdminContainersResponse,
    AdminSessionSchema,
    AdminSessionsResponse,
    ContainerBusyDetail,
    ContainerSessionSchema,
    DesktopSessionSchema,
    ForceReleaseResponse,
    JoinableSessionSchema,
    JoinableSessionsResponse,
    JoinedSessionSchema,
    LaunchingSessionSchema,
    LoadStateResponse,
    MemoryCardImportRequired,
    MemoryCardSummarySchema,
    MuteResponse,
    ReleaseSessionResponse,
    SaveAndExitResponse,
    SaveStateResponse,
    SessionStatusSchema,
    SlotCapabilitiesSchema,
    StreamingConfigSchema,
    StreamingContainerSchema,
    StreamStatePicksSchema,
    SwapCandidateSchema,
    SwapCandidatesResponse,
    SwapDiscResponse,
    SwapGameResponse,
    VolumeResponse,
)
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    get_rom_visibility_filter,
    is_scoped_admin,
    visible_rom_or_404,
)
from handler.database import (
    db_collection_handler,
    db_container_adoption_handler,
    db_rom_handler,
    db_state_handler,
    db_user_handler,
)
from handler.redis_handler import async_cache
from handler.streaming import (
    access,
    background,
    broker,
    commands,
    game_swap,
    imports,
    languages,
    launch,
    lifecycle,
    memory_cards,
    saves,
    states,
    webstation,
)
from handler.streaming.capabilities import (
    MAX_SLOT,
    PlatformCapabilities,
    slot_capabilities,
)
from handler.streaming.config import (
    CONTAINER_NAME_MAX_LENGTH,
    ResolvedContainer,
    configured_emulator,
    container_for_session,
    container_names,
    containers_by_key,
    containers_for_platform,
    emulator_labels,
    first_claim_targets,
    streaming_enabled,
)
from handler.streaming.notices import record_termination
from handler.streaming.protocol import room_url_on
from handler.streaming.session_store import (
    STREAMING_SESSION_DRAIN_SECONDS,
    STREAMING_SESSION_TTL_SECONDS,
    StreamingSession,
    StreamingSessionContended,
    claim_drain_marker,
    claim_gate,
    clear_termination,
    get_abandoned_session,
    get_live_session,
    get_session,
    get_termination,
    hold_session_claim,
    iter_live_sessions,
    iter_session_keys,
    mutate_session,
    refresh_session,
    release_own_session,
    same_claim,
    session_disc_id,
    session_is_desktop,
    session_is_stale,
    session_platform_matches,
    session_redis_key,
    set_session_disc,
    stamp_launched,
)
from logger.logger import log
from models.assets import MemoryCard, MemoryCardVersion, Save, State
from models.collection import Collection
from models.rom import Rom
from utils.m3u import disc_files, playlist_files
from utils.router import APIRouter, RomIdPath

router = APIRouter(prefix="/streaming", tags=["streaming"])


class ClaimStreamingSessionRequest(BaseModel):
    rom_id: Annotated[int, Field(ge=1)]
    # Optional state to resume from: the backend pushes its file to the broker
    # before launch and the broker loads its slot once the game is up. Must be
    # the claiming user's own state or a public one shared by another user.
    state_id: Annotated[int, Field(ge=1)] | None = None
    # Optional save archive to restore, the claiming user's own on this ROM.
    # Omitted = the newest one for the container's emulator.
    save_id: Annotated[int, Field(ge=1)] | None = None
    # Optional memory card to mount (whole-card sync containers only). Omitted =
    # the user's most-recently-used card for the emulator, or a fresh one on
    # first play. Must be one the claiming user owns.
    memory_card_id: Annotated[int, Field(ge=1)] | None = None
    # Answer to the one-time import prompt on a container whose pre-existing
    # card has never been adopted. "adopt" keeps it, "discard" wipes it, and
    # "discard" doubles as the override for a card that could not be read.
    card_import: Literal["adopt", "discard"] | None = None
    # Optional disc of a multi-disc set to start on, one of its playlist entries.
    disc_file_id: Annotated[int, Field(ge=1)] | None = None
    # Decided on the launch screen and fixed for the session. True advertises
    # the session on GET /sessions/joinable and tells the room to show its
    # comms surface while the host is still alone.
    multiplayer: bool = False


class SaveAndExitRequest(BaseModel):
    # 0 leaves the slot to the broker's own exit save. Anything else is a
    # coarse union bound here and the exact per-platform ceiling in the route.
    slot: Annotated[int, Field(ge=0, le=MAX_SLOT)] = 0
    wait: bool = True


class VolumeRequest(BaseModel):
    level: Annotated[int, Field(ge=0, le=100)]


class MuteRequest(BaseModel):
    mute: bool | None = None  # None = toggle, True/False = explicit set


class SaveStateRequest(BaseModel):
    # Coarse union bound (widest is the autosave slot); the route validates the
    # exact per-platform ceiling with _assert_valid_slot.
    slot: Annotated[int, Field(ge=1, le=MAX_SLOT)] = 1


class SwapDiscRequest(BaseModel):
    file_id: Annotated[int, Field(ge=1)]


class SwapGameRequest(BaseModel):
    rom_id: Annotated[int, Field(ge=1)]
    # Optional state of the next game to resume from, validated as a claim's.
    state_id: Annotated[int, Field(ge=1)] | None = None
    # The slot the outgoing game's state is saved into; 0 is the broker's own.
    slot: Annotated[int, Field(ge=0, le=MAX_SLOT)] = 0


class LoadStateRequest(BaseModel):
    # Coarse union bound (widest is the autosave slot); the route validates the
    # exact per-platform ceiling with _assert_valid_slot.
    slot: Annotated[int, Field(ge=1, le=MAX_SLOT)] = 1


CLAIMED_AT_MAX_LENGTH = 64

# Errors from resolving the claim a session route acts on.
_CLAIM_ERRORS: dict[int | str, dict[str, Any]] = {
    status.HTTP_403_FORBIDDEN: {
        "description": "Another user holds the session, and the caller is not an admin."
    },
    status.HTTP_404_NOT_FOUND: {
        "description": "No container with the given key serves this platform."
    },
    status.HTTP_409_CONFLICT: {
        "description": "Several sessions are active on the platform, none of them belonging to the admin caller, and the request names no container."
    },
}
_CONTROL_NOT_FOUND = {
    "description": "No session on this platform matches the request, or no container with the given key serves the platform."
}

# A claim is named by its container and the stamp it was taken at.
ContainerQuery = Annotated[
    str | None,
    Query(
        alias="container",
        max_length=CONTAINER_NAME_MAX_LENGTH,
        description=(
            "The key of the container, as returned when the session was"
            " claimed. Required for a desktop session or a container outside"
            " the platform's first pool. If left out, the server picks your own"
            " game session in that pool, or for an admin the only other active"
            " session. It returns 409 if more than one session matches."
        ),
    ),
]
ClaimedAtQuery = Annotated[
    str | None,
    Query(
        max_length=CLAIMED_AT_MAX_LENGTH,
        description=(
            "The `claimed_at` value returned when the session was claimed. The"
            " request is ignored if another claim has replaced it. Omit it to"
            " act on whatever is running."
        ),
    ),
]


class DesktopStreamingSessionRequest(BaseModel):
    # The container to open, by the name or key GET /streaming/containers
    # reports. Named rather than pooled: an admin configuring a container
    # needs that one, not whichever is free.
    container: Annotated[str, Field(min_length=1, max_length=CONTAINER_NAME_MAX_LENGTH)]


def platform_capabilities(platform: str) -> PlatformCapabilities:
    """Save-state and disc capabilities for a platform, resolved through
    whichever emulator a container is configured to serve it with."""
    return slot_capabilities(platform, configured_emulator(platform))


def _assert_valid_slot(platform: str, slot: int) -> None:
    """Reject a slot the platform does not expose before hitting the broker."""
    caps = platform_capabilities(platform)
    valid = 1 <= slot <= caps["max_slots"]
    if caps["has_autosave"] and slot == caps["autosave_slot"]:
        valid = True
    if not valid:
        raise HTTPException(
            status_code=422,
            detail=f"Slot {slot} is not available for platform '{platform}'",
        )


def _swappable_disc_file_ids(rom: Rom) -> set[int]:
    """The rom files that are valid swap targets: the ROM's playlist entries."""
    return {f.id for f in playlist_files(rom.files)}


async def _session_status(
    platform: str,
    request: Request,
    candidates: list[ResolvedContainer] | None = None,
    *,
    include_desktop: bool = False,
    claimed_at: str | None = None,
) -> dict[str, Any]:
    """Whether the caller holds this platform's session among `candidates` (its
    first pool by default) and, if not, why it ended, read-only so safe to poll."""
    if candidates is None:
        candidates = containers_for_platform(platform)
    if not candidates:
        raise HTTPException(
            status_code=404,
            detail=f"No streaming container configured for platform '{platform}'",
        )
    found = await access.find_session_for_user(
        candidates,
        request.user.id,
        platform=platform,
        include_desktop=include_desktop,
        claimed_at=claimed_at,
    )
    if found is not None:
        container, _, session = found
        status: dict[str, Any] = {
            "status": "active",
            "platform": platform,
            # The room the launch answered with, so a tab that missed the
            # launch-ready push can enter the stream off a poll.
            "host": session.get("host"),
            "core": session.get("core"),
            "core_tier": session.get("core_tier"),
        }
        # An activate that has not returned yet leaves no launched_at behind.
        # Gating the broker round trip on it keeps this route pure Redis for
        # the rest of the session, which is the part that gets polled forever.
        if (
            session.get("launched_at") is None
            and container.protocol.reports_launch_phase
        ):
            status["extraction_phase"] = await asyncio.to_thread(
                webstation.launch_phase, container
            )
        return status
    # The tombstone is keyed per container, so with a pool the caller's notice
    # can sit under any of them, and another claim's is not the answer.
    termination = None
    for candidate in candidates:
        notice = await get_termination(candidate.key, request.user.id)
        if notice is not None and access.session_in_scope(
            notice, platform, include_desktop, claimed_at
        ):
            termination = notice
            break
    return {
        "status": "ended",
        "platform": platform,
        "termination": termination,
    }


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


def _streamable_rom(
    request: Request, rom_id: int
) -> tuple[Rom, list[ResolvedContainer]]:
    """The ROM and the containers serving its platform, or else a 404 (the same one
    for a hidden ROM, so its id can't launch it)."""
    rom = visible_rom_or_404(request, db_rom_handler.get_rom(rom_id), "ROM not found")
    platform = rom.platform_slug
    candidates = containers_for_platform(platform)
    if not candidates:
        raise HTTPException(
            status_code=404,
            detail=f"No streaming container configured for platform '{platform}'",
        )
    return rom, candidates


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
    pick."""
    rom, candidates = _streamable_rom(request, rom_id)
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
    return StreamStatePicksSchema(**picks._asdict())


async def _win_container(
    request: Request,
    candidates: list[ResolvedContainer],
    session: StreamingSession,
    platform: str,
) -> ResolvedContainer:
    """Reserve one of the platform's containers for this claim.

    Raises 409 when every one of them is held, with enough of the holder for
    the launch screen to say what the player is waiting on.
    """
    # Reserving is atomic per container, which is not enough on a pool: two
    # claims from one player would each read no session of their own and then
    # win a different member, leaving the second one unreachable. The gate
    # serializes them, so the loser reads the winner's session rather than a
    # free container. Held only across the reserve: once the session is on the
    # container key, a later claim's ownership check finds it.
    async with claim_gate(platform, request.user.id) as entered:
        if not entered:
            raise HTTPException(
                status_code=409,
                detail=ContainerBusyDetail(
                    message="You already have a session on this platform",
                    draining=False,
                    rom_name=None,
                    claimed_at=None,
                ).model_dump(),
            )
        return await _reserve_container(request, candidates, session, platform)


async def _reserve_container(
    request: Request,
    candidates: list[ResolvedContainer],
    session: StreamingSession,
    platform: str,
) -> ResolvedContainer:
    """Walk the platform's containers and claim the first one available."""
    # Status, heartbeat and release reach one session per platform, so a second
    # is unreachable. One elsewhere is no bar: its container fails the claim below.
    held = await access.find_session_for_user(
        candidates, request.user.id, platform=platform
    )
    if held is not None:
        own_container, _, mine = held
        if not session_is_stale(mine):
            raise HTTPException(
                status_code=409,
                detail=ContainerBusyDetail(
                    message="You already have a session on this platform",
                    draining=False,
                    rom_name=access.visible_rom_name(request, mine),
                    claimed_at=mine.get("claimed_at"),
                ).model_dump(),
            )
        # Their own session, abandoned. Take that container back rather than
        # rolling them onto a free one and stranding this one until its TTL.
        candidates = [own_container]

    async def try_claim(candidate: ResolvedContainer) -> bool:
        # SET NX is atomic: exactly one concurrent claim wins the key. The TTL
        # bounds how long an abandoned session (broker dead / backend crashed)
        # can hold the container; control calls and heartbeats refresh it.
        return bool(
            await async_cache.set(
                session_redis_key(candidate.key),
                json.dumps(session),
                nx=True,
                ex=STREAMING_SESSION_TTL_SECONDS,
            )
        )

    # Config order, first free wins.
    for candidate in candidates:
        if await try_claim(candidate):
            return candidate

    # Every container is held, but a holder may be long gone: a closed tab or a
    # crashed browser never sends a release, and the TTL alone would hold it for
    # hours. A stale heartbeat means abandoned, so tear that session down
    # (evacuating its card and crediting its playtime) and retry. Evicting
    # anyone is deferred until here so a pool never displaces a stale session
    # while another container sits idle. A drain marker is never taken over: an
    # exit still has the broker killing the emulator or the state coming out of
    # it, and the marker only outlives that work by _DRAIN_MARKER_TTL, since the
    # backend doing it is what refreshes it.
    deadline = time.monotonic() + lifecycle.ABANDONED_TEARDOWN_WAIT
    for candidate in candidates:
        existing = await get_abandoned_session(candidate.key)
        if existing is None:
            continue
        log.warning(
            "taking over stale session, platform=%s user_id=%s",
            platform,
            existing.get("user_id"),
        )
        # A container serves several platforms, so the swept session may be another
        # one's, and its state, saves and card belong to that platform's emulator.
        record = (
            container_for_session(
                containers_by_key(), candidate.key, existing.get("platform")
            )
            or candidate
        )
        if not await lifecycle.await_teardown_within_budget(
            record,
            candidate.key,
            existing,
            max(0.0, deadline - time.monotonic()),
            claimed_by=request.user.id,
        ):
            continue
        if await try_claim(candidate):
            return candidate

    # A drain marker names no holder, so the holder comes from a live session,
    # while `draining` still says a container is about to come free.
    snapshots: list[StreamingSession] = [
        snapshot or {}
        for snapshot in await asyncio.gather(
            *(get_session(candidate.key) for candidate in candidates)
        )
    ]
    draining = any(snapshot.get("draining") for snapshot in snapshots)
    no_holder: StreamingSession = {}
    holder = next(
        (
            snapshot
            for snapshot in snapshots
            if snapshot and not snapshot.get("draining")
        ),
        no_holder,
    )
    if draining:
        message = "The previous session is still shutting down, try again shortly"
    elif len(candidates) == 1:
        message = "Session in use"
    else:
        message = f"All {len(candidates)} containers for this platform are in use"
    raise HTTPException(
        status_code=409,
        detail=ContainerBusyDetail(
            message=message,
            draining=draining,
            rom_name=access.visible_rom_name(request, holder),
            claimed_at=holder.get("claimed_at"),
        ).model_dump(),
    )


@dataclass
class _ClaimUndo:
    """What `claim_session` releases if the claim fails before the launch."""

    session_key: str
    session: StreamingSession
    blank_card_id: int | None = None


class _ContainerCard(NamedTuple):
    """What a claim found in the container's own memory-card slot.

    `undecided` is False when the answer was already on record, which is every
    claim after the first one on a given container.
    """

    undecided: bool = False
    content: bytes | None = None


async def _probe_container_card(
    container: ResolvedContainer,
    card_import: Literal["adopt", "discard"] | None,
) -> _ContainerCard:
    """Read the card a container still holds, prompting when nobody has said
    what to do with it.

    A container that still holds someone's pre-existing card must not be wiped
    on a hunch. Probe once, then the caller records the answer so this never
    interrupts a claim again. Probed only by the claim winner, so a user who
    loses the race gets the 409 rather than a prompt describing the card of the
    player currently on the container. The caller releases the claim on any
    raise, so an abandoned dialog leaves no trace.
    """
    if (
        not container.memory_card_sync
        or db_container_adoption_handler.get_adoption(container.key) is not None
    ):
        return _ContainerCard()

    try:
        content = await asyncio.to_thread(memory_cards.fetch_card, container)
    except memory_cards.MemoryCardUnavailable as exc:
        # Unreadable is not empty, so the wipe needs the user's consent. Only
        # "discard" may override it: a card that was never captured cannot be
        # adopted, and pretending otherwise destroys it.
        log.warning("could not read the container memory card, %s", exc)
        if card_import == "discard":
            return _ContainerCard(undecided=True)
        if card_import is None:
            raise HTTPException(
                status_code=428,
                detail=MemoryCardImportRequired(
                    code="memory_card_import_required",
                    outcome="unreadable",
                    reason=memory_cards.CARD_UNREADABLE_REASON,
                ).model_dump(),
            ) from exc
        raise HTTPException(
            status_code=502, detail=memory_cards.CARD_IMPORT_FAILED_DETAIL
        ) from exc

    if content is None and card_import == "adopt":
        # The slot is empty now, so the import the user asked for cannot
        # happen. Abort without recording so the prompt fires again.
        log.warning("adopt requested but the container slot is empty")
        raise HTTPException(
            status_code=502, detail=memory_cards.CARD_IMPORT_FAILED_DETAIL
        )
    if content is not None and card_import is None:
        raise HTTPException(
            status_code=428,
            detail=MemoryCardImportRequired(
                code="memory_card_import_required",
                outcome="found",
                summary=MemoryCardSummarySchema(**memory_cards.summarize_card(content)),
            ).model_dump(),
        )
    return _ContainerCard(
        undecided=True, content=None if card_import == "discard" else content
    )


async def _settle_memory_card(
    request: Request,
    container: ResolvedContainer,
    undo: _ClaimUndo,
    card: MemoryCard | None,
    rom: Rom,
    probe: _ContainerCard,
) -> MemoryCard | None:
    """Return the card this session mounts."""
    if not container.memory_card_sync:
        return card

    if card is None:
        # Made only after the claim is won, so a lost race (409) leaves no orphan.
        card = memory_cards.create_blank_card(
            request.user.id, container.emulator, rom.platform_id
        )
        undo.blank_card_id = card.id
        undo.session["memory_card_id"] = card.id
        # Through mutate_session, not a plain SET: a force-release landing in
        # this window deletes the key, and writing it back whole would resurrect
        # a claim on a container whose emulator is already being stopped.
        try:
            await mutate_session(container.key, {"memory_card_id": card.id})
        except StreamingSessionContended:
            log.warning(
                "could not record card %s on session %s", card.id, container.key
            )

    if not probe.undecided:
        return card

    # Establish version 1 from the container's own card before hydrate runs, so
    # the hydrate that follows pushes the adopted card back rather than a blank.
    # An absent or discarded card is recorded too, so the prompt fires once and
    # a card that shows up later is treated as the container's, not the user's.
    if probe.content is not None:
        stored: MemoryCardVersion | None = None
        try:
            stored = await memory_cards.store_memory_card_version(
                request.user, card, probe.content
            )
        except Exception as exc:
            # Hydrate would wipe the container next, so a failed import must
            # abort rather than destroy the card it was asked to keep.
            log.exception("could not adopt the container memory card")
            raise HTTPException(
                status_code=502, detail=memory_cards.CARD_IMPORT_FAILED_DETAIL
            ) from exc
        if not stored and not memory_cards.adoption_already_stored(
            card.id, probe.content
        ):
            # Content-hash dedup matched an older version of this card, so no
            # version was created and hydrate would push whichever version is
            # latest over the container card. Abort instead.
            log.error(
                "adopted memory card matched an existing version of card %d", card.id
            )
            raise HTTPException(
                status_code=502, detail=memory_cards.CARD_IMPORT_FAILED_DETAIL
            )

    db_container_adoption_handler.add_adoption(
        container_key=container.key,
        outcome="adopt" if probe.content is not None else "discard",
        user_id=request.user.id,
    )
    return card


async def _hydrate_saves(
    request: Request,
    container: ResolvedContainer,
    rom: Rom,
    card: MemoryCard | None,
    save: Save | None = None,
    save_foreign: bool = False,
    import_state: State | None = None,
) -> imports.ImportHydration:
    """Put the player's save data on the container before the game reads it.

    Games read saves at boot, so unlike states this cannot be deferred to a
    background task.

    Returns:
        The container path of an uploaded archive (for the protocols that
        restore one as part of the launch), whether `import_state`
        specifically made it onto the container, and the native archive
        it restores.
    """
    if card is not None:
        # Whole-card sync: hydrate (or wipe to blank) is REQUIRED. If it fails
        # we cannot guarantee the container is isolated from the previous
        # player's card, so abort the claim rather than launch a leaky session.
        try:
            hydrated = await memory_cards.hydrate_card_to_broker(
                request.user.id, card, container
            )
        except Exception:
            log.exception("memory card hydration failed")
            hydrated = False
        if not hydrated:
            raise HTTPException(
                status_code=502, detail="Could not prepare the memory card"
            )

    if container.is_webstation:
        defaulted = save is None
        if defaulted:
            save, save_foreign = await asyncio.to_thread(
                saves.default_save, request.user.id, rom.id, container
            )
        if save_foreign or import_state is not None:
            # A synced memory card is not special-cased: the broker refuses it
            # with memcard_synced_separately.
            try:
                result = await imports.hydrate_import_archive(
                    request.user.id,
                    rom,
                    container,
                    save=save,
                    save_is_foreign=save_foreign,
                    state=import_state,
                    native_fallback=defaulted,
                )
            except Exception:
                log.exception("import archive hydration failed, continuing launch")
                result = imports.ImportHydration()
            if result.path is not None:
                return result._replace(
                    native_fallback=defaulted and save_foreign and import_state is None
                )
            if save_foreign and not defaulted:
                # A picked foreign save has no native side to fall back to.
                return imports.ImportHydration()
            if save_foreign:
                # The newest save didn't make it in, so the newest archive boots.
                save = None
            # Only the foreign part failed, so any native save still hydrates.
        # Restore runs inside activate on this protocol, so hydration only gets
        # the bytes onto the container and names the path activate restores.
        # Still runs under whole-card sync: the archive carries the state the
        # last session ended on, which the card does not.
        # Best-effort: a failed upload just means the container keeps its own.
        try:
            restored = await asyncio.to_thread(
                saves.restorable_for, request.user.id, rom.id, container, save
            )
            path = await saves.hydrate_saves_to_webstation(rom.id, container, restored)
            restored_id, restored_hash = saves.restored_ref(restored, path)
            return imports.ImportHydration(
                path, restored_save_id=restored_id, restored_save_hash=restored_hash
            )
        except Exception:
            log.exception("save hydration failed, continuing launch")
    elif card is None:
        # Legacy per-file save sync (containers without memory_card_sync).
        # Best-effort: a failed hydration just means the container keeps its own.
        try:
            await saves.hydrate_saves_to_broker(request.user.id, rom.id, container)
        except Exception:
            log.exception("save hydration failed, continuing launch")
    return imports.ImportHydration()


class _ResumePlan(NamedTuple):
    """How a launch puts the picked state back, worked out on the won container."""

    resume_slot: int | None
    # The archive the container resumes from would not carry the pick.
    state_off_archive: bool
    # The pick rides the import archive rather than a state push.
    via_import: bool


async def _plan_resume(
    user_id: int,
    rom: Rom,
    container: ResolvedContainer,
    resume_state: State | None,
    resume_slot: int | None,
    *,
    resume_foreign: bool,
    picked_save: Save | None = None,
    save_foreign: bool = False,
) -> _ResumePlan:
    """Decide how the picked state and save reach this container.

    Shared by the claim and the in-session game swap, so a swap resumes exactly
    as pressing Play on that game would. Raises 400 when the container cannot
    take the pick, and the 503 `require_import_spec` raises when it can't be asked.
    """
    # An archive-resume container's newest archive carries only the newest capture,
    # so any other state and save pairing needs the state imported.
    state_off_archive = False
    if (
        resume_state is not None
        and not resume_foreign
        and container.resumes_from_archive
    ):
        own_states = await asyncio.to_thread(
            states.user_states_for_emulator, user_id, rom.id, container.emulator
        )
        # Capture order, since replacing a state's bytes bumps updated_at.
        newest_state = max(own_states, key=lambda s: (s.created_at, s.id), default=None)
        state_off_archive = newest_state is None or newest_state.id != resume_state.id
        if not state_off_archive and picked_save is not None:
            newest_save = (
                None
                if save_foreign
                else await asyncio.to_thread(
                    saves.newest_restorable, user_id, rom.id, container.emulator
                )
            )
            state_off_archive = newest_save is None or newest_save.id != picked_save.id

    # The pre-win checks asked the pool's reference; the won container's own
    # import-spec is what decides, and one answer covers both picks.
    spec = None
    if resume_foreign or state_off_archive or save_foreign:
        # Raises the 503 when it can't be asked: none of these launches as
        # picked without the answer.
        spec = await asyncio.to_thread(
            webstation.require_import_spec,
            container,
            container.emulator,
            container.platform,
        )
    import_slot = spec.resume_slot() if spec is not None else None
    refusal = None
    if resume_foreign and import_slot is None:
        refusal = "This container cannot resume the picked state"
    elif save_foreign and (spec is None or not spec.accepts("save")):
        refusal = "This container cannot restore the picked save"
    if refusal is not None:
        raise HTTPException(status_code=400, detail=refusal)
    if resume_foreign:
        resume_slot = import_slot
    via_import = (
        (resume_foreign or state_off_archive)
        and spec is not None
        and spec.accepts("state")
        and spec.state_channel == "archive"
    )
    return _ResumePlan(resume_slot, state_off_archive, via_import)


@protected_route(
    router.post,
    "/sessions",
    [Scope.ROMS_USER_WRITE],
    # The prompt for a card the container still holds is a real body the client
    # parses, so it is declared rather than left as an undocumented `detail`.
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The chosen disc is not a disc of this rom, or the container cannot restore the chosen state or save."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not allowed to start a streaming session."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, no container serves its platform, or the chosen state, save or memory card is not one the caller can use for this rom."
        },
        status.HTTP_409_CONFLICT: {
            "model": ContainerBusyDetail,
            "description": "Every container in the platform's first pool is occupied, or the caller already has a session on this platform.",
        },
        status.HTTP_428_PRECONDITION_REQUIRED: {
            "model": MemoryCardImportRequired,
            "description": "The container holds a memory card that needs a decision first.",
        },
        status.HTTP_502_BAD_GATEWAY: {
            "description": "The container's memory card could not be imported or prepared."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "The container could not be reached to check whether it accepts the chosen state or save."
        },
    },
    status_code=202,
)
async def claim_session(
    request: Request,
    req: Annotated[ClaimStreamingSessionRequest, Body()],
    background_tasks: BackgroundTasks,
) -> LaunchingSessionSchema:
    """
    Reserve a container for a ROM and start loading it.

    Answers 202 as soon as the container is reserved and everything that can
    fail synchronously has: the launch itself runs detached, and the room URL
    arrives over the socket as `streaming:launch-ready` (or
    `streaming:launch-failed`, with `streaming:launch-phase` while a broker
    unpacks a large title). `GET /sessions/{platform}/status` is the fallback
    for a tab that missed the push.

    The ROM's filesystem path is derived server-side from its database row -
    the client only supplies a ROM id, never a path.
    """
    access.assert_can_start_streaming(request)

    rom, candidates = _streamable_rom(request, req.rom_id)
    platform = rom.platform_slug

    # Pool members are interchangeable (`ResolvedContainer.interchangeable_with`),
    # so the pre-claim validation below holds for whichever one the walk wins.
    reference = candidates[0]

    # Validate the resume pick before claiming so a bad state_id cannot
    # leave a container wedged behind a failed launch.
    resume_state = None
    resume_slot: int | None = None
    resume_foreign = False
    if req.state_id is not None:
        # Off the event loop, since a foreign pick asks the broker synchronously.
        resume_state, resume_slot, resume_foreign = await asyncio.to_thread(
            states.resolve_resume_state, request.user.id, rom, reference, req.state_id
        )

    # Same for the save pick: a save the player cannot restore here has to
    # fail before the container is reserved, not during the launch.
    picked_save = None
    save_foreign = False
    if req.save_id is not None:
        picked_save, save_foreign = await asyncio.to_thread(
            saves.resolve_save_archive, request.user.id, rom, reference, req.save_id
        )

    # Resolve the memory card to mount before claiming too, so a bad card id
    # fails cleanly (whole-card-sync containers only). May be None on first
    # play; the blank card is created only after the claim is won.
    memory_card = None
    if reference.memory_card_sync:
        memory_card = memory_cards.resolve_card(
            request.user.id,
            reference.emulator,
            req.memory_card_id,
            get_rom_visibility_filter(request),
        )

    start_disc = None
    if req.disc_file_id is not None:
        start_disc = next(
            (f for f in disc_files(rom.files) if f.id == req.disc_file_id), None
        )
        if start_disc is None:
            raise HTTPException(
                status_code=400, detail="File is not a disc of this ROM"
            )

    # A broker with no join route cannot seat a second viewer, so recording
    # the flag there would advertise a session every Join would 409 on.
    multiplayer = req.multiplayer and reference.protocol.supports_join

    rom_name = rom.name or rom.fs_name_no_ext
    # A launcher whose games ship several languages in one folder (ScummVM
    # detects one target per language) picks the variant that boots from these.
    # RomM rarely knows a game's own language, and a multilingual folder is
    # exactly the case where it usually does not, so the player's interface
    # locale travels with it as the broker's fallback.
    rom_language = languages.rom_language(rom)
    gui_language = languages.gui_language(request.user)

    now = datetime.now(timezone.utc).isoformat()
    session: StreamingSession = {
        # Unique per claim, and safe to put in a filename. The webstation
        # broker names its exit archive after it, so the pull can tell this
        # session's saves from one an earlier pull failed to collect.
        "broker_session_id": secrets.token_hex(8),
        "rom_id": rom.id,
        "rom_name": rom_name,
        # Stored so admin views can release through the platform-keyed DELETE
        # route without reverse-mapping the container key, and so a container
        # serving several platforms resolves back to the right config entry.
        "platform": platform,
        "claimed_at": now,
        # Liveness stamp, refreshed by the heartbeat endpoint. A session that
        # stops refreshing counts as abandoned and can be taken over.
        "last_seen": now,
        "user_id": request.user.id,
        # Read by GET /sessions/joinable and enforced by POST
        # /sessions/{platform}/join, so it has to survive on the record rather
        # than living only on the broker.
        "multiplayer": multiplayer,
        # Carried so every teardown path (owner release, save-and-exit, admin
        # force-release) can evacuate the right card before stopping the game.
        "memory_card_id": memory_card.id if memory_card is not None else None,
    }

    container = await _win_container(request, candidates, session, platform)
    session_key = container.key
    undo = _ClaimUndo(session_key, session)
    try:
        plan = await _plan_resume(
            request.user.id,
            rom,
            container,
            resume_state,
            resume_slot,
            resume_foreign=resume_foreign,
            picked_save=picked_save,
            save_foreign=save_foreign,
        )
        resume_slot = plan.resume_slot
        state_off_archive = plan.state_off_archive
        resume_via_import = plan.via_import

        # The emulator containers mount the RomM library at the same path the
        # backend uses (LIBRARY_BASE_PATH, /romm/library by default), so the
        # backend-side path is valid inside the broker container too. If a
        # container mounts the library at a different path, `library_path` on
        # its config entry overrides the prefix so the broker receives a path
        # that is valid inside that container.
        library_base = container.library_path
        rom_path = f"{library_base}/{rom.full_path}"
        # The tray can only step through a playlist the emulator loaded, so a
        # container without one boots the picked disc on its own.
        start_disc_id = None
        booted_disc_id = None
        if start_disc is not None:
            if (
                container.capabilities["supports_disc_swap"]
                and rom.has_m3u_file()
                and start_disc.id in _swappable_disc_file_ids(rom)
            ):
                start_disc_id = start_disc.id
            else:
                # No swap can follow, so a resumed state's own disc boots instead.
                state_disc = next(
                    (
                        f
                        for f in disc_files(rom.files)
                        if resume_state is not None
                        and f.id == resume_state.disc_file_id
                    ),
                    None,
                )
                boot_disc = state_disc or start_disc
                rom_path = f"{library_base}/{boot_disc.full_path}"
                booted_disc_id = boot_disc.id

        # Nothing beats for the player until the stream is up, and on a slow
        # container these steps can outlast the window after which a claim is stale.
        claim_hold = asyncio.create_task(hold_session_claim(session_key, session))
        try:
            probe = await _probe_container_card(container, req.card_import)

            # The player is back in a session, so any note about their previous one
            # being force-released has served its purpose. Cleared across the whole
            # pool, not just the container just won: the notice is keyed by container,
            # and one left on a sibling would be reported as the reason this session
            # ended when it finally does.
            for candidate in candidates:
                await clear_termination(candidate.key, request.user.id)

            memory_card = await _settle_memory_card(
                request, container, undo, memory_card, rom, probe
            )

            # Push the resume state before launch so its file is in place when the
            # broker's deferred slot load fires. Best-effort: a failed push falls
            # back to a fresh launch, reported through `resume` in the response.
            # The webstation broker only takes a state while a session is up, and its
            # session starts at activate, so that push has to happen after launch.
            resume_pushed = False
            resume_after_launch = container.is_webstation and resume_state is not None
            if resume_state is not None and not resume_after_launch:
                resume_pushed = await states.push_resume_state(container, resume_state)

            # The last exit's detached save pull may still be filing the archive to hydrate.
            await saves.wait_for_save_pull(request.user.id, rom.id)

            hydrated = await _hydrate_saves(
                request,
                container,
                rom,
                memory_card,
                picked_save,
                save_foreign=save_foreign,
                import_state=resume_state if resume_via_import else None,
            )
        finally:
            claim_hold.cancel()
    except BaseException:
        await lifecycle.abort_claim(undo.session_key, undo.session, undo.blank_card_id)
        raise
    resume_import: launch.ResumeImport = "none"
    if resume_via_import:
        resume_import = "imported" if hydrated.state_imported else "lost"
    elif state_off_archive:
        # The archive would resume a state the player did not pick.
        resume_import = "lost"

    # Detached because an activate blocks through pkg and archive extraction,
    # minutes on a large title, which no player can cancel out of.
    background_tasks.add_task(
        launch.run_launch,
        container=container,
        session_key=session_key,
        session=session,
        user=request.user,
        rom=rom,
        platform=platform,
        rom_name=rom_name,
        rom_path=rom_path,
        rom_language=rom_language,
        gui_language=gui_language,
        archive_path=hydrated.path,
        restored_save_id=hydrated.restored_save_id,
        restored_save_hash=hydrated.restored_save_hash,
        restored_without_state=hydrated.restored_without_state,
        native_fallback=hydrated.native_fallback,
        resume_state=resume_state,
        resume_slot=resume_slot,
        resume_pushed=resume_pushed,
        resume_after_launch=resume_after_launch,
        resume_import=resume_import,
        memory_card_synced=memory_card is not None,
        multiplayer=multiplayer,
        blank_card_id=undo.blank_card_id,
        start_disc_id=start_disc_id,
        booted_disc_id=booted_disc_id,
    )

    return LaunchingSessionSchema(
        platform=platform,
        container=session_key,
        label=container.label,
        rom_name=rom_name,
        claimed_at=now,
    )


@protected_route(
    router.post,
    "/sessions/{platform}/save-and-exit",
    [Scope.ROMS_USER_WRITE],
    responses=_CLAIM_ERRORS,
)
async def save_and_exit_session(
    request: Request,
    platform: str,
    req: Annotated[SaveAndExitRequest, Body()],
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> SaveAndExitResponse:
    """Save the game, then release the session. With `wait` true (the default)
    the request blocks until the broker confirms the save and the stop, and with
    `wait` false the broker does both in the background."""
    target = await access.resolve_claim(
        platform, request, container_key, claimed_at, game_only=True
    )
    if target is None:
        return SaveAndExitResponse(
            status="not_found", saved=False, platform=platform, released=True
        )
    container, session_key, session = target
    if req.slot:
        _assert_valid_slot(platform, req.slot)

    # Whole-card sync must evacuate a quiescent card, so force a blocking
    # save+kill for these containers even on the navigate-away (wait=false)
    # path. Otherwise the evacuate below can read a card the emulator is
    # still writing, and the wipe can race its exit flush.
    card_sync = container.memory_card_sync
    effective_wait = True if card_sync else req.wait
    saved, effective_slot, settled = await asyncio.to_thread(
        commands.save_and_exit, container, slot=req.slot, wait=effective_wait
    )

    # Evacuate the whole card while the claim still guards the container, so a
    # concurrent claim cannot wipe it first. The save+kill above was blocking
    # on the card-sync path, so the game is stopped and the card is quiescent.
    # Awaited before the key is released.
    safe_to_wipe = await memory_cards.evacuate_session_card(session, container)
    if safe_to_wipe:
        await memory_cards.wipe_session_card(container)

    await lifecycle.close_session_record(session_key, session)
    # Before the key goes, so a claim that wins it next waits for the pull.
    await lifecycle.start_exit_save_pull(container, session, settled=settled)

    # Sync the exit save to the library. With wait=false the broker save may
    # still be running; the pull blocks on the broker until it finishes.
    rom_id = session.get("rom_id")
    pull_state = (
        states.pull_state_to_library(
            access.session_owner_id(session, request),
            rom_id,
            container,
            effective_slot,
            disc_file_id=session_disc_id(session),
        )
        if isinstance(rom_id, int) and (saved or not effective_wait)
        else None
    )

    released = True
    if pull_state is not None:
        # The container holds until the state is in the library. The broker keeps
        # the exited session's state only until the next activate, so dropping
        # the key first is what lets a new claim overwrite it.
        try:
            token = await claim_drain_marker(session_key, session)
        except StreamingSessionContended:
            background.spawn_sync_task(
                lifecycle.release_after_state_pull(
                    session_key, pull_state, None, session
                )
            )
        else:
            if token is None:
                # The key stopped being this claim while the save+kill blocked,
                # so the pull runs without holding anything: whoever owns the
                # container now owns the key too.
                pull_state.close()
                log.warning(
                    "skipping the exit state pull, session %s was taken over",
                    session_key,
                )
            else:
                background.spawn_sync_task(
                    lifecycle.release_after_state_pull(
                        session_key, pull_state, token, session
                    )
                )
    elif effective_wait:
        # Broker confirmed the save+kill is done and there is no state coming
        # back, the key can go now.
        released = await release_own_session(session_key, session)
    else:
        # Broker is still killing the emulator in the background. Drop the
        # key to a short drain TTL instead of deleting it outright: a
        # concurrent new claim is briefly blocked so it can't /launch on
        # top of a not-yet-dead emulator (which would lose the in-flight
        # save). The marker is JSON so get_session leaves it in place
        # (a bare string would parse as corrupt and be deleted, ending
        # the drain early). The key expires on its own once the window passes.
        try:
            await claim_drain_marker(
                session_key, session, STREAMING_SESSION_DRAIN_SECONDS
            )
        except StreamingSessionContended:
            released = False

    if not released:
        log.error("save-and-exit could not give up session %s", session_key)
    log.info("save-and-exit, platform=%s saved=%s", platform, saved)
    # `released` false means the container is still on this claim, so the client
    # is still the one holding it and has to try again.
    return SaveAndExitResponse(
        status="ok", saved=saved, platform=platform, released=released
    )


@protected_route(
    router.post,
    "/sessions/{platform}/heartbeat",
    [Scope.ROMS_USER_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No container serves this platform, or no container with the given key serves it."
        }
    },
)
async def heartbeat_session(
    request: Request,
    platform: str,
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> SessionStatusSchema:
    """Refresh the liveness stamp the frontend beats every ~30s, without which the
    claim is abandoned after _STREAMING_SESSION_STALE_SECONDS for the next to take.

    Once the caller no longer holds the session, the response says `ended`
    instead of failing, so a force-released player learns why on the next poll.
    """
    user_id = request.user.id
    # A named claim answers for itself, and naming the container is the only way
    # to reach a desktop, which a game tab must never beat.
    named = container_key is not None
    candidates = (
        [access.named_container(platform, container_key)]
        if container_key is not None
        else containers_for_platform(platform)
    )
    found = await access.find_session_for_user(
        candidates,
        user_id,
        platform=platform,
        include_desktop=named,
        claimed_at=claimed_at,
    )
    if found is not None:
        _, session_key, held = found
        # Merging keeps a swap that landed since the read. Refusing a draining or
        # re-claimed session returns None, so the client stops beating a dead claim.
        try:
            refreshed = await mutate_session(
                session_key,
                {"last_seen": datetime.now(timezone.utc).isoformat()},
                require=lambda s: same_claim(s, held),
            )
        except StreamingSessionContended:
            # A key too busy to write is a key that exists, so the session is live
            # and the missed stamp is covered by the next beat.
            log.warning("heartbeat could not stamp contended session %s", session_key)
            return SessionStatusSchema(status="active", platform=platform)
        if refreshed is not None:
            await lifecycle.refresh_session_activity(session_key, refreshed)
            return SessionStatusSchema(status="active", platform=platform)
    return SessionStatusSchema(
        **await _session_status(
            platform,
            request,
            candidates,
            include_desktop=named,
            claimed_at=claimed_at,
        )
    )


@protected_route(
    router.get,
    "/sessions/{platform}/status",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No container serves this platform."}
    },
)
async def session_status(
    request: Request,
    platform: str,
    claimed_at: ClaimedAtQuery = None,
) -> SessionStatusSchema:
    """Report whether the caller still holds this platform's session.

    Unlike the heartbeat, this route has no side effects, so a client can call it
    on mount or after a reconnect without extending a session it may not hold.
    """
    return SessionStatusSchema(
        **await _session_status(platform, request, claimed_at=claimed_at)
    )


@protected_route(
    router.post,
    "/sessions/{platform}/join",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not allowed to join sessions, or the session is not open for joining."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The platform has no active session the caller can see, or no container with the given key serves it."
        },
        status.HTTP_409_CONFLICT: {
            "description": "The container does not support joining."
        },
        status.HTTP_502_BAD_GATEWAY: {
            "description": "The session's broker refused the join."
        },
    },
)
async def join_session(
    request: Request,
    platform: str,
    container: str | None = Query(
        default=None,
        description=(
            "The key of the container hosting the session. If left out, the"
            " first joinable session on the platform is used. The host must have"
            " enabled multiplayer, or the request returns 403."
        ),
    ),
) -> JoinedSessionSchema:
    """Join a multiplayer session someone else is hosting.

    The caller gets a room URL and nothing else. Note the scope: ROMS_READ,
    not the ROMS_USER_WRITE every control route below demands. Those all go
    through access.assert_session_owner, so a joiner cannot change the volume, write
    states, or release the container.
    """
    access.assert_can_join_streaming(request)

    if container is not None:
        candidate, _, session = await access.resolve_named_container(
            platform, container
        )
        found = (
            (candidate, session)
            if session is not None and session_platform_matches(session, platform)
            else None
        )
    else:
        found = None
        for candidate in containers_for_platform(platform):
            session = await get_live_session(candidate.key)
            if session is None:
                continue
            if not session_platform_matches(session, platform):
                continue
            # A member the caller cannot join is not the answer and must not
            # mask a later one that is.
            joinable, _ = access.joinable_session_rom(request, session)
            if not joinable:
                continue
            found = (candidate, session)
            break

    if found is None:
        raise HTTPException(
            status_code=404, detail=f"No active session on platform '{platform}'"
        )
    candidate, session = found

    if not session.get("multiplayer"):
        raise HTTPException(
            status_code=403, detail="That session is not open for joining"
        )

    # Joining streams someone else's ROM, so it needs the same visibility
    # policy the claim route enforces. Masked as the not-found above so a
    # hidden ROM's existence stays hidden.
    access.assert_session_rom_visible(
        request, session, not_found_detail=f"No active session on platform '{platform}'"
    )

    if not candidate.protocol.supports_join:
        raise HTTPException(
            status_code=409, detail="That container does not support joining"
        )

    joined = await asyncio.to_thread(webstation.join, candidate, request.user)
    room_url = str(joined.get("url", "")) if joined else ""
    if not room_url:
        raise HTTPException(status_code=502, detail="The session refused the join")

    return JoinedSessionSchema(
        platform=platform,
        host=room_url_on(candidate.host, room_url),
        label=candidate.label,
        rom_id=session.get("rom_id"),
        rom_name=session.get("rom_name"),
    )


@protected_route(
    router.post,
    "/sessions/{platform}/volume",
    [Scope.ROMS_USER_WRITE],
    responses={
        **_CLAIM_ERRORS,
        status.HTTP_404_NOT_FOUND: _CONTROL_NOT_FOUND,
        status.HTTP_502_BAD_GATEWAY: {
            "description": "The broker failed to set the volume."
        },
    },
)
async def set_volume(
    request: Request,
    platform: str,
    req: Annotated[VolumeRequest, Body()],
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> VolumeResponse:
    """Set emulator audio volume (0-100)."""
    container, session_key, _ = await access.require_claim(
        platform, request, container_key, claimed_at
    )

    ok = await asyncio.to_thread(commands.set_volume, container, req.level)
    if not ok:
        raise HTTPException(status_code=502, detail="Broker failed to set volume")

    await refresh_session(session_key)
    return VolumeResponse(status="ok", level=req.level, platform=platform)


@protected_route(
    router.post,
    "/sessions/{platform}/mute",
    [Scope.ROMS_USER_WRITE],
    responses={
        **_CLAIM_ERRORS,
        status.HTTP_404_NOT_FOUND: _CONTROL_NOT_FOUND,
        status.HTTP_502_BAD_GATEWAY: {
            "description": "The broker failed to set the mute state."
        },
    },
)
async def set_mute(
    request: Request,
    platform: str,
    req: Annotated[MuteRequest, Body()],
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> MuteResponse:
    """Toggle or explicitly set mute state. Omit body to toggle."""
    container, session_key, _ = await access.require_claim(
        platform, request, container_key, claimed_at
    )

    confirmed = await asyncio.to_thread(commands.set_mute, container, req.mute)
    if confirmed is None:
        raise HTTPException(status_code=502, detail="Broker failed to set mute state")

    await refresh_session(session_key)
    return MuteResponse(status="ok", mute=confirmed, platform=platform)


@protected_route(
    router.post,
    "/sessions/{platform}/save-state",
    [Scope.ROMS_USER_WRITE],
    responses={
        **_CLAIM_ERRORS,
        status.HTTP_404_NOT_FOUND: _CONTROL_NOT_FOUND,
        status.HTTP_502_BAD_GATEWAY: {
            "description": "The broker failed to save the state."
        },
    },
)
async def save_state(
    request: Request,
    platform: str,
    req: Annotated[SaveStateRequest, Body()],
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> SaveStateResponse:
    """Save game state to a slot without stopping the emulator.

    The autosave slot is a valid target: the library keeps every capture, so
    the player writes through one slot rather than picking one.
    """
    container, session_key, session = await access.require_claim(
        platform, request, container_key, claimed_at
    )
    _assert_valid_slot(platform, req.slot)

    ok = await asyncio.to_thread(commands.save_state, container, req.slot)
    if not ok:
        raise HTTPException(status_code=502, detail="Broker failed to save state")

    await refresh_session(session_key)

    # Every save syncs to the library in the background. The broker holds the
    # /state-file response until the emulator finishes writing the slot.
    rom_id = session.get("rom_id")
    if isinstance(rom_id, int):
        background.spawn_sync_task(
            states.pull_state_to_library(
                access.session_owner_id(session, request),
                rom_id,
                container,
                req.slot,
                disc_file_id=session_disc_id(session),
            )
        )

    return SaveStateResponse(status="saving", slot=req.slot, platform=platform)


@protected_route(
    router.post,
    "/sessions/{platform}/load-state",
    [Scope.ROMS_USER_WRITE],
    responses={
        **_CLAIM_ERRORS,
        status.HTTP_404_NOT_FOUND: _CONTROL_NOT_FOUND,
        status.HTTP_502_BAD_GATEWAY: {
            "description": "The broker failed to load the state."
        },
    },
)
async def load_state(
    request: Request,
    platform: str,
    req: Annotated[LoadStateRequest, Body()],
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> LoadStateResponse:
    """Load game state from a manual slot or the platform's autosave slot."""
    container, session_key, _ = await access.require_claim(
        platform, request, container_key, claimed_at
    )
    _assert_valid_slot(platform, req.slot)

    ok = await asyncio.to_thread(commands.load_state, container, req.slot)
    if not ok:
        raise HTTPException(status_code=502, detail="Broker failed to load state")

    await refresh_session(session_key)
    return LoadStateResponse(status="ok", loaded=True, slot=req.slot, platform=platform)


@protected_route(
    router.post,
    "/sessions/{platform}/swap-disc",
    [Scope.ROMS_USER_WRITE],
    responses={
        **_CLAIM_ERRORS,
        status.HTTP_400_BAD_REQUEST: {
            "description": "The container cannot swap discs, or the file is not a disc in the rom's playlist."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No session on this platform matches the request, no container with the given key serves the platform, or the file is not part of the session's rom."
        },
        status.HTTP_409_CONFLICT: {
            "description": "The session is not running a rom, or several sessions are active on the platform, none of them belonging to the admin caller, and the request names no container."
        },
        status.HTTP_502_BAD_GATEWAY: {
            "description": "The broker failed to swap the disc."
        },
    },
)
async def swap_disc(
    request: Request,
    platform: str,
    req: Annotated[SwapDiscRequest, Body()],
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> SwapDiscResponse:
    """Change the mounted disc without restarting the emulator."""
    container, session_key, session = await access.require_claim(
        platform, request, container_key, claimed_at
    )
    # Container-scoped, not platform-scoped: only the webstation broker has a
    # tray route, so a legacy container serving this platform gets the same
    # refusal the frontend was told to expect rather than a 502 from the broker.
    if not container.capabilities["supports_disc_swap"]:
        raise HTTPException(
            status_code=400, detail=f"Platform '{platform}' cannot swap discs"
        )

    rom_id = session.get("rom_id")
    if not isinstance(rom_id, int):
        raise HTTPException(status_code=409, detail="Session has no rom")
    rom_file = db_rom_handler.get_rom_file_by_id(req.file_id)
    if rom_file is None or rom_file.rom_id != rom_id:
        raise HTTPException(status_code=404, detail="File does not belong to this rom")

    # The file row's own rom load is narrow, and the swap reads the playlist
    # entries off the full rom.
    rom = db_rom_handler.get_rom(rom_id)
    if rom is None:
        raise HTTPException(status_code=404, detail="Rom not found")

    if req.file_id not in _swappable_disc_file_ids(rom):
        raise HTTPException(status_code=400, detail="File is not a swappable disc")

    library_base = container.library_path
    disc_path = f"{library_base}/{rom_file.full_path}"
    ok = await asyncio.to_thread(commands.swap_disc, container, disc_path)
    if not ok:
        raise HTTPException(status_code=502, detail="Broker failed to swap disc")

    # Resets the TTL as part of the same write.
    await set_session_disc(session_key, req.file_id, session.get("broker_session_id"))
    return SwapDiscResponse(status="ok", file_id=req.file_id, platform=platform)


# ── In-session game swap (romm-broker#107) ───────────────────────────────────


async def _host_claim(
    platform: str,
    request: Request,
    container_key: str | None,
    claimed_at: str | None,
) -> tuple[ResolvedContainer, str, StreamingSession]:
    """The caller's own game claim on a container that can swap games.

    Only the host changes the game: an admin driving someone else's session
    gets the same 403 as anyone else, since the room is the host's party.
    """
    container, session_key, session = await access.require_claim(
        platform, request, container_key, claimed_at
    )
    if session.get("user_id") != request.user.id:
        raise HTTPException(
            status_code=403, detail="Only the session's host can change the game"
        )
    if not container.is_webstation:
        raise HTTPException(
            status_code=400, detail="This container cannot swap games in a session"
        )
    return container, session_key, session


def _swap_collection(request: Request, collection_id: int) -> Collection:
    """The collection as it is now, if the caller may see it; 404 or 403 otherwise."""
    collection = db_collection_handler.get_collection(
        collection_id, visibility=get_rom_visibility_filter(request)
    )
    if collection is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    if collection.user_id != request.user.id and not collection.is_public:
        raise HTTPException(
            status_code=403, detail="Permission denied for this collection"
        )
    return collection


def _room_can_swap(container: ResolvedContainer, session: StreamingSession) -> bool:
    """Whether the room's game can be swapped out now, in the broker's own word."""
    if session.get("swapping"):
        # Between two games there is nothing to swap out.
        return True
    status = webstation.session_status(container)
    return bool(status and status.get("supports_game_swap"))


@protected_route(
    router.get,
    "/sessions/{platform}/swap-candidates",
    [Scope.ROMS_READ, Scope.COLLECTIONS_READ],
    responses={
        **_CLAIM_ERRORS,
        status.HTTP_400_BAD_REQUEST: {
            "description": "This container cannot swap games in a session."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The container or the collection was not found."
        },
    },
)
async def swap_candidates(
    request: Request,
    platform: str,
    collection_id: Annotated[int, Query(ge=1)],
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> SwapCandidatesResponse:
    """The games of a collection the host can swap the room to.

    Read from the database on every call, never from a snapshot, so a game an
    editor adds mid-session shows up on the next fetch. Only the collection id
    is remembered on the session, for swap-game's re-check. Each game says
    whether it is `swappable` and, when not, why: `current_game`,
    `not_on_this_station` (no entry of this container serves its platform) or
    `emulator_cannot_swap` (the running emulator has no game swap).
    """
    container, session_key, session = await _host_claim(
        platform, request, container_key, claimed_at
    )
    collection = await asyncio.to_thread(_swap_collection, request, collection_id)
    roms = await asyncio.to_thread(
        db_rom_handler.get_roms_simple_by_ids, list(collection.rom_ids)
    )
    can_swap = await asyncio.to_thread(_room_can_swap, container, session)

    try:
        await mutate_session(
            session_key,
            {"swap_collection_id": collection.id},
            require=lambda s: same_claim(s, session),
        )
    except StreamingSessionContended:
        log.warning("could not remember the swap collection on %s", session_key)

    candidates = [
        _swap_candidate(rom, session, container, can_swap)
        for rom in sorted(roms, key=lambda r: (_rom_label(r).casefold(), r.id))
        if access.rom_is_visible(request, rom)
    ]
    return SwapCandidatesResponse(
        collection_id=collection.id,
        collection_name=collection.name,
        candidates=candidates,
    )


def _rom_label(rom: Rom) -> str:
    return rom.name or rom.fs_name_no_ext


def _swap_candidate(
    rom: Rom, session: StreamingSession, container: ResolvedContainer, can_swap: bool
) -> SwapCandidateSchema:
    reason = game_swap.candidate_refusal(rom, session, container, can_swap=can_swap)
    return SwapCandidateSchema(
        rom_id=rom.id,
        name=_rom_label(rom),
        platform=rom.platform_slug,
        path_cover_small=rom.path_cover_small if rom.path_cover_s else None,
        swappable=reason is None,
        reason=reason,
    )


async def _swap_out_and_collect(
    container: ResolvedContainer,
    session_key: str,
    session: StreamingSession,
    slot: int,
) -> StreamingSession:
    """Save and stop the running game, then file what it left, as an exit does.

    The state the swap-out saved is pulled before this returns, because the
    broker keeps it only until the next game launches. The save archive is
    matched on the outgoing game's own id, never the room's.

    Returns:
        The session as it stands between the two games.

    Raises:
        HTTPException: the broker's refusal, with the game still running and
            the session row untouched; or 502 when the stopped game's memory
            card could not be filed, with the room left between games and
            `memory_card_id` kept on the row so an exit retries it.
    """
    try:
        # route-errors: raises 400, 409, 502, 503
        report = await asyncio.to_thread(webstation.swap_out, container, slot)
    except webstation.SwapOutError as exc:
        # route-errors: raises 400, 409, 502, 503
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    # The broker's word on which game it stopped wins over the row's.
    outgoing: StreamingSession = {**session}
    reported_game = report.get("game_id")
    if isinstance(reported_game, str) and reported_game:
        outgoing["game_id"] = reported_game

    card_safe = await _settle_outgoing_card(container, outgoing)
    await lifecycle.record_play_session(outgoing)
    rom_id = outgoing.get("rom_id")
    user_id = outgoing.get("user_id")
    state_slot = report.get("state_slot")
    if (
        report.get("state_saved")
        and isinstance(rom_id, int)
        and isinstance(user_id, int)
        and isinstance(state_slot, int)
    ):
        await states.pull_state_to_library(
            user_id,
            rom_id,
            container,
            state_slot,
            disc_file_id=session_disc_id(outgoing),
        )
    await lifecycle.start_exit_save_pull(container, outgoing, settled=True)

    # Nothing of the old game is left to file, so an exit from here must not
    # credit or pull it a second time.
    between: StreamingSession = {
        "swapping": True,
        "rom_id": None,
        "rom_name": None,
        "disc_file_id": None,
        "disc_swaps": [],
        # The old game's base archive went with its pull; the next game's exit
        # delta must never be merged over it.
        "restored_save_id": None,
        "restored_save_hash": None,
        "restored_without_state": False,
    }
    if card_safe:
        # The card is filed and the slot blanked, so an exit from here must
        # not store the blank card as the newest version of the user's card.
        between["memory_card_id"] = None
    try:
        stored = await mutate_session(
            session_key, between, require=lambda s: same_claim(s, session)
        )
    except StreamingSessionContended:
        stored = None
    if stored is None:
        log.warning("could not mark session %s as between games", session_key)
        stored = {**outgoing, **between}
    if not card_safe:
        raise HTTPException(status_code=502, detail=_CARD_NOT_SAVED)
    return stored


_CARD_NOT_SAVED = (
    "The memory card could not be saved, so the next game was not started. "
    "Try again or exit to keep the card."
)


async def _settle_outgoing_card(
    container: ResolvedContainer, session: StreamingSession
) -> bool:
    """File the stopped game's memory card and blank the slot, as an exit does.

    The next game's hydrate wipes the slot and lays the user's stored card,
    so a card that was not filed first would be lost (R2).

    Returns:
        False only when this container syncs whole cards and the session's
        card could not be filed; the caller must not swap in then, and must
        keep `memory_card_id` on the row so an exit retries the evacuation.
        True otherwise, including when there is no card to file.
    """
    if not container.memory_card_sync:
        return True
    if not isinstance(session.get("memory_card_id"), int):
        return True
    if not await memory_cards.evacuate_session_card(session, container):
        return False
    await memory_cards.wipe_session_card(container)
    return True


async def _settle_card_between_games(
    container: ResolvedContainer, session_key: str, session: StreamingSession
) -> StreamingSession:
    """Retry a card evacuation a failed swap left pending before swapping in.

    Raises:
        HTTPException: 502 when the card still could not be filed.
    """
    if not await _settle_outgoing_card(container, session):
        raise HTTPException(status_code=502, detail=_CARD_NOT_SAVED)
    if session.get("memory_card_id") is None or not container.memory_card_sync:
        return session
    cleared: StreamingSession = {"memory_card_id": None}
    try:
        stored = await mutate_session(
            session_key, cleared, require=lambda s: same_claim(s, session)
        )
    except StreamingSessionContended:
        stored = None
    return stored if stored is not None else {**session, **cleared}


async def _swap_in(
    request: Request,
    target: ResolvedContainer,
    session: StreamingSession,
    rom: Rom,
    resume_state: State | None,
    resume_slot: int | None,
    resume_foreign: bool,
) -> tuple[dict[str, Any], bool | None, MemoryCard | None, StreamingSession]:
    """Hydrate the next game's saves and launch it into the waiting room.

    Returns:
        The broker's launch report, whether the picked state was put back
        (None when none was picked), the memory card mounted, and the
        restored-archive fields for the session row, so the next game's exit
        delta is merged over its own archive.
    """
    card = None
    if target.memory_card_sync:
        card = memory_cards.resolve_card(
            request.user.id, target.emulator, None, get_rom_visibility_filter(request)
        )
        if card is None:
            card = memory_cards.create_blank_card(
                request.user.id, target.emulator, rom.platform_id
            )
    plan = await _plan_resume(
        request.user.id,
        rom,
        target,
        resume_state,
        resume_slot,
        resume_foreign=resume_foreign,
    )
    await saves.wait_for_save_pull(request.user.id, rom.id)
    hydrated = await _hydrate_saves(
        request,
        target,
        rom,
        card,
        import_state=resume_state if plan.via_import else None,
    )
    resume_import: launch.ResumeImport = "none"
    if plan.via_import:
        resume_import = "imported" if hydrated.state_imported else "lost"
    elif plan.state_off_archive:
        resume_import = "lost"

    archive_path = hydrated.path
    restored_save_id = hydrated.restored_save_id
    restored_save_hash = hydrated.restored_save_hash
    restored_without_state = hydrated.restored_without_state

    def resume_on_launch() -> bool:
        return (
            resume_state is not None
            and resume_import != "lost"
            and not (target.resumes_from_archive and archive_path is None)
        )

    rom_name = _rom_label(rom)
    rom_path = f"{target.library_path}/{rom.full_path}"

    def swap_in() -> dict[str, Any]:
        return webstation.swap_in(
            target,
            emulator=target.emulator,
            rom=launch.rom_body(
                rom, rom_name, rom.platform_slug, rom_path, languages.rom_language(rom)
            ),
            gui_language=languages.gui_language(request.user),
            archive_path=archive_path,
            resume_slot=plan.resume_slot if resume_on_launch() else None,
            memory_card_synced=card is not None,
        )

    try:
        report = await asyncio.to_thread(swap_in)
    except broker.ImportRefusedError as exc:
        if not hydrated.native_fallback:
            raise HTTPException(
                status_code=400, detail=launch.failure_detail(exc)
            ) from exc
        log.warning("default save refused, booting the newest archive: %s", exc)
        restored = await asyncio.to_thread(
            saves.restorable_for, request.user.id, rom.id, target, None
        )
        archive_path = await saves.hydrate_saves_to_webstation(rom.id, target, restored)
        restored_save_id, restored_save_hash = saves.restored_ref(
            restored, archive_path
        )
        restored_without_state = False
        report = await asyncio.to_thread(swap_in)

    resumed: bool | None = None
    if resume_state is not None:
        if resume_import != "none":
            resumed = resume_import == "imported"
        elif target.resumes_from_archive:
            resumed = resume_on_launch()
        else:
            state_core = await asyncio.to_thread(states.state_core_for, target, report)
            resumed = await states.push_resume_state(target, resume_state, state_core)
    restored_fields: StreamingSession = {
        "restored_save_id": restored_save_id,
        "restored_save_hash": restored_save_hash,
        "restored_without_state": restored_without_state,
    }
    return report, resumed, card, restored_fields


def _failure_detail(exc: Exception) -> str:
    """What a failed swap phase tells the host's tabs."""
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    return "The game swap failed"


@protected_route(
    router.post,
    "/sessions/{platform}/swap-game",
    [Scope.ROMS_USER_WRITE],
    responses={
        **_CLAIM_ERRORS,
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The container cannot swap games, the game is not served by this"
                " station or is already running, or the broker refused the swap."
            )
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The container, the game, its state or the collection was not found."
        },
        status.HTTP_409_CONFLICT: {
            "description": (
                "No collection was picked, the game is no longer in it, a swap is"
                " already running, or the broker is busy."
            )
        },
        status.HTTP_502_BAD_GATEWAY: {
            "description": (
                "The broker failed the swap, or the memory card could not be saved."
            )
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "The broker cannot build the import the resume needs."
        },
    },
)
async def swap_game(
    request: Request,
    platform: str,
    req: Annotated[SwapGameRequest, Body()],
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
) -> SwapGameResponse:
    """Change the game inside the running room; nobody has to rejoin.

    Host only (403 for anyone else). The target must be a ROM the host may
    play (404 otherwise) whose platform this container serves (400 otherwise),
    and still be in the collection the host picked from (409 "no longer in the
    collection"). The running game is saved and stopped first; if that fails
    the game keeps running, the session is unchanged and the broker's error is
    returned. The next game then launches with the same resume rule as
    pressing Play on it. Progress goes to the host's tabs as
    `streaming:swap-phase`. A failed launch, or a memory card that could not
    be filed (502), leaves the room waiting between games, so the host can
    pick another game or exit.

    Args:
        req: the next game, an optional state of it to resume, and the slot
            the outgoing game's state is saved into.
        container_key: the claimed container, as on save-and-exit.
        claimed_at: the claim's stamp, as on save-and-exit.
    """
    container, session_key, session = await _host_claim(
        platform, request, container_key, claimed_at
    )
    if req.slot:
        _assert_valid_slot(platform, req.slot)
    rom, _ = _streamable_rom(request, req.rom_id)
    target = game_swap.entry_on_station(rom, container)
    if target is None:
        raise HTTPException(
            status_code=400, detail="That game is not served by this station"
        )
    if rom.id == session.get("rom_id"):
        raise HTTPException(status_code=400, detail="That game is already running")
    collection_id = session.get("swap_collection_id")
    if not isinstance(collection_id, int):
        raise HTTPException(status_code=409, detail="Pick a collection first")
    collection = await asyncio.to_thread(_swap_collection, request, collection_id)
    if rom.id not in set(collection.rom_ids):
        raise HTTPException(
            status_code=409, detail="That game is no longer in the collection"
        )

    resume_state = None
    resume_slot: int | None = None
    resume_foreign = False
    if req.state_id is not None:
        resume_state, resume_slot, resume_foreign = await asyncio.to_thread(
            states.resolve_resume_state, request.user.id, rom, target, req.state_id
        )

    rom_name = _rom_label(rom)
    async with game_swap.swap_lock(session_key) as entered:
        if not entered:
            raise HTTPException(
                status_code=409, detail="A game swap is already running"
            )
        claim_hold = asyncio.create_task(hold_session_claim(session_key, session))
        try:
            try:
                if not session.get("swapping"):
                    await game_swap.push_phase(
                        session,
                        session_key,
                        platform,
                        "saving",
                        None,
                        session.get("rom_name"),
                    )
                    session = await _swap_out_and_collect(
                        container, session_key, session, req.slot
                    )
                else:
                    session = await _settle_card_between_games(
                        container, session_key, session
                    )
            except Exception as exc:
                await game_swap.push_phase(
                    session,
                    session_key,
                    platform,
                    "failed",
                    None,
                    session.get("rom_name"),
                    _failure_detail(exc),
                )
                raise
            await game_swap.push_phase(
                session, session_key, platform, "launching", rom, rom_name
            )
            try:
                report, resumed, card, restored_fields = await _swap_in(
                    request,
                    target,
                    session,
                    rom,
                    resume_state,
                    resume_slot,
                    resume_foreign,
                )
            except Exception as exc:
                await game_swap.push_phase(
                    session,
                    session_key,
                    platform,
                    "failed",
                    rom,
                    rom_name,
                    _failure_detail(exc),
                )
                raise
        finally:
            claim_hold.cancel()

    now = datetime.now(timezone.utc).isoformat()
    game_id = report.get("game_id")
    new_game: StreamingSession = {
        "swapping": False,
        "rom_id": rom.id,
        "rom_name": rom_name,
        "platform": rom.platform_slug,
        "disc_file_id": None,
        "disc_swaps": [],
        "game_started_at": now,
        "memory_card_id": card.id if card is not None else None,
        "core": target.core,
        **restored_fields,
    }
    if isinstance(game_id, str) and game_id:
        new_game["game_id"] = game_id
    try:
        stored = await mutate_session(
            session_key, new_game, require=lambda s: same_claim(s, session)
        )
    except StreamingSessionContended:
        stored = None
    if stored is None:
        log.warning("could not record the swapped-in game on %s", session_key)
    else:
        await lifecycle.publish_session_activity(session_key, stored)
        background.spawn_sync_task(
            states.hydrate_states_to_broker(
                request.user.id, rom.id, target, resume_pushed=bool(resumed)
            )
        )
    await game_swap.push_phase(
        session, session_key, rom.platform_slug, "ready", rom, rom_name
    )
    log.info("game swapped, container=%s rom=%s", session_key, rom_name)
    return SwapGameResponse(
        status="ok",
        platform=rom.platform_slug,
        container=session_key,
        rom_id=rom.id,
        rom_name=rom_name,
        resume=resumed,
    )


@protected_route(
    router.delete,
    "/sessions/{platform}",
    [Scope.ROMS_USER_WRITE],
    responses=_CLAIM_ERRORS,
)
async def release_session(
    request: Request,
    platform: str,
    background_tasks: BackgroundTasks,
    reason: str | None = Query(
        default=None,
        max_length=200,
        description="Why an admin is ending another player's session. The player sees this text.",
    ),
    container_key: ContainerQuery = None,
    claimed_at: ClaimedAtQuery = None,
    save: bool = Query(
        default=True,
        description=(
            "Whether to save the game before releasing. Defaults to true. Set"
            " it to false when a player leaves without saving."
        ),
    ),
) -> ReleaseSessionResponse:
    """Release a session and tell the broker to stop the emulator. An admin ends
    another player's session by sending the container key that
    `GET /streaming/sessions` reports."""
    target = await access.resolve_claim(
        platform, request, container_key, claimed_at, game_only=False
    )
    if target is None:
        return ReleaseSessionResponse(status="not_found", platform=platform)
    container, session_key, session = target

    # Teardown pulls the whole card off the broker and pushes a blank one back,
    # several seconds of broker round-trips. The player who quit does not need
    # the claim released to get their UI back, so it runs after the response is
    # sent. The Redis claim stays held until teardown deletes it, so a re-launch
    # or concurrent claim is still blocked throughout, preserving the
    # evacuate-before-release invariant.
    background_tasks.add_task(
        lifecycle.teardown_released_session,
        container,
        session,
        session_key,
        platform,
        acting_user_id=request.user.id,
        acting_username=request.user.username,
        reason=reason,
        save=save,
    )
    log.info("session releasing, platform=%s save=%s", platform, save)
    return ReleaseSessionResponse(status="released", platform=platform)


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
    router.post,
    "/desktop",
    [Scope.ROMS_USER_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The container's broker does not serve a desktop session."
        },
        status.HTTP_403_FORBIDDEN: {"description": "The caller is not an admin."},
        status.HTTP_404_NOT_FOUND: {"description": "No container has this key."},
        status.HTTP_409_CONFLICT: {
            "model": ContainerBusyDetail,
            "description": "The container is occupied.",
        },
        status.HTTP_502_BAD_GATEWAY: {
            "description": "The broker rejected the activation."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "The broker is unreachable."
        },
    },
)
async def claim_desktop_session(
    request: Request, req: Annotated[DesktopStreamingSessionRequest, Body()]
) -> DesktopSessionSchema:
    """Admin, open a container's desktop with no game running.

    This is how an operator configures an emulator (BIOS, controllers, paths)
    inside the container that will run it. The desktop claims the same key
    under the same SET NX as a game, so it blocks players and a running game
    blocks it: only one thing can drive the container's display.
    """
    if not is_scoped_admin(request, Scope.USERS_WRITE):
        raise HTTPException(status_code=403, detail="Forbidden")

    container, platform = access.container_by_name(req.container)
    if not container.protocol.supports_desktop:
        raise HTTPException(
            status_code=400,
            detail="This container's broker does not serve a desktop session",
        )

    session_key = container.key
    now = datetime.now(timezone.utc).isoformat()
    session: StreamingSession = {
        "user_id": request.user.id,
        "broker_session_id": secrets.token_hex(8),
        # No ROM and no card. Teardown reads both and skips the save pull, the
        # card evacuation and the playtime credit when they are absent, which
        # is what a desktop session wants: nothing of it belongs in a library.
        "rom_id": None,
        "rom_name": None,
        "memory_card_id": None,
        "desktop": True,
        "platform": platform,
        "claimed_at": now,
        "last_seen": now,
    }
    # No stale takeover here, unlike a player's claim: the admin named this
    # container, so displacing whoever holds it should be their explicit call
    # through release, not a side effect of asking for the desktop.
    claimed = await async_cache.set(
        session_redis_key(session_key),
        json.dumps(session),
        nx=True,
        ex=STREAMING_SESSION_TTL_SECONDS,
    )
    if not claimed:
        existing = await get_session(session_key) or {}
        raise HTTPException(
            status_code=409,
            detail=ContainerBusyDetail(
                message="Container in use",
                # A drain marker means the previous session is still shutting
                # down, not that anyone holds it.
                draining=bool(existing.get("draining")),
                rom_name=access.visible_rom_name(request, existing),
                claimed_at=existing.get("claimed_at"),
            ).model_dump(),
        )

    try:
        launch_result = await asyncio.to_thread(
            webstation.activate,
            container,
            session_id=str(session["broker_session_id"]),
            user=request.user,
            emulator="desktop",
            gui_language=languages.gui_language(request.user),
        )
    except BaseException:
        # A cancelled request must free the claim too, or the container is
        # wedged until the TTL lapses.
        await lifecycle.abort_claim(session_key, session)
        raise

    room_url = str(launch_result.get("url", "")) if launch_result else ""
    host = room_url_on(container.host, room_url)

    await stamp_launched(session_key, session, host=None)
    log.info("desktop session claimed, container=%s", session_key)
    return DesktopSessionSchema(
        container=session_key,
        platform=platform,
        host=host,
        label=container.label,
        claimed_at=now,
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
        # Same teardown as releasing one session from the admin panel.
        await lifecycle.teardown_released_session(
            container,
            session,
            container_key,
            container.platform,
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
