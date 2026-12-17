"""Starting a session: claiming a container for a game or for the desktop."""

import asyncio
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Literal, NamedTuple

from fastapi import BackgroundTasks, Body, HTTPException, Request, status
from pydantic import Field, model_validator

from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    get_rom_visibility_filter,
    is_scoped_admin,
)
from handler.redis_handler import async_cache
from islands.streaming import languages
from islands.streaming.adoptions import db_container_adoption_handler
from islands.streaming.config import (
    CONTAINER_NAME_MAX_LENGTH,
    ResolvedContainer,
    container_for_session,
    containers_by_key,
)
from islands.streaming.containers import webstation
from islands.streaming.endpoints.shared import (
    streamable_rom,
    swappable_disc_file_ids,
)
from islands.streaming.protocol import room_url_on
from islands.streaming.responses import (
    ContainerBusyDetail,
    DesktopSessionSchema,
    LaunchingSessionSchema,
    MemoryCardImportRequired,
    MemoryCardSummarySchema,
)
from islands.streaming.session_store import (
    STREAMING_SESSION_TTL_SECONDS,
    StreamingSession,
    StreamingSessionContended,
    claim_gate,
    clear_termination,
    get_abandoned_session,
    get_session,
    hold_session_claim,
    mutate_session,
    session_is_stale,
    session_redis_key,
    stamp_launched,
)
from islands.streaming.sessions import access, launch, lifecycle
from islands.streaming.sync import memory_cards, saves, states
from islands.streaming.sync.lanes import LaneRef, supports_lanes
from logger.logger import log
from models.assets import MemoryCard, MemoryCardVersion
from models.rom import Rom
from utils.m3u import disc_files
from utils.router import APIRouter

router = APIRouter()


class ClaimStreamingSessionRequest(BaseModel):
    rom_id: Annotated[int, Field(ge=1)]
    # Optional state to resume from: the backend pushes its file to the broker
    # before launch and the broker loads its slot once the game is up. Must be
    # the claiming user's own state or a public one shared by another user.
    state_id: Annotated[int, Field(ge=1)] | None = None
    # Optional save archive to restore, the claiming user's own on this ROM.
    # Omitted = on a container that supports save channels (takes a save pick
    # and does not sync whole memory cards), the current of the newest save
    # channel this container can boot, or else the newest one for the
    # container's emulator. Containers that keep their own files or sync whole
    # memory cards never consult save channels.
    save_id: Annotated[int, Field(ge=1)] | None = None
    # Optional save channel (lane) to boot, the claiming user's own on this ROM:
    # its current, or `snapshot_id` on it. The exit files its save on that
    # lane. Not combined with `save_id`.
    channel_id: uuid.UUID | None = None
    snapshot_id: Annotated[int, Field(ge=1)] | None = None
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

    @model_validator(mode="after")
    def _one_save_pick(self) -> "ClaimStreamingSessionRequest":
        if self.snapshot_id is not None and self.channel_id is None:
            raise ValueError("snapshot_id needs channel_id")
        if self.save_id is not None and self.channel_id is not None:
            raise ValueError("pick either save_id or channel_id, not both")
        return self


class DesktopStreamingSessionRequest(BaseModel):
    # The container to open, by the name or key GET /streaming/containers
    # reports. Named rather than pooled: an admin configuring a container
    # needs that one, not whichever is free.
    container: Annotated[str, Field(min_length=1, max_length=CONTAINER_NAME_MAX_LENGTH)]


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


@protected_route(
    router.post,
    "/sessions",
    [Scope.ROMS_USER_WRITE],
    # The prompt for a card the container still holds is a real body the client
    # parses, so it is declared rather than left as an undocumented `detail`.
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The chosen disc is not a disc of this rom, the container does not support save channels or cannot restore the chosen state, save or save channel snapshot, the chosen save channel is hardcore, or the chosen save channel snapshot holds no save."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not allowed to start a streaming session."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID, no container serves its platform, or the chosen state, save, save channel, save channel snapshot or memory card is not one the caller can use for this rom."
        },
        status.HTTP_409_CONFLICT: {
            "model": ContainerBusyDetail,
            "description": "Every container in the platform's first pool is occupied, or the caller already has a session on this platform.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "The request is malformed, names `snapshot_id` without `channel_id`, or names both `save_id` and `channel_id`."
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

    rom, candidates = streamable_rom(request, req.rom_id)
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
    picked_lane: LaneRef | None = None
    if req.save_id is not None:
        picked_save, save_foreign = await asyncio.to_thread(
            saves.resolve_save_archive, request.user.id, rom, reference, req.save_id
        )
    elif req.channel_id is not None:
        picked_save, save_foreign, picked_lane = await asyncio.to_thread(
            saves.resolve_lane_pick,
            request.user.id,
            rom,
            reference,
            req.channel_id,
            req.snapshot_id,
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

    rom_name = launch.rom_label(rom)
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
        resume_slot, state_off_archive, resume_via_import = await launch.plan_resume(
            request.user.id,
            rom,
            container,
            resume_state,
            resume_slot,
            resume_foreign=resume_foreign,
            picked_save=picked_save,
            save_foreign=save_foreign,
            picked_lane=picked_lane,
        )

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
                and start_disc.id in swappable_disc_file_ids(rom)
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
            if req.channel_id is not None and req.snapshot_id is None:
                picked_save, save_foreign, picked_lane = await asyncio.to_thread(
                    saves.resolve_lane_pick,
                    request.user.id,
                    rom,
                    container,
                    req.channel_id,
                    None,
                )
            if (
                resume_state is not None
                and not resume_foreign
                and container.resumes_from_archive
                and supports_lanes(container)
                and req.save_id is None
            ):
                (
                    resume_slot,
                    state_off_archive,
                    resume_via_import,
                ) = await launch.plan_resume(
                    request.user.id,
                    rom,
                    container,
                    resume_state,
                    resume_slot,
                    resume_foreign=False,
                    picked_save=picked_save,
                    save_foreign=save_foreign,
                    picked_lane=picked_lane,
                )

            hydrated = await launch.hydrate_saves(
                request.user.id,
                container,
                rom,
                memory_card,
                picked_save,
                save_foreign=save_foreign,
                import_state=resume_state if resume_via_import else None,
                lane=picked_lane,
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
        lane=hydrated.lane,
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
