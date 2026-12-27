import time

from islands.netplay.room_store import drop_expired_seats, netplay_handler
from logger.logger import log
from tasks.registry import CLEANUP_NETPLAY_SPEC
from tasks.tasks import PeriodicTask


class CleanupNetplayTask(PeriodicTask):
    def __init__(self) -> None:
        super().__init__(CLEANUP_NETPLAY_SPEC)

    async def run(self) -> None:
        if not self.spec.enabled:
            return

        netplay_rooms = await netplay_handler.get_all()
        now = time.time()
        deleted = 0
        for room_id, room in netplay_rooms.items():
            drop_expired_seats(room, now)
            if not room["players"] and await self._delete_if_empty(room_id, now):
                deleted += 1
        if deleted:
            log.info(f"Cleaned up {deleted} empty netplay rooms")

    async def _delete_if_empty(self, room_id: str, now: float) -> bool:
        """Delete a room unless someone came in since it was listed."""
        try:
            async with netplay_handler.lock(room_id):
                room = await netplay_handler.get(room_id)
                if room is None:
                    return False
                drop_expired_seats(room, now)
                if room["players"]:
                    return False
                await netplay_handler.delete([room_id])
                return True
        except TimeoutError:
            # Whoever holds the lock is using the room.
            return False


cleanup_netplay_task = CleanupNetplayTask()
