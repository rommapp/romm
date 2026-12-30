import random
from typing import Any

from tools.seeding.chance import Ids
from tools.seeding.library.roms import Game


def note_rows(
    rng: random.Random, ids: Ids, game: Game, user_id: int, number: int
) -> list[dict[str, Any]]:
    if rng.random() >= 0.05:
        return []
    return [
        {
            "id": ids.take("rom_notes"),
            "rom_id": game.id,
            "user_id": user_id,
            "title": f"Notes #{number}",
            "content": "Remember the boss pattern on stage 3.",
            "is_public": rng.random() < 0.3,
            "tags": rng.sample(["tip", "bug", "secret", "todo"], k=rng.randint(0, 2)),
            "created_at": game.created,
            "updated_at": game.created,
        }
    ]
