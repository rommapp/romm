import random
from typing import Any

from tools.seeding.chance import Ids
from tools.seeding.library.roms import Game
from tools.seeding.saves.saves import EMULATORS

from handler.filesystem import fs_asset_handler
from models.base import compute_file_name_parts
from models.user import User

STATE_EXTENSIONS = ["state", "ss0", "ss1", "auto"]


def state_rows(
    rng: random.Random, ids: Ids, game: Game, user_id: int
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if rng.random() >= 0.30:
        return rows
    slug = game.platform["slug"]
    for _ in range(rng.randint(1, 4)):
        stid = ids.take("states")
        emu = rng.choice(EMULATORS)
        name = f"{game.facts['title']}.{rng.choice(STATE_EXTENSIONS)}"
        parts = compute_file_name_parts(name)
        rows.append(
            {
                "id": stid,
                "rom_id": game.id,
                "user_id": user_id,
                "file_name": name,
                "file_name_no_tags": parts.no_tags,
                "file_name_no_ext": parts.no_ext,
                "file_extension": parts.extension,
                "file_path": fs_asset_handler.build_states_file_path(
                    User(id=user_id), slug, game.id, emu
                ),
                "file_size_bytes": rng.randint(64 * 1024, 32 * 1024 * 1024),
                "emulator": emu,
                "is_public": rng.random() < 0.1,
                "missing_from_fs": False,
                "created_at": game.created,
                "updated_at": game.created,
            }
        )
    return rows
