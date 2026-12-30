import random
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
    rows = []
    rom_id_list = list(rom_ids)
    for _ in range(count):
        uid = rng.choice(user_ids)
        dev = rng.choice(user_devices[uid]) if user_devices[uid] else None
        psid = ids.take("play_sessions")
        start = rand_past(rng, now, 180)
        dur = rng.randint(60_000, 4 * 3600_000)
        rows.append(
            {
                "id": psid,
                "user_id": uid,
                "device_id": dev,
                "rom_id": rng.choice(rom_id_list),
                "save_slot": rng.choice(["1", "2", "auto", None]),
                "start_time": start,
                "end_time": start + timedelta(milliseconds=dur),
                "duration_ms": dur,
                "created_at": start,
                "updated_at": start,
            }
        )
    return rows
