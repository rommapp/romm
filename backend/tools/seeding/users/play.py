import random
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from tools.seeding.chance import Ids, rand_past
from tools.seeding.library.roms import Game

from models.rom import RomUserStatus


def players_of(rng: random.Random, user_ids: list[int]) -> list[int]:
    return rng.sample(
        user_ids,
        k=min(
            len(user_ids),
            rng.choices([0, 1, 2, 3], weights=[40, 35, 15, 10])[0],
        ),
    )


def rom_user_row(
    rng: random.Random,
    ids: Ids,
    game: Game,
    user_id: int,
    is_main: bool,
    now: datetime,
) -> dict[str, Any]:
    ruid = ids.take("rom_user")
    played = rand_past(rng, now, 120) if rng.random() < 0.7 else None
    return {
        "id": ruid,
        "rom_id": game.id,
        "user_id": user_id,
        "is_main_sibling": is_main,
        "last_played": played,
        "backlogged": rng.random() < 0.2,
        "now_playing": rng.random() < 0.05,
        "hidden": rng.random() < 0.03,
        "rating": rng.randint(0, 10),
        "difficulty": rng.randint(0, 10),
        "completion": rng.randint(0, 100),
        "status": rng.choice(list(RomUserStatus)) if rng.random() < 0.6 else None,
        "created_at": game.created,
        "updated_at": played or game.created,
    }


def play_session_rows(
    rng: random.Random,
    ids: Ids,
    count: int,
    user_ids: list[int],
    user_devices: dict[int, list[str]],
    rom_ids: range,
    now: datetime,
) -> list[dict[str, Any]]:
    rom_id_list = list(rom_ids)
    turns = Counter(rng.choice(user_ids) for _ in range(count))
    return [
        row
        for uid in user_ids
        for row in _timeline(
            rng,
            ids,
            uid,
            turns[uid],
            180,
            user_devices[uid],
            lambda: rng.choice(rom_id_list),
            now,
        )
    ]


def regular_session_rows(
    rng: random.Random,
    ids: Ids,
    user_id: int,
    count: int,
    rom_ids: range,
    now: datetime,
) -> list[dict[str, Any]]:
    """Five years of one person's play, mostly on five favourites."""
    rom_id_list = list(rom_ids)
    favourites = rng.sample(rom_id_list, k=min(5, len(rom_id_list)))

    def pick() -> int:
        return rng.choice(favourites if rng.random() < 0.7 else rom_id_list)

    return _timeline(rng, ids, user_id, count, 1825, [], pick, now)


def _timeline(
    rng: random.Random,
    ids: Ids,
    user_id: int,
    count: int,
    days: int,
    devices: list[str],
    pick_rom: Callable[[], int],
    now: datetime,
) -> list[dict[str, Any]]:
    """Sessions of one user, each in its own slice of time so none overlap."""
    if not count:
        return []
    window = timedelta(days=days) // timedelta(milliseconds=1)
    slot = window // count
    rows = []
    for turn in range(count):
        duration = rng.randint(min(60_000, slot), min(4 * 3600_000, slot))
        start = now - timedelta(
            milliseconds=window - turn * slot - rng.randint(0, slot - duration)
        )
        rows.append(
            {
                "id": ids.take("play_sessions"),
                "user_id": user_id,
                "device_id": rng.choice(devices) if devices else None,
                "rom_id": pick_rom(),
                "save_slot": rng.choice(["1", "2", "auto", None]),
                "start_time": start,
                "end_time": start + timedelta(milliseconds=duration),
                "duration_ms": duration,
                "created_at": start,
                "updated_at": start,
            }
        )
    return rows


def record_plays(
    ids: Ids, rom_users: list[dict[str, Any]], plays: list[dict[str, Any]]
) -> None:
    by_pair = {(row["user_id"], row["rom_id"]): row for row in rom_users}
    for play in plays:
        pair = (play["user_id"], play["rom_id"])
        row = by_pair.get(pair)
        if row is None:
            row = {
                "id": ids.take("rom_user"),
                "rom_id": play["rom_id"],
                "user_id": play["user_id"],
                "is_main_sibling": False,
                "last_played": None,
                "backlogged": False,
                "now_playing": False,
                "hidden": False,
                "rating": 0,
                "difficulty": 0,
                "completion": 0,
                "status": RomUserStatus.INCOMPLETE,
                "created_at": play["start_time"],
                "updated_at": play["start_time"],
            }
            by_pair[pair] = row
            rom_users.append(row)
        if row["last_played"] is None or row["last_played"] < play["end_time"]:
            row["last_played"] = row["updated_at"] = play["end_time"]
