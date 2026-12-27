"""An in-session game swap: the room lock, picker reasons, phase pushes and the swap itself."""

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, NamedTuple

from fastapi import HTTPException

from config import STREAMING_LAUNCH_TIMEOUT, STREAMING_SAVE_TIMEOUT
from handler.auth.rom_visibility import RomVisibilityFilter, VisibilityColumns
from handler.database import db_permission_handler
from islands.streaming import background, languages
from islands.streaming.config import ResolvedContainer, containers_for_platform
from islands.streaming.containers import broker, webstation
from islands.streaming.notices import push_to_user
from islands.streaming.responses import SwapPhase, SwapPhasePayload, SwapRefusal
from islands.streaming.session_store import (
    StreamingSession,
    StreamingSessionContended,
    get_live_session,
    hold_session_claim,
    mutate_session,
    nx_gate,
    same_claim,
    session_game_id,
)
from islands.streaming.sessions import launch, lifecycle
from islands.streaming.sync import memory_cards, saves, states
from islands.streaming.sync.lanes import lane_record, supports_lanes
from logger.logger import log
from models.assets import MemoryCard, State
from models.rom import Rom
from models.user import KIOSK_USER_ID, User

# Held by a swap, and briefly by a join or a teardown, so none of them runs
# while a swap changes the game. The TTL covers a save, the pulls and two
# launches (a refused default save boots again), so a backend that dies
# mid-swap frees the room once it lapses.
_SWAP_LOCK_KEY_PREFIX = "romm:streaming:swapping:"
_SWAP_LOCK_TTL_SECONDS = STREAMING_SAVE_TIMEOUT + 2 * STREAMING_LAUNCH_TIMEOUT + 180


@asynccontextmanager
async def swap_lock(session_key: str) -> AsyncIterator[bool]:
    """Hold the room's swap lock, yielding False when someone else holds it."""
    async with nx_gate(
        f"{_SWAP_LOCK_KEY_PREFIX}{session_key}", _SWAP_LOCK_TTL_SECONDS
    ) as entered:
        yield entered


CHANGING_GAMES = "That session is changing games, try again shortly"


@asynccontextmanager
async def room_held(session_key: str) -> AsyncIterator[None]:
    """Hold the swap lock for a join or a teardown, raising 409 while a swap runs."""
    async with swap_lock(session_key) as entered:
        if not entered:
            raise HTTPException(status_code=409, detail=CHANGING_GAMES)
        yield


def entry_on_station(
    platform: str, container: ResolvedContainer
) -> ResolvedContainer | None:
    """The entry this container serves the platform with, if any."""
    return next(
        (c for c in containers_for_platform(platform) if c.key == container.key),
        None,
    )


class RoomGuests(NamedTuple):
    """What the players the host let into the room may see."""

    visibilities: tuple[RomVisibilityFilter, ...]
    # A guest RomM cannot check (one without an account, or the broker did not
    # answer) blocks every game, since what they may see is unknown.
    unchecked: bool

    def can_see(self, rom: VisibilityColumns) -> bool:
        return not self.unchecked and all(v.allows(rom) for v in self.visibilities)


def seated_users(status: Mapping[str, Any]) -> dict[Any, str]:
    """The name of each viewer in the broker's status by RomM user id, None for
    those who came by an invite link."""
    viewers = status.get("viewers")
    return {
        viewer.get("user_id"): str(viewer.get("username") or "")
        for viewer in (viewers if isinstance(viewers, list) else [])
        if isinstance(viewer, dict)
    }


def room_guests(status: Mapping[str, Any] | None, host_id: int) -> RoomGuests:
    """The guests seated in the room, read from the broker's status `viewers`.

    A guest who has left may still be listed, which only narrows the choice.
    """
    if status is None:
        return RoomGuests((), unchecked=True)
    guest_ids = seated_users(status).keys() - {host_id}
    known_ids = {
        guest_id
        for guest_id in guest_ids
        if isinstance(guest_id, int) and guest_id != KIOSK_USER_ID
    }
    visibilities = (
        db_permission_handler.get_user_visibilities(known_ids) if known_ids else {}
    )
    return RoomGuests(
        tuple(visibilities.values()),
        # A disabled or deleted account has no visibility, and no seat either:
        # `revocation` takes it away, though the broker may go on listing them.
        unchecked=known_ids != guest_ids,
    )


