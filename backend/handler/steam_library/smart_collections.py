"""Following Steam ownership, completion and new roms into smart collections."""

from collections.abc import Sequence

from handler.database import db_collection_handler, db_steam_library_handler
from logger.logger import log


def refresh_ownership_collections(user_id: int, app_ids: Sequence[int]) -> None:
    """Follow a change in what a user owns into their smart collections filtering on it."""
    try:
        db_collection_handler.refresh_smart_collections_for_roms(
            db_steam_library_handler.get_rom_ids_by_app_ids(app_ids),
            membership_only=True,
            user_id=user_id,
            criterion="owned_on_steam",
        )
    except Exception as e:
        # The ownership change is committed, so a stale count is the worst this costs.
        log.error(f"Couldn't refresh smart collections for Steam apps {app_ids}: {e}")


def refresh_status_collections(user_id: int, rom_ids: Sequence[int]) -> None:
    """Follow roms newly marked completed into the user's smart collections."""
    try:
        db_collection_handler.refresh_smart_collections_for_roms(
            rom_ids, membership_only=True, user_id=user_id
        )
    except Exception as e:
        # The statuses are committed, so a stale count is the worst this costs.
        log.error(f"Couldn't refresh smart collections after Steam completions: {e}")


def refresh_library_collections(rom_ids: Sequence[int]) -> None:
    """Follow roms added to the library into every smart collection they match."""
    if not rom_ids:
        return
    try:
        db_collection_handler.refresh_smart_collections_for_roms(rom_ids)
    except Exception as e:
        # The roms are committed, so a stale count is the worst this costs.
        log.error(f"Couldn't refresh smart collections for new Steam roms: {e}")
