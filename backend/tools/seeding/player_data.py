import random
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, select
from tools.seeding.database import Insert, table
from tools.seeding.files import game_files, label_assets
from tools.seeding.library.manuals import reading_progress
from tools.seeding.library.music import playlists_and_favorites
from tools.seeding.library.similarity import similar_roms
from tools.seeding.saves.channels import channels_and_snapshots
from tools.seeding.saves.memory_cards import container_adoption, memory_cards
from tools.seeding.saves.story import ADMIN_PLAYTHROUGH, branching_story
from tools.seeding.users.history import audit_removed_and_steam
from tools.seeding.users.inbox import notifications_and_channels
from tools.seeding.users.visibility import hidden_roms_and_overrides


def seed_player_data(
    conn: Connection,
    insert: Insert,
    *,
    seed: int,
    now: datetime,
    user_ids: list[int],
    first_rom_id: int,
    assets: Path | None,
    library: Path | None,
    draw: Callable[..., Any],
) -> None:
    rng = random.Random(seed)  # nosec B311 - fake data, not security-sensitive
    users_table, roms = table("users"), table("roms")
    users = list(
        conn.scalars(
            select(users_table.c.id)
            .where(users_table.c.id.in_(user_ids))
            .order_by(users_table.c.id)
        ).all()
    )
    if not users:
        return
    rom_ids = list(conn.scalars(select(roms.c.id).order_by(roms.c.id)).all())

    saves = label_assets(conn, "saves", users, assets)
    states = label_assets(conn, "states", users, assets)
    label_assets(conn, "screenshots", users, assets, draw)
    game_files(conn, library, first_rom_id)
    channels_and_snapshots(conn, rng, insert, now, saves, states)
    story = branching_story(
        conn, insert, users[0], ADMIN_PLAYTHROUGH, first_rom_id, assets, now
    )
    if story:
        print(f"  branching saves: /rom/{story}?tab=save-data, timeline view")
    memory_cards(conn, insert, users, assets)
    playlists_and_favorites(conn, insert, users)
    reading_progress(conn, insert, users, now)
    if not rom_ids:
        return
    hidden_roms_and_overrides(conn, insert, users, rom_ids)
    notifications_and_channels(conn, insert, users)
    audit_removed_and_steam(conn, rng, insert, users, rom_ids, now)
    container_adoption(conn, insert, users[0])
    similar_roms(conn, insert, rom_ids)
