from typing import TypedDict


class RoomsResponse(TypedDict):
    room_name: str
    current: int
    max: int
    player_name: str
    hasPassword: bool
    # The core every player must run.
    core: str
    # Whether each player brings their own game over a link cable.
    link: bool
