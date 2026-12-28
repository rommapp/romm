from islands.netplay.room_store import netplay_handler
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
        deleted = 0
        for room_id, listed in netplay_rooms.items():
            if listed.get("players"):
                continue
            async with netplay_handler.lock(room_id):
                room = await netplay_handler.get(room_id)
                if room and not room.get("players"):
                    await netplay_handler.delete([room_id])
                    deleted += 1
        if deleted:
            log.info(f"Cleaned up {deleted} empty netplay rooms")


cleanup_netplay_task = CleanupNetplayTask()