def finished_swap_out(
    status: Mapping[str, Any] | None, session: StreamingSession, slot: int
) -> dict[str, Any] | None:
    """The report of a swap-out that finished after its request failed, or None
    unless the broker's `last_exit` names the game the session is running."""
    if status is None or status.get("phase") != "swapping":
        return None
    last_exit = status.get("last_exit")
    if not isinstance(last_exit, dict):
        return None
    game_id = last_exit.get("game_id")
    if not game_id or game_id != session_game_id(session):
        return None
    # `last_exit` has no slot, so the requested one stands in, as on an exit.
    return {
        "game_id": game_id,
        "state_saved": bool(last_exit.get("state_saved")),
        "state_slot": slot,
    }


def candidate_refusal(
    rom: Rom,
    session: StreamingSession,
    *,
    on_station: bool,
    guests: RoomGuests,
    can_swap: bool,
) -> SwapRefusal | None:
    """Why the host cannot swap to this rom now, or None when they can.

    Args:
        on_station: True when this container serves the rom's platform.
        guests: the players in the room, every one of whom must see the rom.
        can_swap: True when the broker reports `supports_game_swap` for the
            running game, or when the room is already between two games.
    """
    if rom.id == session.get("rom_id"):
        return "current_game"
    if not on_station:
        return "not_on_this_station"
    if not guests.can_see(rom):
        return "hidden_from_guests"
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
    """Tell the host's tabs how far a swap has got; like every push, it can be lost."""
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


class RoomCheck(NamedTuple):
    """The broker's view of the room, read once per request."""

    can_swap: bool
    guests: RoomGuests


def check_room(
    container: ResolvedContainer, session: StreamingSession, host_id: int
) -> RoomCheck:
    """Whether the room's game can be swapped out now, and who else is in it."""
    status = webstation.session_status(container)
    # Between two games there is nothing to swap out.
    can_swap = status is not None and bool(
        session.get("swapping") or status.get("supports_game_swap")
    )
    return RoomCheck(can_swap, room_guests(status, host_id))


_HIDDEN_FROM_GUESTS = "A player in the room cannot see that game"


async def _assert_guests_can_see(
    container: ResolvedContainer, host_id: int, rom: Rom
) -> None:
    """Raise 409 unless every guest in the room may see `rom`."""
    status = await asyncio.to_thread(webstation.session_status, container)
    guests = await asyncio.to_thread(room_guests, status, host_id)
    if not guests.can_see(rom):
        raise HTTPException(status_code=409, detail=_HIDDEN_FROM_GUESTS)


