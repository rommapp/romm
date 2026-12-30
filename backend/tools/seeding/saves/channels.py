import random
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Connection, select, update
from tools.seeding.database import Insert, next_id, table

from islands.snapshots.content.manifest import SaveEntry, snapshot_digest
from models.assets import SaveFormat, SaveShape
from models.snapshot import SnapshotKind

SLOT_COUNT = 3


def channels_and_snapshots(
    conn: Connection,
    rng: random.Random,
    insert: Insert,
    now: datetime,
    saves: list[dict[str, Any]],
    states: list[dict[str, Any]],
) -> None:
    roms = table("roms")
    games = {
        r.id: r
        for r in conn.execute(
            select(
                roms.c.id,
                roms.c.platform_id,
                roms.c.fs_name,
                roms.c.fs_size_bytes,
                roms.c.sha1_hash,
            )
        )
    }
    playthroughs: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for save in saves:
        playthroughs.setdefault((save["user_id"], save["rom_id"]), []).append(save)
    banked: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for state in states:
        banked.setdefault((state["user_id"], state["rom_id"]), []).append(state)
    devices = table("devices")
    owned: dict[int, list[str]] = {}
    for device in conn.execute(select(devices.c.id, devices.c.user_id)):
        owned.setdefault(device.user_id, []).append(device.id)

    channels, snapshots, banks, pins, syncs = [], [], [], [], []
    currents: list[tuple[uuid.UUID, int, list[int]]] = []
    snapshot_id = next_id(conn, "snapshots")
    for number, ((user_id, rom_id), versions) in enumerate(playthroughs.items()):
        if number % 2:
            continue
        game = games[rom_id]
        channel_id = uuid.UUID(int=rng.getrandbits(128), version=4)
        channels.append(
            {
                "id": channel_id,
                "user_id": user_id,
                "rom_id": rom_id,
                "platform_id": game.platform_id,
                "target_file_hash": game.sha1_hash,
                "target_file_name": game.fs_name,
                "target_file_size": game.fs_size_bytes,
                "label": rng.choice(["default", "Main run", "100% run", "Speedrun"]),
                "is_public": number % 10 == 0,
                "is_hardcore": False,
            }
        )
        bank_states = banked.get((user_id, rom_id), [])
        parent = None
        for save in versions:
            bank: dict[str, dict[str, str]] = {}
            for slot, state in enumerate(bank_states[:SLOT_COUNT], 1):
                core = state["emulator"] or "seed"
                bank.setdefault(core, {})[str(slot)] = state["content_hash"]
                banks.append(
                    {
                        "snapshot_id": snapshot_id,
                        "core": core,
                        "slot": str(slot),
                        "state_id": state["id"],
                    }
                )
            entry = SaveEntry(save["content_hash"], SaveShape.SINGLE, SaveFormat.NATIVE)
            snapshots.append(
                {
                    "id": snapshot_id,
                    "user_id": user_id,
                    "author_user_id": user_id,
                    "rom_id": rom_id,
                    "channel_id": channel_id,
                    "parent_snapshot_id": parent,
                    "kind": SnapshotKind.CHANNEL,
                    "is_public": False,
                    "save_id": save["id"],
                    "digest": snapshot_digest(entry, bank),
                    "rom_sha1": game.sha1_hash,
                    "is_hardcore": False,
                    "emulator": save["emulator"],
                    "origin_device_id": save["origin_device_id"],
                }
            )
            parent = snapshot_id
            snapshot_id += 1
        assert parent is not None
        currents.append((channel_id, parent, [s["id"] for s in versions]))
        if number % 6 == 0:
            pins.append({"snapshot_id": parent, "user_id": user_id})
        for device_id in owned.get(user_id, [])[:2]:
            syncs.append(
                {
                    "device_id": device_id,
                    "channel_id": channel_id,
                    "base_snapshot_id": parent,
                    "latest_known_id": parent,
                    "synced_at": now - timedelta(days=rng.randint(0, 20)),
                }
            )

    insert(conn, table("channels"), channels)
    for row in snapshots:
        insert(conn, table("snapshots"), [row])
    saves_table, channels_table = table("saves"), table("channels")
    for channel_id, current, save_ids in currents:
        conn.execute(
            update(saves_table)
            .where(saves_table.c.id.in_(save_ids))
            .values(channel_id=channel_id, updated_at=saves_table.c.updated_at)
        )
        conn.execute(
            update(channels_table)
            .where(channels_table.c.id == channel_id)
            .values(current_snapshot_id=current)
        )
    insert(conn, table("snapshot_states"), banks)
    insert(conn, table("snapshot_pins"), pins)
    insert(conn, table("device_channel_sync"), syncs)
