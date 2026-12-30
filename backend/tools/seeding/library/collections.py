import random
from datetime import datetime
from typing import Any

from tools.seeding.catalog.pools import GENRES
from tools.seeding.chance import Ids, rand_past


def collection_rows(
    rng: random.Random,
    ids: Ids,
    count: int,
    user_ids: list[int],
    rom_ids: range,
    now: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows, members_rows = [], []
    for c in range(count):
        cid = ids.take("collections")
        owner = rng.choice(user_ids)
        sample_n = rng.randint(10, min(500, len(rom_ids)))
        members = rng.sample(list(rom_ids), k=sample_n)
        created = rand_past(rng, now)
        rows.append(
            {
                "id": cid,
                "name": f"{rng.choice(['Favorites', 'Backlog', 'Co-op Night', 'Speedruns', 'RPG Marathon', 'Childhood'])} {c}",
                "description": "An auto-generated test collection.",
                "is_public": rng.random() < 0.4,
                "is_favorite": c == 0,
                "path_cover_l": "",
                "path_cover_s": "",
                "url_cover": "",
                "user_id": owner,
                "created_at": created,
                "updated_at": created,
            }
        )
        for rid in members:
            members_rows.append(
                {
                    "collection_id": cid,
                    "rom_id": rid,
                    "created_at": created,
                    "updated_at": created,
                }
            )
    return rows, members_rows


def smart_collection_rows(
    rng: random.Random,
    ids: Ids,
    count: int,
    user_ids: list[int],
    rom_ids: range,
    now: datetime,
) -> list[dict[str, Any]]:
    rows = []
    for _ in range(max(1, count // 8)):
        sid = ids.take("smart_collections")
        sample_n = rng.randint(5, min(200, len(rom_ids)))
        members = rng.sample(list(rom_ids), k=sample_n)
        genre = rng.choice(GENRES)
        rows.append(
            {
                "id": sid,
                "name": f"All {genre}",
                "description": f"Every {genre} game.",
                "is_public": rng.random() < 0.5,
                "rom_ids": members,
                "path_covers_small": [],
                "path_covers_large": [],
                "filter_criteria": {"genres": [genre]},
                "user_id": rng.choice(user_ids),
                "created_at": now,
                "updated_at": now,
            }
        )
    return rows