async def _swap_out_and_collect(
    container: ResolvedContainer,
    session_key: str,
    session: StreamingSession,
    slot: int,
) -> StreamingSession:
    """Save and stop the running game, then file what it left, as an exit does.

    Returns:
        The session as it stands between the two games.

    Raises:
        HTTPException: the broker's refusal, with the game still running; or
            502 when the memory card could not be filed, with the room left
            between games and `memory_card_id` kept so an exit retries it.
    """
    try:
        # route-errors: raises 400, 409, 502, 503
        report = await asyncio.to_thread(webstation.swap_out, container, slot)
    except HTTPException as exc:
        # A timed-out swap-out can still finish, and every retry then gets 409.
        if exc.status_code not in (409, 503):
            raise
        status = await asyncio.to_thread(webstation.session_status, container)
        finished = finished_swap_out(status, session, slot)
        if finished is None:
            raise
        log.info("swap-out on %s finished after its request failed", session_key)
        report = finished

    # Trust the broker's report of which game it stopped over the stored session.
    outgoing: StreamingSession = {**session}
    reported_game = report.get("game_id")
    if isinstance(reported_game, str) and reported_game:
        outgoing["game_id"] = reported_game

    card_safe = await _settle_outgoing_card(container, outgoing)
    await lifecycle.record_play_session(outgoing)
    state_slot = report.get("state_slot")
    await lifecycle.collect_exit_state(
        container,
        outgoing,
        (
            state_slot
            if report.get("state_saved") and isinstance(state_slot, int)
            else None
        ),
    )
    await lifecycle.start_exit_save_pull(container, outgoing, settled=True)

    # Everything from the old game is filed, so an exit from here must not
    # count its playtime or pull its saves a second time.
    between: StreamingSession = {
        "swapping": True,
        "rom_id": None,
        "rom_name": None,
        "game_id": None,
        "disc_file_id": None,
        "disc_swaps": [],
        # The old game's base archive went with its pull; the next game's exit
        # delta must never be merged over it.
        "restored_save_id": None,
        "restored_save_hash": None,
        "restored_without_state": False,
        # Nor may it file on the old game's save channel.
        "lane": None,
    }
    if card_safe:
        # The card is filed and the slot blanked, so an exit from here must
        # not store the blank card as the newest version of the user's card.
        between["memory_card_id"] = None
    stored = await _write_swap_row(session_key, session, between)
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

    Returns:
        False when the session's card could not be filed, so the caller must
        not swap in; True otherwise, including when there is no card to file.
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
    """Before swapping in, retry a card evacuation that a failed swap left pending.

    Raises:
        HTTPException: 502 when the card still could not be filed.
    """
    if not await _settle_outgoing_card(container, session):
        raise HTTPException(status_code=502, detail=_CARD_NOT_SAVED)
    if session.get("memory_card_id") is None or not container.memory_card_sync:
        return session
    cleared: StreamingSession = {"memory_card_id": None}
    stored = await _write_swap_row(session_key, session, cleared)
    return stored if stored is not None else {**session, **cleared}


_SESSION_ENDED = "The session ended during the game swap"


async def _write_swap_row(
    session_key: str, session: StreamingSession, changes: StreamingSession
) -> StreamingSession | None:
    """Write a swap's changes to the session while the claim is still the host's.

    Returns:
        The stored session, or None when the write was contended.

    Raises:
        HTTPException: 404 when the claim was released or replaced mid-swap,
            so nothing more goes onto a container that is no longer the host's.
    """
    try:
        stored = await mutate_session(
            session_key, changes, require=lambda s: same_claim(s, session)
        )
    except StreamingSessionContended:
        return None
    if stored is None:
        raise HTTPException(status_code=404, detail=_SESSION_ENDED)
    return stored


class _SwappedIn(NamedTuple):
    """What a swap-in launched, for the stored session and the response."""

    report: dict[str, Any]
    # Whether the picked state was put back; None when none was picked.
    resumed: bool | None
    card: MemoryCard | None
    # The restored archive, so the next game's exit delta merges over its own,
    # and the save channel its exit files on.
    restored_fields: StreamingSession
    state_core: states.StateCore | None


