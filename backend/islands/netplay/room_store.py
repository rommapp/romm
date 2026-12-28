import json
from contextlib import AbstractAsyncContextManager
from typing import Final, NotRequired, Optional, TypedDict, cast

from handler.redis_handler import as_text, async_cache, redis_lock

# The wait outlasts the lease, so a process that died holding a room only delays it.
ROOM_LOCK_LEASE_SECONDS: Final = 10
ROOM_LOCK_TIMEOUT_SECONDS: Final = 15
ROOM_LOCK_POLL_SECONDS: Final = 0.02


class NetplayPlayerInfo(TypedDict):
    socketId: str
    player_name: str
    userid: str | None
    playerId: str | None


class NetplayRoom(TypedDict):
    owner: str
    players: dict[str, NetplayPlayerInfo]
    peers: list[str]
    room_name: str
    game_id: str
    domain: Optional[str]
    password: Optional[str]
    max_players: int
    # User ids by socket id, for the players admitted by their access to the ROM.
    accounts: NotRequired[dict[str, int]]
    # The socket that opened the room, which `owner` no longer names once it leaves.
    opened_by: NotRequired[str]


class NetplayHandler:
    """A class to handle netplay rooms in Redis."""

    def __init__(self) -> None:
        self.hash_name = "netplay:rooms"

    def lock(self, room_id: str) -> AbstractAsyncContextManager[None]:
        """Hold a room across server processes while it is read, changed and saved.

        Not reentrant, and closing a socket leaves its room, so never do that while holding it.
        """
        return redis_lock(
            f"netplay:room-lock:{room_id}",
            timeout_seconds=ROOM_LOCK_TIMEOUT_SECONDS,
            poll_seconds=ROOM_LOCK_POLL_SECONDS,
            lease_seconds=ROOM_LOCK_LEASE_SECONDS,
        )

    async def get(self, room_id: str) -> NetplayRoom | None:
        """Get a room from Redis."""
        room = await async_cache.hget(self.hash_name, room_id)
        return json.loads(room) if room else None

    async def set(self, room_id: str, room_data: NetplayRoom) -> int:
        """Set a room in Redis."""
        return await async_cache.hset(self.hash_name, room_id, json.dumps(room_data))

    async def delete(self, room_ids: list[str]) -> int:
        """Delete a room from Redis."""
        return await async_cache.hdel(self.hash_name, *room_ids)

    async def get_all(self) -> dict[str, NetplayRoom]:
        """Get all rooms from Redis."""
        rooms = cast(dict[str, str], await async_cache.hgetall(self.hash_name))
        return {
            as_text(room_id): json.loads(room_data)
            for room_id, room_data in rooms.items()
        }


netplay_handler = NetplayHandler()
