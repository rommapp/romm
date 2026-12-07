from typing import TypedDict


class ArcadeDBGame(TypedDict, total=False):
    """One romset as the `query_mame` scraper call returns it.

    An image or video URL is an empty string when the set has none.
    """

    index: int
    url: str
    game_name: str
    title: str
    short_title: str
    cloneof: str
    manufacturer: str
    year: str
    genre: str
    serie: str
    players: int
    nplayers: str
    input_controls: str
    input_buttons: int
    buttons_colors: str
    screen_orientation: str
    screen_resolution: str
    status: str
    rate: int
    languages: str
    history: str
    history_copyright_short: str
    history_copyright_long: str
    youtube_video_id: str
    emulator_id: int
    emulator_name: str
    url_image_ingame: str
    url_image_title: str
    url_image_marquee: str
    url_image_cabinet: str
    url_image_flyer: str
    url_icon: str
    url_video_shortplay: str
    url_video_shortplay_hd: str


class ArcadeDBResponse(TypedDict, total=False):
    release: int
    result: list[ArcadeDBGame]
