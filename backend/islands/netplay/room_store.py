import json
from contextlib import AbstractAsyncContextManager
from typing import Final, Literal, NotRequired, Optional, TypedDict, cast

from handler.redis_handler import async_cache, redis_lock

# "stream" sends the host's video to the guests; "rollback" runs the game on
# every side and sends only button presses.
type NetplayMode = Literal["stream", "rollback"]

LOCK_TIMEOUT_SECONDS: Final = 10
# Shorter than the wait, so a worker that died holding a room cannot fail the next.
LOCK_LEASE_SECONDS: Final = 5
LOCK_POLL_SECONDS: Final = 0.02


class NetplayPlayerInfo(TypedDict):
    socketId: str
    player_name: str
    userid: str | None
    playerId: str | None
    # Rollback rooms only.
    game_id: NotRequired[str]
    slot: NotRequired[int]
    connected: NotRequired[bool]


class NetplaySeat(TypedDict):
    """Who sits in a rollback room, kept apart from the entries peers receive."""

    user_id: int
    # When a dropped player's seat is given up, or None while they are connected.
    held_until: float | None


class NetplayRoom(TypedDict):
    owner: str
    players: dict[str, NetplayPlayerInfo]
    peers: list[str]
    room_name: str
    game_id: str
    domain: Optional[str]
    password: Optional[str]
    max_players: int
    # Rollback rooms only.
    mode: NotRequired[NetplayMode]
    core: NotRequired[str]
    build: NotRequired[str]
    link: NotRequired[bool]
    seats: NotRequired[dict[str, NetplaySeat]]


def room_mode(room: NetplayRoom) -> NetplayMode:
    return room.get("mode", "stream")


def lowest_free_slot(room: NetplayRoom) -> int:
    taken = {player.get("slot") for player in room["players"].values()}
    return next(slot for slot in range(len(taken) + 1) if slot not in taken)


def remove_player(room: NetplayRoom, player_id: str) -> None:
    """Take a player out, passing an owner's room to the next player."""
    player = room["players"].pop(player_id, None)
    room.get("seats", {}).pop(player_id, None)
    if player and player["socketId"] == room["owner"] and room["players"]:
        room["owner"] = next(iter(room["players"].values()))["socketId"]


def drop_expired_seats(room: NetplayRoom, now: float) -> None:
    """Take out the players whose held seat ran out while no worker was there to free it."""
    for player_id, seat in list(room.get("seats", {}).items()):
        if seat["held_until"] is not None and seat["held_until"] <= now:
            remove_player(room, player_id)


class NetplayHandler:
    """A class to handle netplay rooms in Redis."""

    def __init__(self) -> None:
        self.hash_name = "netplay:rooms"

    def lock(self, room_id: str) -> AbstractAsyncContextManager[None]:
        """Hold a room across every worker while it is read, changed and announced."""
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
