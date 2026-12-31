import random
from datetime import datetime, timedelta

from sqlalchemy import Connection
from tools.seeding.database import Insert, table

from models.audit_event import AuditAction


def audit_removed_and_steam(
    conn: Connection,
    rng: random.Random,
    insert: Insert,
    users: list[int],
    rom_ids: list[int],
    now: datetime,
) -> None:
    audits, deleted, steam = [], [], []
    for index, user_id in enumerate(users):
        rom_id = rng.choice(rom_ids)
        audits.append(
            {
                "occurred_at": now - timedelta(days=index),
                "actor_kind": "user",
                "actor_id": user_id,
                "actor_name": "SEED actor",
                "action": AuditAction.ROM_DOWNLOAD,
                "target_type": "rom",
                "target_id": str(rom_id),
                "target_name": "SEED target",
                "data": {},
            }
        )
        deleted.append(
            {
                "user_id": user_id,
                "rom_id": rom_id,
                "slot": "SEED-removed",
                "content_hashes": [f"{index:032x}"],
                "removed_at": {f"{index:032x}": now.isoformat()},
            }
        )
        steam.append(
            {
                "user_id": user_id,
                "rom_id": rom_id,
                "steam_app_id": 10_000 + index,
                "playtime_minutes": rng.randint(1, 500),
                "last_played_at": now,
            }
        )
    insert(conn, table("audit_events"), audits)
    insert(conn, table("deleted_assets"), deleted)
    insert(conn, table("steam_library_entries"), steam)
