import asyncio
from typing import Any

from config import STEAM_API_KEY
from endpoints.sockets.scan import ScanPayload, queue_scan
from exceptions.socket_exceptions import NoScanWorkerException
from handler.database import db_user_handler
from handler.scan.sources import MetadataSource, ScanType
from handler.steam_library.achievements import sync_steam_achievements
from handler.steam_library.client import SteamLibraryError
from handler.steam_library.library import sync_steam_library
from logger.logger import log
from models.user import User
from tasks.registry import SYNC_STEAM_LIBRARIES_SPEC
from tasks.tasks import PeriodicTask
from utils.context import initialize_context

from . import UpdateStats


async def _scan_unmatched_roms(
    rom_ids: list[int],
    user_id: int | None,
    apis: list[MetadataSource] | None = None,
) -> None:
    try:
        # A quick scan only reconciles files, so these never get metadata from it.
        await queue_scan(
            ScanPayload(type=ScanType.UNMATCHED, roms_ids=rom_ids, apis=apis),
            started_by_user_id=user_id,
        )
    except NoScanWorkerException:
        log.warning(
            f"No scan worker is running, so {len(rom_ids)} Steam games wait for "
            "the next sync to get their metadata"
        )


@initialize_context()
async def _sync_steam_achievements_by_id(user_id: int) -> None:
    user = db_user_handler.get_user(user_id)
    if user is None or not STEAM_API_KEY:
        return
    await sync_steam_achievements(user)


def sync_steam_achievements_job(user_id: int) -> None:
    """RQ job: read one user's Steam achievement unlocks after a library sync."""
    # A failed job keeps its fixed id, which would refuse the user's next sync.
    try:
        asyncio.run(_sync_steam_achievements_by_id(user_id))
    except Exception:
        log.exception(f"Failed to sync Steam achievements for user {user_id}")


class SyncSteamLibrariesTask(PeriodicTask):
    def __init__(self) -> None:
        super().__init__(SYNC_STEAM_LIBRARIES_SPEC)

    @initialize_context()
    async def run(self, user_id: int | None = None) -> dict[str, Any]:
        """Sync one user's Steam library, or every linked user's.

        Raises:
            SteamLibraryError: The one user asked for can't be synced.
        """
        update_stats = UpdateStats()

        if not STEAM_API_KEY:
            log.warning("STEAM_API_KEY is not set, skipping Steam library sync")
            return update_stats.to_dict()

        users: list[User]
        if user_id is None:
            users = list(db_user_handler.get_users(has_steam_id=True))
        else:
            user = db_user_handler.get_user(user_id)
            users = [user] if user is not None else []
        update_stats.update(processed=0, total=len(users))

        unmatched_rom_ids: list[int] = []
        missing_steam_rom_ids: list[int] = []
        for processed, user in enumerate(users, start=1):
            try:
                result = await sync_steam_library(user)
            except SteamLibraryError as e:
                # A sync someone asked for reports its failure to them.
                if user_id is not None:
                    raise
                log.error(f"Steam library sync failed for {user.username}: {e}")
            else:
                log.info(
                    f"Synced {user.username}'s Steam library: {result.owned} owned, "
                    f"{result.linked} already in the library, {result.created} "
                    f"added, {result.removed} no longer owned, "
                    f"{result.duplicates_removed} duplicates removed"
                )
                unmatched_rom_ids.extend(result.unmatched_rom_ids)
                missing_steam_rom_ids.extend(result.missing_steam_rom_ids)
            update_stats.update(processed=processed)

        if unmatched_rom_ids:
            await _scan_unmatched_roms(sorted(set(unmatched_rom_ids)), user_id)
        # Asking only Steam keeps a game Steam can't find from reaching every
        # other source on each sync.
        if missing_steam_rom_ids:
            await _scan_unmatched_roms(
                sorted(set(missing_steam_rom_ids)), user_id, [MetadataSource.STEAM]
            )

        return update_stats.to_dict()


sync_steam_libraries_task = SyncSteamLibrariesTask()
