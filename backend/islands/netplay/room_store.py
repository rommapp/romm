import json
from contextlib import AbstractAsyncContextManager
from typing import Final, TypedDict, cast

from handler.redis_handler import async_cache, redis_lock

LOCK_TIMEOUT_SECONDS: Final = 10
# Shorter than the wait, so a lock left by a dead worker expires before the next times out.
LOCK_LEASE_SECONDS: Final = 5
LOCK_POLL_SECONDS: Final = 0.02


class NetplayPlayerInfo(TypedDict):
    socketId: str
    player_name: str
    game_id: str
    slot: int
    connected: bool


class NetplaySeat(TypedDict):
    """Who sits in a room, kept apart from the entries peers receive."""

    user_id: int
    # When a dropped player's seat is given up, or None while they are connected.
    held_until: float | None


class NetplayRoom(TypedDict):
    owner: str
    players: dict[str, NetplayPlayerInfo]
    seats: dict[str, NetplaySeat]
    room_name: str
    game_id: str
    password: str | None
    max_players: int
    core: str
    # The hash of the core's wasm: only identical builds stay in step.
    build: str
    # Whether each player brings their own game over a link cable.
    link: bool


def next_slot(room: NetplayRoom) -> int:
    """The slot after everyone's, since the player with the lowest one hosts."""
    return max((p["slot"] for p in room["players"].values()), default=-1) + 1


def remove_player(room: NetplayRoom, player_id: str) -> None:
    """Take a player out, passing an owner's room to the next player."""
    player = room["players"].pop(player_id, None)
    room["seats"].pop(player_id, None)
    if player and player["socketId"] == room["owner"] and room["players"]:
        heir = min(room["players"].values(), key=lambda p: p["slot"])
        room["owner"] = heir["socketId"]


def drop_expired_seats(room: NetplayRoom, now: float) -> None:
    """Take out the players whose held seat expired while no worker was there to free it."""
    for player_id, seat in list(room["seats"].items()):
        if seat["held_until"] is not None and seat["held_until"] <= now:
            remove_player(room, player_id)


class NetplayHandler:
    """A class to handle netplay rooms in Redis."""

    def __init__(self) -> None:
        # "netplay:rooms" may still hold rooms an older release stored in another shape.
        self.hash_name = "netplay:rollback-rooms"

    def lock(self, room_id: str) -> AbstractAsyncContextManager[None]:
        """Lock a room across all workers while it is read, changed and announced."""
        return redis_lock(
            f"netplay:lock:{room_id}",
            timeout_seconds=LOCK_TIMEOUT_SECONDS,
            lease_seconds=LOCK_LEASE_SECONDS,
            poll_seconds=LOCK_POLL_SECONDS,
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
        return {room_id: json.loads(room_data) for room_id, room_data in rooms.items()}


netplay_handler = NetplayHandler()