async def _swap_in(
    user: User,
    visibility: RomVisibilityFilter,
    target: ResolvedContainer,
    session_key: str,
    session: StreamingSession,
    pick: SwapPick,
) -> _SwappedIn:
    """Hydrate the next game's saves and launch it into the waiting room."""
    rom, resume_state, plan = pick.rom, pick.resume_state, pick.plan
    await _assert_guests_can_see(target, user.id, rom)
    # A force-release does not wait for the swap lock, so stop before the
    # next game's files go onto a container the host no longer holds.
    await _assert_still_host(session_key, session)
    card = None
    if target.memory_card_sync:
        card = memory_cards.resolve_card(user.id, target.emulator, None, visibility)
        if card is None:
            card = memory_cards.create_blank_card(
                user.id, target.emulator, rom.platform_id
            )
    await saves.wait_for_save_pull(user.id, rom.id)
    if (
        resume_state is not None
        and not pick.resume_foreign
        and target.resumes_from_archive
        and supports_lanes(target)
    ):
        plan = await launch.plan_resume(
            user.id,
            rom,
            target,
            resume_state,
            plan.resume_slot,
            resume_foreign=False,
        )
    hydrated = await launch.hydrate_saves(
        user.id,
        target,
        rom,
        card,
        resume_state=resume_state,
        resume_via_import=plan.via_import,
    )
    resume_import: launch.ResumeImport = "none"
    if plan.via_import:
        resume_import = "imported" if hydrated.state_imported else "lost"
    elif plan.state_off_archive:
        resume_import = "lost"

    rom_name = launch.rom_label(rom)
    rom_path = f"{target.library_path}/{rom.full_path}"

    def swap_in(archive: str | None) -> dict[str, Any]:
        return webstation.swap_in(
            target,
            emulator=target.emulator,
            user=user,
            rom=launch.rom_body(
                rom, rom_name, rom.platform_slug, rom_path, languages.rom_language(rom)
            ),
            gui_language=languages.gui_language(user),
            archive_path=archive,
            resume_slot=(
                plan.resume_slot
                if launch.resumes_on_launch(
                    target, resume_state is not None, resume_import, archive
                )
                else None
            ),
            memory_card_synced=card is not None,
            firmware=firmware,
        )

    firmware = await asyncio.to_thread(
        webstation.firmware_payload, rom.platform_id, target.library_path
    )
    await _assert_still_host(session_key, session)
    try:
        report, restored = await launch.launch_with_fallback(
            target,
            user.id,
            rom,
            launch.Restored(
                hydrated.path,
                hydrated.restored_save_id,
                hydrated.restored_save_hash,
                hydrated.restored_without_state,
                hydrated.lane,
            ),
            hydrated.native_fallback,
            swap_in,
        )
    except broker.ImportRefusedError as exc:
        raise HTTPException(status_code=400, detail=launch.failure_detail(exc)) from exc

    state_core = await asyncio.to_thread(states.state_core_for, target, report)
    resumed: bool | None = None
    if resume_state is not None:
        resumed = await launch.state_resumed(
            target,
            resume_state,
            resume_import,
            launch.resumes_on_launch(
                target, True, resume_import, restored.archive_path
            ),
            state_core,
        )
    restored_fields: StreamingSession = {
        "restored_save_id": restored.save_id,
        "restored_save_hash": restored.save_hash,
        "restored_without_state": restored.without_state,
        "lane": lane_record(restored.lane),
    }
    return _SwappedIn(report, resumed, card, restored_fields, state_core)


_ROOM_ENDED = "The room closed during the game swap, so start the game again"


async def _room_ended(container: ResolvedContainer) -> bool:
    """Whether the broker answers that it has no session, not merely no answer."""
    status = await asyncio.to_thread(webstation.session_status, container)
    return status is not None and not status.get("active")


async def _running_game_id(container: ResolvedContainer) -> str | None:
    """The broker's ID for the game it runs, for a swap-in reply without one."""
    status = await asyncio.to_thread(webstation.session_status, container)
    game_id = status.get("game_id") if status is not None else None
    return game_id if isinstance(game_id, str) and game_id else None


def _swap_failure_detail(exc: Exception) -> str:
    """The message a failed swap phase sends to the host's tabs."""
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    return "The game swap failed"


class SwapPick(NamedTuple):
    """The game a swap launches, as the route validated it."""

    rom: Rom
    # The slot the outgoing game saves to.
    slot: int
    resume_state: State | None
    plan: launch.ResumePlan
    resume_foreign: bool = False


async def _assert_still_host(session_key: str, session: StreamingSession) -> None:
    """Raise 404 once the host's claim was released or replaced."""
    current = await get_live_session(session_key)
    if current is None or not same_claim(current, session):
        raise HTTPException(status_code=404, detail=_SESSION_ENDED)


