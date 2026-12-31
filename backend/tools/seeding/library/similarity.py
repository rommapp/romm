from sqlalchemy import Connection, select
from tools.seeding.database import Insert, table


def similar_roms(conn: Connection, insert: Insert, rom_ids: list[int]) -> None:
    pairs = {
        (rom_ids[i], rom_ids[i + 1]) for i in range(0, min(len(rom_ids) - 1, 200), 2)
    }
    pairs |= {(b, a) for a, b in pairs}
    known = table("rom_similarity")
    pairs -= {
        (row.rom_id, row.related_rom_id)
        for row in conn.execute(
            select(known.c.rom_id, known.c.related_rom_id).where(
                known.c.rom_id.in_(rom_ids[:200])
            )
        ).all()
    }
    insert(
        conn,
        known,
        [
            {"rom_id": a, "related_rom_id": b, "score": 0.5, "reasons": []}
            for a, b in sorted(pairs)
        ],
    )
