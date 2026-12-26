from typing import TypedDict

from islands.netplay.room_store import NetplayMode


class RoomsResponse(TypedDict):
    room_name: str
    current: int
    max: int
    player_name: str
    hasPassword: bool
    mode: NetplayMode
    # The core every player must run, in a rollback room.
    core: str | None
    # Whether each player brings their own game over a link cable.
    link: bool
