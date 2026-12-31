import random
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, select
from tools.seeding.chance import Ids
from tools.seeding.database import Insert, table
from tools.seeding.library.rom_files import file_row
from tools.seeding.library.roms import Game

from models.rom import DocSource, RomFileCategory


def manual_file(rng: random.Random, ids: Ids, game: Game) -> dict[str, Any]:
    row = file_row(
        ids,
        game,
        RomFileCategory.MANUAL,
        f"{game.facts['title']} (Manual).pdf",
        0,
    )
    row["file_size_bytes"] = rng.randint(50_000, 5_000_000)
    return row


def reading_progress(
    conn: Connection, insert: Insert, users: list[int], now: datetime
) -> None:
    files = table("rom_files")
    manuals = list(
        conn.scalars(
            select(files.c.id)
            .where(files.c.category == RomFileCategory.MANUAL)
            .order_by(files.c.id)
            .limit(60)
        ).all()
    )
    insert(
        conn,
        table("rom_file_user"),
        [
            {
                "rom_file_id": manual,
                "user_id": user_id,
                "progress": 0.5,
                "last_page": 3,
                "finished": False,
                "last_read_at": now,
            }
            for user_id in users
            for manual in manuals[:5]
        ],
    )
    documented = set(
        conn.scalars(select(table("rom_file_doc_meta").c.rom_file_id)).all()
    )
    insert(
        conn,
        table("rom_file_doc_meta"),
        [
            {
                "rom_file_id": manual,
                "source": DocSource.UPLOAD,
                "title": f"SEED manual {manual}",
                "author": "Seeder",
            }
            for manual in manuals
            if manual not in documented
        ],
    )
