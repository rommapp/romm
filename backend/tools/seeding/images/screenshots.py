import random
from typing import Any

from tools.seeding.chance import Ids, rand_hex
from tools.seeding.library.roms import Game

from handler.filesystem import fs_asset_handler
from models.base import compute_file_name_parts
from models.user import User


def screenshot_rows(
    rng: random.Random, ids: Ids, game: Game, user_id: int
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if rng.random() >= 0.40:
        return rows
    slug = game.platform["slug"]
    for _ in range(rng.randint(1, 5)):
        scid = ids.take("screenshots")
        name = f"{game.facts['title']}-{rand_hex(rng, 3)}.png"
        parts = compute_file_name_parts(name)
        rows.append(
            {
                "id": scid,
                "rom_id": game.id,
                "user_id": user_id,
                "file_name": name,
                "file_name_no_tags": parts.no_tags,
                "file_name_no_ext": parts.no_ext,
                "file_extension": parts.extension,
                "file_path": fs_asset_handler.build_screenshots_file_path(
                    User(id=user_id), slug, game.id
                ),
                "file_size_bytes": rng.randint(20 * 1024, 4 * 1024 * 1024),
                "is_gallery": rng.random() < 0.5,
                "is_public": rng.random() < 0.2,
                "missing_from_fs": False,
                "created_at": game.created,
                "updated_at": game.created,
            }
        )
    return rows
