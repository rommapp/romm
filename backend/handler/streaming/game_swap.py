"""Changing the game inside a running streaming room (romm-broker#107).

The room lives in one broker, so a swap keeps the claim, the container and
everyone connected to it, and only replaces the game: the broker saves and
stops the running one (swap-out), RomM files what it left behind exactly as it
does after an exit, then the broker launches the next game into the same room
(swap-in). This module holds the parts of that which are not the route itself:
the per-room swap lock, the picker's candidate reasons and the phase push.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from config import STREAMING_LAUNCH_TIMEOUT, STREAMING_SAVE_TIMEOUT
from endpoints.responses.streaming import SwapPhasePayload
from handler.redis_handler import async_cache
from handler.streaming.config import ResolvedContainer, containers_for_platform
from handler.streaming.notices import push_to_user
from handler.streaming.session_store import StreamingSession
from models.rom import Rom

SwapPhase = Literal["saving", "launching", "ready", "failed"]

# Why the picker greys a game out. Machine-readable, so the frontend words them.
SwapRefusal = Literal["current_game", "not_on_this_station", "emulator_cannot_swap"]

# One swap per room at a time. Held for the whole swap, so its TTL covers a
# save, the pulls and a launch; a backend that dies mid-swap frees the room
# once it lapses instead of locking the host out for good.
_SWAP_LOCK_KEY_PREFIX = "romm:streaming:swapping:"
_SWAP_LOCK_TTL_SECONDS = STREAMING_SAVE_TIMEOUT + STREAMING_LAUNCH_TIMEOUT + 120


@asynccontextmanager
async def swap_lock(session_key: str) -> AsyncIterator[bool]:
    """Hold the room's swap lock against a second swap.

    Yields False when another swap of this room is already running, in which
    case the caller must not touch the broker.
    """
    key = f"{_SWAP_LOCK_KEY_PREFIX}{session_key}"
    entered = bool(await async_cache.set(key, "1", nx=True, ex=_SWAP_LOCK_TTL_SECONDS))
    try:
        yield entered
    finally:
        if entered:
            await async_cache.delete(key)


def entry_on_station(
    rom: Rom, container: ResolvedContainer
) -> ResolvedContainer | None:
    """The config entry this container serves the rom's platform with, if any.

    A room lives in one container, so only a game this container serves can be
    swapped in (design D4). The entry, not the running game's, carries the
    emulator and card settings the next game launches with.
    """
    return next(
        (
            c
            for c in containers_for_platform(rom.platform_slug)
            if c.key == container.key
        ),
        None,
    )


def candidate_refusal(
    rom: Rom,
    session: StreamingSession,
    container: ResolvedContainer,
    *,
    can_swap: bool,
) -> SwapRefusal | None:
    """Why the host cannot swap to this rom now, or None when they can.

    Args:
        can_swap: the running game can be swapped out (the broker's
            `supports_game_swap`), or the room is already between two games.
    """
    if rom.id == session.get("rom_id"):
        return "current_game"
    if entry_on_station(rom, container) is None:
        return "not_on_this_station"
    if not can_swap:
        return "emulator_cannot_swap"
    return None


async def push_phase(
    session: StreamingSession,
    session_key: str,
    platform: str,
    phase: SwapPhase,
    rom: Rom | None,
    rom_name: str | None,
    detail: str | None = None,
) -> None:
    """Tell the host's tabs where a swap is. Best-effort, like every push."""
    await push_to_user(
        session.get("user_id"),
        "streaming:swap-phase",
        SwapPhasePayload(
            platform=platform,
            container=session_key,
            claimed_at=str(session.get("claimed_at") or ""),
            phase=phase,
            rom_id=rom.id if rom is not None else None,
            rom_name=rom_name,
            detail=detail,
        ).model_dump(),
    )
