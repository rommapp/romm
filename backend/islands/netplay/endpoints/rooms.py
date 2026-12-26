import time
from typing import Annotated, Dict

from fastapi import Query, Request, status

from decorators.auth import protected_route
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    can_access,
    get_permissions,
    visible_rom_or_404,
)
from handler.database import db_rom_handler
from islands.netplay.responses import RoomsResponse
from islands.netplay.room_store import (
    NetplayRoom,
    drop_expired_seats,
    netplay_handler,
    room_mode,
)
from models.permission import PermAction, PermEntity
from utils.emulatorjs_cores import LINK_CORES_BY_PLATFORM
from utils.router import APIRouter

router = APIRouter(
    prefix="/netplay",
    tags=["netplay"],
)


DEFAULT_MAX_PLAYERS = 4


def _get_owner_player_name(room: NetplayRoom) -> str:
    owner_sid = room.get("owner")
    if not owner_sid:
        return "Unknown"

    return next(
        (
            p["player_name"]
            for p in room["players"].values()
            if p["socketId"] == owner_sid
        ),
        "Unknown",
    )


def can_link(rom_id: int, core: str) -> bool:
    """Whether the rom's platform can be linked through this core."""
    # Shares the install query, the one that reads a platform slug without the full rom.
    rom = db_rom_handler.get_rom_install_target(rom_id)
    return rom is not None and core in LINK_CORES_BY_PLATFORM.get(rom.platform_slug, [])


def _sees_every_game(request: Request, room: NetplayRoom) -> bool:
    """Whether the caller may see each game in a link room, as both run on every side."""
    can_see = get_permissions(request).can_see_rom
    return all(
        (rom := db_rom_handler.get_rom_visibility(int(game_id))) is not None
        and can_see(rom)
        for game_id in {player["game_id"] for player in room["players"].values()}
    )


def _is_room_open(request: Request, room: NetplayRoom, game_id: int) -> bool:
    if len(room["players"]) >= room["max_players"]:
        return False
    if room_mode(room) == "rollback" and not any(
        player["connected"] for player in room["players"].values()
    ):
        return False
    if room.get("link", False):
        return can_link(game_id, room["core"]) and _sees_every_game(request, room)
    return str(room["game_id"]) == str(game_id)


@protected_route(
    router.get,
    "/list",
    [Scope.ROMS_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No rom the caller can see has this ID."
        }
    },
)
async def get_rooms(
    request: Request,
    game_id: Annotated[
        int,
        Query(
            description=(
                "The ID of the rom. A rom that is unknown or hidden returns 404."
            )
        ),
    ],
) -> Dict[str, RoomsResponse]:
    """List the open netplay rooms for a game, with the link cable rooms it can join from another game. The list is empty when the caller cannot use emulation."""
    visible_rom_or_404(request, db_rom_handler.get_rom_visibility(game_id), game_id)

    # Empty rather than 403, like the streaming joinable list.
    if not can_access(get_permissions(request), PermEntity.EMULATION, PermAction.READ):
        return {}

    netplay_rooms = await netplay_handler.get_all()
    now = time.time()
    for room in netplay_rooms.values():
        drop_expired_seats(room, now)

    open_rooms: Dict[str, RoomsResponse] = {
        session_id: RoomsResponse(
            room_name=room["room_name"],
            current=len(room["players"]),
            max=room["max_players"],
            player_name=_get_owner_player_name(room),
            hasPassword=bool(room["password"]),
            mode=room_mode(room),
            core=room.get("core"),
            link=room.get("link", False),
        )
        for session_id, room in netplay_rooms.items()
        if _is_room_open(request, room, game_id)
    }

    return open_rooms
