"""Bring what a user already has open in line with their new permissions."""

import asyncio

from config import DISABLE_LOGS_VIEWER
from handler.database import db_client_token_handler, db_rom_handler
from handler.smart_collections import queue_smart_collections_refresh
from handler.socket_handler import (
    ADMIN_ROOM,
    close_client_token_sockets,
    socket_handler,
)
from islands.netplay.endpoints.sockets import close_unplayable_rooms
from islands.streaming.sessions.revocation import enforce_access
from logger.logger import log
from models.user import Role, User
from utils.background_tasks import fire_and_forget


async def _broadcast_permissions_changed(user_id: int) -> None:
    try:
        await socket_handler.socket_server.emit(
            "permissions:changed", {"user_id": user_id}
        )
    except Exception as e:  # noqa: BLE001
        log.warning(f"Failed to broadcast permissions:changed for user {user_id}: {e}")


async def emit_permissions_changed(*user_ids: int) -> None:
    """Notify clients that the users' effective permissions changed.

    Broadcast (Redis-backed fan-out); the frontend re-fetches `/permissions/me`
    only when the affected user is the current user. Call this from any path that
    mutates a user's role, group, overrides, hidden entities or age settings.
    """
    # The gallery's cached id index, letter index and filter values are computed
    # per user with visibility applied, so they go stale with it.
    db_rom_handler.invalidate_filter_values_cache()
    # In the background, since stopping a container collects its saves first, and
    # even with no user named, since a kiosk visitor follows the default group.
    fire_and_forget(enforce_access(user_ids))
    if not user_ids:
        return
    # Cached smart collection membership leaves out what the owner can't see.
    queue_smart_collections_refresh(user_ids)
    await asyncio.gather(*(_broadcast_permissions_changed(u) for u in user_ids))
    await close_unplayable_rooms(user_ids)
    try:
        token_ids = db_client_token_handler.get_token_ids_by_users(user_ids)
    except Exception:  # noqa: BLE001
        log.warning(f"Failed to look up the tokens of users {user_ids}", exc_info=True)
        return
    await close_client_token_sockets(token_ids, netplay=False)


async def apply_role_change(user: User) -> None:
    """Notify the user's clients of their new role and move their open sockets in or out of the admins' room."""
    await emit_permissions_changed(user.id)
    await socket_handler.set_user_room(
        user.username,
        ADMIN_ROOM,
        joined=user.role == Role.ADMIN and not DISABLE_LOGS_VIEWER,
    )