async def run_swap(
    user: User,
    visibility: RomVisibilityFilter,
    container: ResolvedContainer,
    target: ResolvedContainer,
    session_key: str,
    session: StreamingSession,
    platform: str,
    pick: SwapPick,
) -> bool | None:
    """Swap the room to the picked game under the swap lock.

    Args:
        container: the host's container, as the claim resolved it.
        target: the same container's entry for the picked game's platform.

    Returns:
        Whether the picked state was put back, None when none was picked.
    """
    rom = pick.rom
    rom_name = launch.rom_label(rom)
    async with swap_lock(session_key) as entered:
        if not entered:
            raise HTTPException(
                status_code=409, detail="A game swap is already running"
            )
        # Read again under the lock: a swap that finished while this request
        # waited has changed the game and the stored session.
        current = await get_live_session(session_key)
        if current is None or not same_claim(current, session):
            raise HTTPException(status_code=404, detail=_SESSION_ENDED)
        session = current
        if rom.id == session.get("rom_id"):
            raise HTTPException(status_code=400, detail="That game is already running")
        await _assert_guests_can_see(container, user.id, rom)
        claim_hold = asyncio.create_task(hold_session_claim(session_key, session))
        # The game a failure is reported against: the old one until the launch.
        phase_rom: Rom | None = None
        phase_name = session.get("rom_name")
        try:
            if not session.get("swapping"):
                await push_phase(
                    session, session_key, platform, "saving", None, phase_name
                )
                session = await _swap_out_and_collect(
                    container, session_key, session, pick.slot
                )
            else:
                session = await _settle_card_between_games(
                    container, session_key, session
                )
            phase_rom, phase_name = rom, rom_name
            await push_phase(session, session_key, platform, "launching", rom, rom_name)
            swapped = await _swap_in(
                user, visibility, target, session_key, session, pick
            )
            game_id = swapped.report.get("game_id") or await _running_game_id(target)
            core_tier = swapped.report.get("core_tier") if target.core else None
            new_game: StreamingSession = {
                "swapping": False,
                "rom_id": rom.id,
                "rom_name": rom_name,
                "platform": rom.platform_slug,
                "disc_file_id": None,
                "disc_swaps": [],
                "game_started_at": datetime.now(timezone.utc).isoformat(),
                "memory_card_id": (
                    swapped.card.id if swapped.card is not None else None
                ),
                "core": target.core,
                "core_tier": core_tier if isinstance(core_tier, str) else None,
                "game_id": game_id if isinstance(game_id, str) and game_id else None,
                **swapped.restored_fields,
            }
            stored = await _write_swap_row(session_key, session, new_game)
        except Exception as exc:
            # A launch that failed past recovery (a wrong core, the broker's
            # swap timeout) ends the room, so the claim goes with it.
            room_ended = phase_rom is not None and await _room_ended(target)
            await push_phase(
                session,
                session_key,
                platform,
                "failed",
                phase_rom,
                phase_name,
                _ROOM_ENDED if room_ended else _swap_failure_detail(exc),
            )
            if room_ended:
                await lifecycle.abort_claim(session_key, session)
                await lifecycle.clear_session_activity(session_key, session)
                raise HTTPException(status_code=502, detail=_ROOM_ENDED) from exc
            raise
        finally:
            claim_hold.cancel()

    if stored is None:
        log.warning("could not record the swapped-in game on %s", session_key)
    else:
        await lifecycle.publish_session_activity(session_key, stored)
        background.spawn_sync_task(
            states.hydrate_states_to_broker(
                user.id,
                rom.id,
                target,
                resume_pushed=bool(swapped.resumed),
                state_core=swapped.state_core,
            )
        )
    # The swap-in starts on the playlist's first disc, as a launch does.
    resume_disc_id = (
        pick.resume_state.disc_file_id
        if swapped.resumed and pick.resume_state is not None
        else None
    )
    if isinstance(resume_disc_id, int):
        background.spawn_sync_task(
            states.restore_session_disc(
                rom.id,
                target,
                session_key,
                file_id=resume_disc_id,
                broker_session_id=session.get("broker_session_id"),
            )
        )
    await push_phase(session, session_key, rom.platform_slug, "ready", rom, rom_name)
    log.info("game swapped, container=%s rom=%s", session_key, rom_name)
    return swapped.resumed
