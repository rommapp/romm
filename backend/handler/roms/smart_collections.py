"""Following changes to roms and their files into the cached smart collections."""

from collections.abc import Sequence

from handler.database import db_collection_handler
from logger.logger import log


def refresh_affected_smart_collections(
    rom_ids: Sequence[int], membership_only: bool = False
) -> None:
    """Follow a change into the cached smart collection membership.

    The write has already been committed, so a stale count is the worst this
    can cost, and reporting it back as a failed write would be a lie.
    """
    try:
        db_collection_handler.refresh_smart_collections_for_roms(
            rom_ids, membership_only=membership_only
        )
    except Exception as e:
        log.error(f"Couldn't refresh smart collections for {rom_ids}: {e}")
