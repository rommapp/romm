"""Reading a user's Steam achievements and completing fully unlocked games."""

from collections.abc import Sequence
from time import monotonic
from typing import Final, TypedDict, cast

from rq.exceptions import DuplicateJobError

from adapters.services.steam import SteamWebAPIError
from adapters.services.steam_types import SteamPlayerAchievement
from handler.database import db_steam_library_handler
from handler.redis_handler import low_prio_queue
from logger.logger import log
from models.steam_library import SteamLibraryEntry
from models.user import User
from tasks.registry import SYNC_STEAM_LIBRARIES_SPEC
from utils import int_or_none
from utils.datetime import to_utc

from .client import steam_web_api
from .smart_collections import refresh_status_collections

# Reads per achievements job, so a large first read stays within the job's
# timeout and the rest are read after the next library sync.
STEAM_ACHIEVEMENT_READS_PER_SYNC: Final[int] = 100
# No new read starts after this, leaving room for one slow read and the write
# before the job's timeout.
STEAM_ACHIEVEMENT_READ_SECONDS: Final[float] = SYNC_STEAM_LIBRARIES_SPEC.timeout / 3
# Failed reads in a row that mean Steam itself is struggling.
STEAM_ACHIEVEMENT_FAILURES_IN_A_ROW: Final[int] = 3
# A failed job keeps its fixed id this long, which must not block the next one.
STEAM_ACHIEVEMENTS_SYNC_FAILURE_TTL_SECONDS: Final[int] = 300


class SteamEarnedAchievement(TypedDict):
    api_name: str
    # Epoch seconds.
    unlock_time: int


class SteamUserGameProgression(TypedDict):
    rom_steam_id: int
    # The game's last-played time and playtime when its unlocks were read, to
    # skip it until it is played again.
    rtime_last_played: int | None
    playtime_forever: int
    num_achievements: int
    num_unlocked: int
    earned_achievements: list[SteamEarnedAchievement]


class SteamUserProgression(TypedDict):
    total: int
    results: list[SteamUserGameProgression]


def is_steam_game_completed(progression: SteamUserGameProgression) -> bool:
    """Whether every achievement of the game is unlocked."""
    return 0 < progression["num_achievements"] == progression["num_unlocked"]


def _last_played_epoch(entry: SteamLibraryEntry) -> int | None:
    last_played = entry.last_played_at
    # MariaDB reads the column back naive, and `timestamp()` reads naive as local time.
    return int(to_utc(last_played).timestamp()) if last_played else None


def _game_progression(
    entry: SteamLibraryEntry, achievements: list[SteamPlayerAchievement]
) -> SteamUserGameProgression:
    # Steam's reply arrives even when it strays, and this must pass `UserSchema`.
    named = [
        a
        for a in achievements
        if isinstance(a, dict) and isinstance(a.get("apiname"), str) and a["apiname"]
    ]
    earned = [
        SteamEarnedAchievement(
            # Steam's own "unknown" unlock time is 0.
            api_name=a["apiname"],
            unlock_time=int_or_none(a.get("unlocktime")) or 0,
        )
        for a in named
        if a.get("achieved") == 1
    ]
    return SteamUserGameProgression(
        rom_steam_id=entry.steam_app_id,
        rtime_last_played=_last_played_epoch(entry),
        playtime_forever=entry.playtime_minutes,
        num_achievements=len(named),
        num_unlocked=len(earned),
        earned_achievements=earned,
    )


async def get_steam_progression(
    steam_id: str,
    entries: Sequence[SteamLibraryEntry],
    current: SteamUserProgression | None,
) -> SteamUserProgression:
    """Read the unlocks of the played games in `entries`, up to a budget per sync."""
    known_results = current.get("results", []) if current else []
    current_by_app_id = {p["rom_steam_id"]: p for p in known_results}
    api = steam_web_api()
    results: list[SteamUserGameProgression] = []
    reads = failures_in_a_row = 0
    private = False
    deadline = monotonic() + STEAM_ACHIEVEMENT_READ_SECONDS
    for entry in entries:
        if not entry.playtime_minutes:
            continue

        result = current_by_app_id.get(entry.steam_app_id)
        unchanged = (
            result
            and result["rtime_last_played"] == _last_played_epoch(entry)
            and result["playtime_forever"] == entry.playtime_minutes
        )
        if not (
            unchanged
            or private
            or reads >= STEAM_ACHIEVEMENT_READS_PER_SYNC
            or failures_in_a_row >= STEAM_ACHIEVEMENT_FAILURES_IN_A_ROW
            or monotonic() >= deadline
        ):
            reads += 1
            try:
                achievements = await api.get_player_achievements(
                    steam_id, entry.steam_app_id
                )
            except SteamWebAPIError as exc:
                failures_in_a_row += 1
                log.warning(
                    f"Couldn't read achievements for Steam app {entry.steam_app_id}: {exc}"
                )
            else:
                failures_in_a_row = 0
                if achievements is None:
                    private = True
                else:
                    result = _game_progression(entry, achievements)
        if result:
            results.append(result)

    return SteamUserProgression(total=len(results), results=results)


async def sync_steam_achievements(user: User) -> None:
    """Store the user's unlocks and mark each fully unlocked game as completed."""
    steam_id = user.steam_id
    if not steam_id:
        return

    current = cast(SteamUserProgression | None, user.steam_progression)
    progression = await get_steam_progression(
        steam_id, db_steam_library_handler.get_entries(user.id), current
    )
    if progression != current and not db_steam_library_handler.replace_progression(
        user.id, steam_id, progression
    ):
        return

    # Applied on every run, so a copy matched since the last unlock is completed too.
    completed = [
        game["rom_steam_id"]
        for game in progression["results"]
        if is_steam_game_completed(game)
    ]
    rom_ids = db_steam_library_handler.get_rom_ids_by_app_ids(completed)
    if db_steam_library_handler.complete_roms(user.id, steam_id, rom_ids):
        refresh_status_collections(user.id, rom_ids)


def queue_steam_achievements_sync(user_id: int) -> None:
    """Read the user's unlocks in a job of their own, at most one at a time."""
    try:
        low_prio_queue.enqueue(
            "tasks.scheduled.sync_steam_libraries.sync_steam_achievements_job",
            kwargs={"user_id": user_id},
            job_id=f"steam_achievements_sync_{user_id}",
            unique=True,
            job_timeout=SYNC_STEAM_LIBRARIES_SPEC.timeout,
            result_ttl=0,
            # Not 0: RQ reads a stored 0 back as unset, which means a year.
            failure_ttl=STEAM_ACHIEVEMENTS_SYNC_FAILURE_TTL_SECONDS,
            meta={"task_name": "Steam achievements sync"},
        )
    except DuplicateJobError:
        pass
    except Exception:  # noqa: BLE001 - the next library sync queues it again
        log.exception("Failed to queue a Steam achievements sync")
