"""Swapping the game inside a running session."""

import asyncio
from typing import Annotated

from fastapi import Body, HTTPException, Query, Request, status
from pydantic import Field

from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    get_rom_visibility_filter,
)
from handler.database import (
    db_collection_handler,
    db_rom_handler,
)
from islands.streaming.capabilities import (
    MAX_SLOT,
)
from islands.streaming.config import (
    ResolvedContainer,
)
from islands.streaming.endpoints.shared import (
    CLAIM_ERRORS,
    ClaimedAtQuery,
    ContainerQuery,
    assert_valid_slot,
    streamable_rom,
)
from islands.streaming.responses import (
    SwapCandidateSchema,
    SwapCandidatesResponse,
    SwapGameResponse,
)
from islands.streaming.session_store import (
    StreamingSession,
    StreamingSessionContended,
    mutate_session,
    same_claim,
)
from islands.streaming.sessions import access, game_swap, launch
from islands.streaming.sessions.revocation import enforce_on_games
from islands.streaming.sync import states
from logger.logger import log
from models.collection import Collection
from models.rom import Rom
from utils.background_tasks import fire_and_forget
from utils.router import APIRouter

router = APIRouter()


class SwapGameRequest(BaseModel):
    rom_id: Annotated[int, Field(ge=1)]
    # An optional state of the next game to resume from, checked as on a claim.
    state_id: Annotated[int, Field(ge=1)] | None = None
    # The slot the outgoing game's state is saved into. 0 lets the broker choose.
    slot: Annotated[int, Field(ge=0, le=MAX_SLOT)] = 0


async def _host_claim(
    platform: str,
    request: Request,
    container_key: str | None,
    claimed_at: str | None,
) -> tuple[ResolvedContainer, str, StreamingSession]:
    """The caller's own claim on a container that can swap games; admins get 403 too."""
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
    """The collection as it is now, or the same 404 as a missing one when the
    caller may not see it."""
    collection = db_collection_handler.get_collection(
        collection_id, visibility=get_rom_visibility_filter(request)
    )
    if collection is None or (
        collection.user_id != request.user.id and not collection.is_public
    ):
        raise HTTPException(status_code=404, detail="Collection not found")
    return collection


@protected_route(
    router.get,
    "/sessions/{platform}/swap-candidates",
    [Scope.ROMS_READ, Scope.COLLECTIONS_READ],
    responses={
        **CLAIM_ERRORS,
        status.HTTP_400_BAD_REQUEST: {
            "description": "This container cannot swap games in a session."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not the session's host."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No container with the given key serves this platform, or the collection does not exist or is not visible to the caller."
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
    """The games of a collection the host can swap the room to, read live on every call.

    Each game says whether it is `swappable` and, when not, why: `current_game`,
    `not_on_this_station`, `hidden_from_guests` (a player in the room cannot
    see it) or `emulator_cannot_swap`.
    """
    container, session_key, session = await _host_claim(
        platform, request, container_key, claimed_at
    )
    collection, room = await asyncio.gather(
        asyncio.to_thread(_swap_collection, request, collection_id),
        asyncio.to_thread(game_swap.check_room, container, session, request.user.id),
    )
    roms = await asyncio.to_thread(
        db_rom_handler.get_roms_simple_by_ids, list(collection.rom_ids)
    )
    # One config lookup per platform, not per game.
    on_station = {
        slug: game_swap.entry_on_station(slug, container) is not None
        for slug in {rom.platform_slug for rom in roms}
    }

    try:
        await mutate_session(
            session_key,
            {"swap_collection_id": collection.id},
            require=lambda s: same_claim(s, session),
        )
    except StreamingSessionContended:
        log.warning("could not remember the swap collection on %s", session_key)

    candidates = [
        _swap_candidate(rom, session, on_station[rom.platform_slug], room)
        for rom in sorted(roms, key=lambda r: (launch.rom_label(r).casefold(), r.id))
        if access.rom_is_visible(request, rom)
    ]
    return SwapCandidatesResponse(
        collection_id=collection.id,
        collection_name=collection.name,
        candidates=candidates,
    )


def _swap_candidate(
    rom: Rom, session: StreamingSession, on_station: bool, room: game_swap.RoomCheck
) -> SwapCandidateSchema:
    reason = game_swap.candidate_refusal(
        rom,
        session,
        on_station=on_station,
        guests=room.guests,
        can_swap=room.can_swap,
    )
    return SwapCandidateSchema(
        rom_id=rom.id,
        name=launch.rom_label(rom),
        platform=rom.platform_slug,
        path_cover_small=rom.path_cover_small if rom.path_cover_s else None,
        swappable=reason is None,
        reason=reason,
    )


@protected_route(
    router.post,
    "/sessions/{platform}/swap-game",
    [Scope.ROMS_USER_WRITE],
    responses={
        **CLAIM_ERRORS,
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The container cannot swap games, the game is not served by this"
                " station or is already running, or the broker refused the swap."
            )
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller is not the session's host."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The container, the game, its state or the collection does not exist or is not visible to the caller, or the session ended during the swap."
        },
        status.HTTP_409_CONFLICT: {
            "description": (
                "No collection was picked, the game is no longer in it, a player"
                " in the room cannot see it, a swap is already running, or the"
                " broker is busy."
            )
        },
        status.HTTP_502_BAD_GATEWAY: {
            "description": (
                "The broker failed the swap or could not save the state, the"
                " memory card could not be saved, or the room closed during the"
                " swap, which ends the session."
            )
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": (
                "The broker could not be reached, or could not say whether it can"
                " import the chosen state."
            )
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
    """Change the game inside the running room, host only, without anyone rejoining.

    Every player in the room must be able to see the new game. If saving the
    running game fails, it keeps running and the session is unchanged. A
    failed launch leaves the room between games, so the host can pick another
    game or exit, unless the broker closed the room, which ends the session.
    Progress goes out as `streaming:swap-phase`.
    """
    container, session_key, session = await _host_claim(
        platform, request, container_key, claimed_at
    )
    if req.slot:
        assert_valid_slot(platform, req.slot)
    rom, entries = streamable_rom(request, req.rom_id)
    target = next((c for c in entries if c.key == container.key), None)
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
    if rom.id not in collection.rom_ids:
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

    # Before the swap-out, so a state this station cannot resume never stops
    # the running game.
    plan = await launch.plan_resume(
        request.user.id,
        rom,
        target,
        resume_state,
        resume_slot,
        resume_foreign=resume_foreign,
    )

    resumed = await game_swap.run_swap(
        request.user,
        get_rom_visibility_filter(request),
        container,
        target,
        session_key,
        session,
        platform,
        game_swap.SwapPick(rom, req.slot, resume_state, plan, resume_foreign),
    )
    # Access to the new game can change while the old one is still saving.
    fire_and_forget(enforce_on_games([rom.id]))
    return SwapGameResponse(
        status="ok",
        platform=rom.platform_slug,
        container=session_key,
        rom_id=rom.id,
        rom_name=launch.rom_label(rom),
        resume=resumed,
    )
