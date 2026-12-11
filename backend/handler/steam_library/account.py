"""Linking and unlinking a user's Steam account."""

import re
from typing import Final

from adapters.services.steam import SteamWebAPIError
from adapters.services.steam_types import SteamPlayerSummary
from handler.database import db_steam_library_handler, db_user_handler
from models.user import User

from .client import SteamLibraryError, steam_web_api
from .smart_collections import refresh_ownership_collections

STEAM_ID64_RE: Final = re.compile(r"^7656119\d{10}$")


async def resolve_steam_account(steam_id: str) -> SteamPlayerSummary:
    """Describe the account a signed-in SteamID64 belongs to."""
    if not STEAM_ID64_RE.match(steam_id):
        raise SteamLibraryError(f"{steam_id!r} isn't a SteamID64")
    try:
        summary = await steam_web_api().get_player_summary(steam_id)
    except SteamWebAPIError as exc:
        raise SteamLibraryError(str(exc)) from exc

    if summary is None:
        raise SteamLibraryError(f"No Steam account has the ID {steam_id}")
    return summary


def _forget_library(user_id: int) -> None:
    refresh_ownership_collections(
        user_id, db_steam_library_handler.delete_entries(user_id)
    )


def link_steam_profile(user: User, summary: SteamPlayerSummary) -> User:
    """Link the Steam account `summary` describes, forgetting another one's games."""
    previous = user.steam_id
    # The account changes first, so a sync of the previous one discards its result.
    switched = previous != summary["steamid"]
    changes: dict[str, object] = {
        "steam_id": summary["steamid"],
        "steam_persona_name": summary["personaname"],
    }
    if switched:
        changes["steam_progression"] = {}
    linked = db_user_handler.update_user(user.id, changes)
    if previous and switched:
        _forget_library(user.id)
    return linked


def unlink_steam_profile(user: User) -> User:
    """Unlink a user's Steam account and forget which games it owns."""
    unlinked = db_user_handler.update_user(
        user.id,
        {"steam_id": None, "steam_persona_name": None, "steam_progression": {}},
    )
    _forget_library(user.id)
    return unlinked
