"""The Steam Web API client every library and achievements call goes through."""

from typing import Final

from adapters.services.steam import SteamWebApiService
from config import STEAM_API_KEY

# Said by every route and job that needs the Web API key.
STEAM_API_KEY_REQUIRED: Final = "Set STEAM_API_KEY to import Steam libraries"


class SteamLibraryError(Exception):
    """A Steam account can't be linked or synced, worded for the user."""


def steam_web_api() -> SteamWebApiService:
    if not STEAM_API_KEY:
        raise SteamLibraryError(STEAM_API_KEY_REQUIRED)
    return SteamWebApiService()
