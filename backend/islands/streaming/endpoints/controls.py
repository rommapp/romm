"""Controlling a running session: heartbeat, status, joining, volume, saves, disc swaps and release."""

import asyncio
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import BackgroundTasks, Body, HTTPException, Query, Request, status
from pydantic import Field

from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from handler.auth.constants import Scope
from handler.database import (
    db_rom_handler,
)
from islands.streaming import background
from islands.streaming.capabilities import (
    MAX_SLOT,
)
from islands.streaming.config import (
    ResolvedContainer,
    containers_for_platform,
)
from islands.streaming.containers import commands, webstation
from islands.streaming.endpoints.shared import (
    CLAIM_ERRORS,
    ClaimedAtQuery,
    ContainerQuery,
    assert_valid_slot,
    swappable_disc_file_ids,
)
from islands.streaming.protocol import room_url_on
from islands.streaming.responses import (
    JoinedSessionSchema,
    LoadStateResponse,
    MuteResponse,
    ReleaseSessionResponse,
    SaveAndExitResponse,
    SaveStateResponse,
    SessionStatusSchema,
    SwapDiscResponse,
    VolumeResponse,
)
from islands.streaming.session_store import (
    STREAMING_SESSION_DRAIN_SECONDS,
    StreamingSession,
    StreamingSessionContended,
    claim_drain_marker,
    get_live_session,
    get_termination,
    mutate_session,
    refresh_session,
    release_own_session,
    same_claim,
    session_disc_id,
    session_platform_matches,
    set_session_disc,
)
from islands.streaming.sessions import access, game_swap, lifecycle
from islands.streaming.sync import memory_cards, states
from logger.logger import log
from utils.router import APIRouter

router = APIRouter()


class SaveAndExitRequest(BaseModel):
    # 0 leaves the slot to the broker's own exit save. Anything else is a
    # coarse union bound here and the exact per-platform ceiling in the route.
    slot: Annotated[int, Field(ge=0, le=MAX_SLOT)] = 0
    wait: bool = True
    # rommking: keep an exit state only when the player turned Autosave on; it
    # then overwrites the single "autosave" slot. Off (the default) still
    # flushes the game's own in-game save, it just files no state.
    autosave: bool = False


class VolumeRequest(BaseModel):
    level: Annotated[int, Field(ge=0, le=100)]


class MuteRequest(BaseModel):
    mute: bool | None = None  # None = toggle, True/False = explicit set


class SaveStateRequest(BaseModel):
    # Coarse union bound (widest is the autosave slot); the route validates the
    # exact per-platform ceiling with assert_valid_slot.
    slot: Annotated[int, Field(ge=1, le=MAX_SLOT)] = 1
    # rommking: save into a named slot ("slot1".."slot5", or "autosave" for the
    # timed autosave) that overwrites in place.
    label: Annotated[str | None, Field(pattern=r"^(slot[1-5]|autosave)$")] = None


class SwapDiscRequest(BaseModel):
    file_id: Annotated[int, Field(ge=1)]


class LoadStateRequest(BaseModel):
    # Coarse union bound (widest is the autosave slot); the route validates the
    # exact per-platform ceiling with assert_valid_slot.
    slot: Annotated[int, Field(ge=1, le=MAX_SLOT)] = 1


_TEARDOWN_ERRORS: dict[int | str, dict[str, Any]] = {
    **CLAIM_ERRORS,
    status.HTTP_409_CONFLICT: {
        "description": "Several sessions are active on the platform, none of them belonging to the admin caller, and the request names no container; or the session is changing games."
    },
}


_CONTROL_NOT_FOUND = {
    "description": "No session on this platform matches the request, or no container with the given key serves the platform."
}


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


@protected_route(
    router.post,
    "/sessions/{platform}/save-and-exit",
    [Scope.ROMS_USER_WRITE],
    responses=_TEARDOWN_ERRORS,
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
        assert_valid_slot(platform, req.slot)
    # A swap mid-launch would carry on into a container the exit frees.
    async with game_swap.room_held(session_key):
        return await _save_and_exit(
            request, platform, req, container, session_key, session
        )


async def _save_and_exit(
    request: Request,
    platform: str,
    req: SaveAndExitRequest,
    container: ResolvedContainer,
    session_key: str,
    session: StreamingSession,
) -> SaveAndExitResponse:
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
            label="autosave",
        )
        if req.autosave
        and isinstance(rom_id, int)
        and (saved or not effective_wait)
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
            "description": "The container does not support joining, or the session is changing games."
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

    not_found = f"No active session on platform '{platform}'"
    if found is None:
        raise HTTPException(status_code=404, detail=not_found)
    candidate, session = found

    # A swap checks the next game against the players already seated, so a
    # join must not land between that check and the launch.
    async with game_swap.room_held(candidate.key):
        current = await get_live_session(candidate.key)
        if current is None or not same_claim(current, session):
            raise HTTPException(status_code=404, detail=not_found)
        session = current

        if not session.get("multiplayer"):
            raise HTTPException(
                status_code=403, detail="That session is not open for joining"
            )

        # Joining streams someone else's ROM, so it needs the same visibility
        # policy the claim route enforces. Masked as the not-found above so a
        # hidden ROM's existence stays hidden.
        access.assert_session_rom_visible(request, session, not_found_detail=not_found)

        if not candidate.protocol.supports_join:
            raise HTTPException(
                status_code=409, detail="That container does not support joining"
            )
        # Between two games there is no game to check, and the next one is
        # checked only against the players already in the room.
        if session.get("swapping"):
            raise HTTPException(status_code=409, detail=game_swap.CHANGING_GAMES)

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
        **CLAIM_ERRORS,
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
        **CLAIM_ERRORS,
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
        **CLAIM_ERRORS,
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
    assert_valid_slot(platform, req.slot)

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
                label=req.label,
            )
        )

    return SaveStateResponse(status="saving", slot=req.slot, platform=platform)


@protected_route(
    router.post,
    "/sessions/{platform}/load-state",
    [Scope.ROMS_USER_WRITE],
    responses={
        **CLAIM_ERRORS,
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
    assert_valid_slot(platform, req.slot)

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
        **CLAIM_ERRORS,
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

    if req.file_id not in swappable_disc_file_ids(rom):
        raise HTTPException(status_code=400, detail="File is not a swappable disc")

    library_base = container.library_path
    disc_path = f"{library_base}/{rom_file.full_path}"
    ok = await asyncio.to_thread(commands.swap_disc, container, disc_path)
    if not ok:
        raise HTTPException(status_code=502, detail="Broker failed to swap disc")

    # Resets the TTL as part of the same write.
    await set_session_disc(session_key, req.file_id, session.get("broker_session_id"))
    return SwapDiscResponse(status="ok", file_id=req.file_id, platform=platform)


@protected_route(
    router.delete,
    "/sessions/{platform}",
    [Scope.ROMS_USER_WRITE],
    responses=_TEARDOWN_ERRORS,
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

    # A swap mid-launch would carry on into a container this frees.
    async with game_swap.room_held(session_key):
        proceed, token = await lifecycle.drain_for_teardown(session_key, session)
    if not proceed:
        return ReleaseSessionResponse(status="released", platform=platform)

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
        token=token,
        acting_user_id=request.user.id,
        acting_username=request.user.username,
        reason=reason,
        save=save,
    )
    log.info("session releasing, platform=%s save=%s", platform, save)
    return ReleaseSessionResponse(status="released", platform=platform)
