import asyncio
from typing import Any, cast

from adapters.services.retroachievements_types import RAUserCompletionProgressKind
from handler.auth.constants import Scope
from handler.database import db_rom_handler, db_user_handler
from handler.metadata import meta_ra_handler
from handler.metadata.ra_handler import RAUserProgression
from handler.socket_handler import socket_handler
from logger.logger import log
from models.rom import RomUserStatus
from models.user import User
from tasks.registry import SYNC_RETROACHIEVEMENTS_PROGRESS_SPEC
from tasks.tasks import PeriodicTask
from utils.context import initialize_context

from . import UpdateStats

RA_SYNCED_EVENT = "ra:synced"


def _get_rom_user_status_from_ra_award_kind(
    highest_award_kind: str | None,
) -> RomUserStatus | None:
    """Map a RetroAchievements award kind to a RomUser status.

    Returns:
        - COMPLETED_100 if the user has mastered or completed the game
        - FINISHED if the user has beaten the game (softcore or hardcore)
        - INCOMPLETE if the user has started but not yet beaten the game
        - None if the award kind is unrecognised
    """
    if highest_award_kind in (
        RAUserCompletionProgressKind.MASTERED,
        RAUserCompletionProgressKind.COMPLETED,
    ):
        return RomUserStatus.COMPLETED_100

    if highest_award_kind in (
        RAUserCompletionProgressKind.BEATEN_HARDCORE,
        RAUserCompletionProgressKind.BEATEN_SOFTCORE,
    ):
        return RomUserStatus.FINISHED

    if highest_award_kind is None:
        return RomUserStatus.INCOMPLETE

    return None


def _sync_rom_user_statuses(user: User, user_progression: RAUserProgression) -> None:
    """Update rom_user.status for each game in the user's RA progression.

    The status is always kept in sync with the user's latest RA award so that
    changes (e.g. beating a previously-incomplete game) are reflected on every
    sync run.
    """
    desired: dict[int, RomUserStatus] = {}
    for game_progression in user_progression.get("results", []):
        rom_ra_id = game_progression.get("rom_ra_id")
        if not rom_ra_id:
            continue

        new_status = _get_rom_user_status_from_ra_award_kind(
            game_progression.get("highest_award_kind")
        )
        if new_status is None:
            continue

        desired[rom_ra_id] = new_status

    # One `ra_id` routinely covers several regional ROM rows; each gets synced.
    # `IN` never matches a NULL `ra_id`.
    statuses = {
        rom.id: desired[cast(int, rom.ra_id)]
        for rom in db_rom_handler.get_roms_by_ra_ids(list(desired))
    }
    updated = db_rom_handler.set_rom_user_statuses(user.id, statuses)
    if updated:
        log.debug(f"Set {updated} rom_user statuses for user '{user.username}'")


async def sync_user_progress(user: User, *, refresh_all: bool = False) -> None:
    """Fetch a user's RetroAchievements progression and store it.

    Args:
        refresh_all: re-read every game's details, not only the changed ones.
    """
    ra_username = cast(str, user.ra_username)
    user_progression = await meta_ra_handler.get_user_progression(
        ra_username,
        current_progression=cast(RAUserProgression | None, user.ra_progression),
        refresh_all=refresh_all,
    )
    if not db_user_handler.set_ra_progression(user.id, ra_username, user_progression):
        log.debug(f"Dropped stale RetroAchievements progress for user: {user.username}")
        return
    log.debug(f"Updated RetroAchievements progress for user: {user.username}")
    # A failed status write (e.g. a ROM deleted mid-sync) keeps the progression.
    try:
        _sync_rom_user_statuses(user, user_progression)
    except Exception as e:
        log.error(
            f"Failed to sync RetroAchievements statuses for user: {user.username}, error: {e}"
        )


@initialize_context()
async def _sync_user_progress_by_id(user_id: int, *, refresh_all: bool = False) -> None:
    user = db_user_handler.get_user(user_id)
    if user is None or not user.ra_username or not meta_ra_handler.is_enabled():
        return
    await sync_user_progress(user, refresh_all=refresh_all)


async def _sync_and_report(user_id: int, refresh_all: bool) -> None:
    ok = True
    try:
        await _sync_user_progress_by_id(user_id, refresh_all=refresh_all)
    except Exception:
        log.exception(f"Failed to sync RetroAchievements progress for user {user_id}")
        ok = False
    await socket_handler.emit_to_user(
        user_id, RA_SYNCED_EVENT, {"ok": ok}, scope=Scope.ME_READ
    )


def sync_user_progress_job(user_id: int, refresh_all: bool = False) -> None:
    """RQ job: refresh one user's RetroAchievements progression, then tell their tabs."""
    # A failed job keeps its fixed id, which would refuse the user's next sync.
    try:
        asyncio.run(_sync_and_report(user_id, refresh_all))
    except Exception:
        log.exception(f"Failed to sync RetroAchievements progress for user {user_id}")


class SyncRetroAchievementsProgressTask(PeriodicTask):
    def __init__(self) -> None:
        super().__init__(SYNC_RETROACHIEVEMENTS_PROGRESS_SPEC)

    @initialize_context()
    async def run(self) -> dict[str, Any]:
        update_stats = UpdateStats()

        if not meta_ra_handler.is_enabled():
            log.warning("RetroAchievements API is not enabled, skipping progress sync")
            return update_stats.to_dict()

        log.info("Scheduled RetroAchievements progress sync started...")

        users = db_user_handler.get_users(has_ra_username=True)
        total_users = len(users)
        processed_users = 0

        # Update initial progress
        update_stats.update(processed=processed_users, total=total_users)

        for user in users:
            # `has_ra_username` above filters out users without one.
            try:
                await sync_user_progress(user)
            except Exception as e:
                log.error(
                    f"Failed to update RetroAchievements progress for user: {user.username}, error: {e}"
                )

            processed_users += 1
            update_stats.update(processed=processed_users)

        log.info(
            f"Scheduled RetroAchievements progress sync done. Updated users: {len(users)}"
        )

        return update_stats.to_dict()


sync_retroachievements_progress_task = SyncRetroAchievementsProgressTask()
