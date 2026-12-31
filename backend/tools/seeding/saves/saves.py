import random
from datetime import datetime
from typing import Any

from tools.seeding.chance import Ids, rand_hex, rand_past
from tools.seeding.library.roms import Game

from handler.filesystem import fs_asset_handler
from models.assets import SaveFormat, SaveShape
from models.base import compute_file_name_parts
from models.user import User

EMULATORS = [
    "retroarch",
    "mednafen",
    "mame",
    "snes9x",
    "mupen64plus",
    "pcsx2",
    "ppsspp",
    "dolphin",
    "mgba",
    "desmume",
    "duckstation",
    "flycast",
    "melonds",
]

SAVE_EXTENSIONS = ["srm", "sav", "state", "mcr", "ldci"]


def save_rows(
    rng: random.Random,
    ids: Ids,
    game: Game,
    user_id: int,
    devices: list[str],
    now: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    saves: list[dict[str, Any]] = []
    syncs: list[dict[str, Any]] = []
    if rng.random() >= 0.35:
        return saves, syncs
    slug = game.platform["slug"]
    for _ in range(rng.randint(1, 3)):
        sid = ids.take("saves")
        emu = rng.choice(EMULATORS)
        name = f"{game.facts['title']}.{rng.choice(SAVE_EXTENSIONS)}"
        parts = compute_file_name_parts(name)
        dev = rng.choice(devices) if devices else None
        saves.append(
            {
                "id": sid,
                "rom_id": game.id,
                "user_id": user_id,
                "file_name": name,
                "file_name_no_tags": parts.no_tags,
                "file_name_no_ext": parts.no_ext,
                "file_extension": parts.extension,
                "file_path": fs_asset_handler.build_saves_file_path(
                    User(id=user_id), slug, game.id, emu
                ),
                "file_size_bytes": rng.randint(1024, 8 * 1024 * 1024),
                "emulator": emu,
                "slot": rng.choice(["1", "2", "3", "auto", None]),
                "content_hash": rand_hex(rng, 16),
                "shape": SaveShape.SINGLE,
                "format": SaveFormat.NATIVE,
                "origin_device_id": dev,
                "is_public": rng.random() < 0.1,
                "missing_from_fs": False,
                "created_at": game.created,
                "updated_at": game.created,
            }
        )
        if dev and rng.random() < 0.6:
            syncs.append(
                {
                    "device_id": dev,
                    "save_id": sid,
                    "last_synced_at": rand_past(rng, now, 10),
                    "is_untracked": False,
                    "created_at": game.created,
                    "updated_at": now,
                }
            )
    return saves, syncs
