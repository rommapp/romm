"""Ending the streams, and the seats in others' rooms, that a user's access no longer covers."""

import asyncio
from collections.abc import Callable, Collection, Iterable
from typing import Final

from config import KIOSK_MODE
from handler.auth.permissions import ResolvedPermissions, resolve_permissions
from handler.database import db_rom_handler, db_user_handler
from islands.streaming.config import (
    ResolvedContainer,
    container_for_session,
    containers_by_key,
)
from islands.streaming.containers import webstation
from islands.streaming.session_store import (
    StreamingSession,
    get_live_session,
    iter_live_sessions,
    session_is_desktop,
)
from islands.streaming.sessions import access, game_swap, lifecycle
from logger.logger import log
from models.user import KIOSK_USER_ID, User

_ROOM_POLL_SECONDS: Final = 1.0
# The broker refuses a seat change while it runs another operation, such as a save.
_UNSEAT_ATTEMPTS: Final = 5
_UNSEAT_RETRY_SECONDS: Final = 1.0


def _live_permissions(user_id: int) -> ResolvedPermissions | None:
    """The user's permissions as they stand now, None once they are disabled or deleted."""
    if KIOSK_MODE and user_id == KIOSK_USER_ID:
        return resolve_permissions(User.kiosk_mode_user())
    user = db_user_handler.get_user(user_id)
    return resolve_permissions(user) if user is not None and user.enabled else None


def _can_see_game(perms: ResolvedPermissions, session: StreamingSession) -> bool:
    rom_id = session.get("rom_id")
    rom = db_rom_handler.get_rom_visibility(rom_id) if rom_id is not None else None
    return rom is None or perms.can_see_rom(rom)


def may_play(user_id: int, session: StreamingSession) -> bool:
    """Whether the user may still hold this session as its player."""
    perms = _live_permissions(user_id)
    if perms is None:
        return False
    if session_is_desktop(session):
        return perms.is_admin
    return access.allows_starting(perms) and _can_see_game(perms, session)


def may_watch(user_id: int, session: StreamingSession) -> bool:
    """Whether the user may still have a seat in this session, which someone else hosts."""
    perms = _live_permissions(user_id)
    return (
        perms is not None
        and access.allows_joining(perms)
        and _can_see_game(perms, session)
    )


async def enforce_access(user_ids: Collection[int]) -> None:
    """End the users' live sessions they may no longer play, and unseat them from
    the rooms they may no longer watch."""
    await _enforce_on_rooms(
        lambda session: session.get("user_id") in user_ids
        or bool(session.get("multiplayer")),
        user_ids,
    )


async def enforce_on_games(rom_ids: Collection[int]) -> None:
    """End the live sessions of these games whose player may no longer play them,
    and unseat the guests who may no longer watch."""
    await _enforce_on_rooms(lambda session: session.get("rom_id") in rom_ids, None)


async def _enforce_on_rooms(
    concerned: Callable[[StreamingSession], bool], user_ids: Collection[int] | None
) -> None:
    """Check the users, or everyone when None, in each room `concerned` picks."""
    grouped = containers_by_key()
    checks = []
    try:
        async for session_key, session in iter_live_sessions():
            if not concerned(session):
                continue
            container = container_for_session(
                grouped, session_key, session.get("platform")
            )
            if container is not None:
                checks.append(_enforce_on_room(container, session_key, user_ids))
    except Exception:
        log.exception("failed to look for streaming sessions to end")
    for outcome in await asyncio.gather(*checks, return_exceptions=True):
        if isinstance(outcome, Exception):
            log.error("failed to check a streaming session", exc_info=outcome)


async def _enforce_on_room(
    container: ResolvedContainer,
    session_key: str,
    user_ids: Collection[int] | None,
) -> None:
    # A swap or join under way was checked against the old access, so wait for it.
    while True:
        async with game_swap.swap_lock(session_key) as entered:
            if entered:
                session = await get_live_session(session_key)
                if session is None:
                    return
                host_id = session.get("user_id")
                ending = (
                    isinstance(host_id, int)
                    and (user_ids is None or host_id in user_ids)
                    and not may_play(host_id, session)
                )
                if not ending:
                    if session.get("multiplayer"):
                        await _unseat_guests(container, session, user_ids)
                    return
                proceed, token = await lifecycle.drain_for_teardown(
                    session_key, session
                )
                break
        await asyncio.sleep(_ROOM_POLL_SECONDS)

    if proceed:
        await lifecycle.teardown_released_session(
            container,
            session,
            session_key,
            container.platform,
            token=token,
            acting_user_id=None,
            acting_username=None,
            reason=None,
        )


def _revoked_guests(session: StreamingSession, user_ids: Iterable[int]) -> set[int]:
    return {
        user_id
        for user_id in user_ids
        if user_id != session.get("user_id") and not may_watch(user_id, session)
    }


async def _unseat_guests(
    container: ResolvedContainer,
    session: StreamingSession,
    user_ids: Collection[int] | None,
) -> None:
    """Take the users, or any guest when None, out of a room they may no longer
    watch, leaving everyone else in it."""
    revoked: set[int] | None = None
    if user_ids is not None:
        # The shared visitor has no account to be named by, whoever's access changed.
        candidates = {*user_ids, KIOSK_USER_ID} if KIOSK_MODE else user_ids
        revoked = _revoked_guests(session, candidates)
        if not revoked:
            return
    unseated: set[int] = set()
    for attempt in range(_UNSEAT_ATTEMPTS):
        if attempt:
            await asyncio.sleep(_UNSEAT_RETRY_SECONDS)
        status = await asyncio.to_thread(webstation.session_status, container)
        if status is None:
            continue
        seated = game_swap.seated_users(status)
        if revoked is None:
            revoked = _revoked_guests(
                session, (i for i in seated if isinstance(i, int))
            )
        for user_id in (revoked & seated.keys()) - unseated:
            if await asyncio.to_thread(
                webstation.unseat, container, user_id, seated[user_id]
            ):
                unseated.add(user_id)
        if revoked & seated.keys() <= unseated:
            return
    log.warning("could not unseat every revoked guest on %s", container.key)
