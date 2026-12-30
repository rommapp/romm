import hashlib
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from sqlalchemy import Connection, select, update
from tools.seeding.database import Insert, next_id, table
from tools.seeding.files import label, seed_name, slug, write_new

from handler.filesystem import fs_asset_handler
from islands.snapshots.content.manifest import SaveEntry, snapshot_digest
from models.assets import SaveFormat, SaveShape
from models.base import compute_file_name_parts
from models.snapshot import SnapshotKind
from models.user import User


class Moment(NamedTuple):
    key: str
    parent: str | None
    channel: str
    choice: str
    kind: SnapshotKind = SnapshotKind.CHANNEL


MAIN = "Main story"
WREN = "Saved Wren"
OTTO = "Saved Otto"
WREN_FLARE = "Wren holds the flare gun"
OTTO_FLARE = "Otto holds the flare gun"
KEEPER = "Trusted the keeper"
SPEEDRUN = "Speedrun: swim past the bridge"

# fmt: off
STORY = (
    Moment("start",   None,      MAIN,       "A storm hits the harbor"),
    Moment("harbor",  "start",   MAIN,       "Found the lighthouse key"),
    Moment("skip",    "start",   SPEEDRUN,   "Jumped off the pier"),
    Moment("fork",    "harbor",  MAIN,       "Two voices call for help"),
    Moment("wren",    "fork",    WREN,       "Pulled Wren from the water"),
    Moment("otto",    "fork",    OTTO,       "Pulled Otto from the cellar"),
    Moment("swim",    "skip",    SPEEDRUN,   "Swam the channel"),
    Moment("wren_up", "wren",    WREN,       "Climbed the stairs together"),
    Moment("otto_up", "otto",    OTTO,       "Took the tunnel"),
    Moment("keeper",  "harbor",  KEEPER,     "Let the keeper lead"),
    Moment("wren_g",  "wren_up", WREN_FLARE, "Gave Wren the flare gun"),
    Moment("otto_g",  "otto_up", OTTO_FLARE, "Gave Otto the flare gun"),
    Moment("wren_e",  "wren_up", WREN,       "Kept the flare and lit the lamp"),
    Moment("otto_e",  "otto_up", OTTO,       "Kept the flare and left by boat"),
    Moment("wg_end",  "wren_g",  WREN_FLARE, "Wren signals the fleet"),
    Moment("og_end",  "otto_g",  OTTO_FLARE, "Otto burns the bridge"),
    Moment("record",  "swim",    SPEEDRUN,   "Finished in 4 minutes 12"),
    Moment("betray",  "keeper",  KEEPER,     "The keeper locks the door"),
    Moment("offline", "fork",    MAIN,       "Played offline and saved nobody", SnapshotKind.BRANCH),
)
# fmt: on


def branching_story(
    conn: Connection,
    insert: Insert,
    user_id: int,
    first_rom_id: int,
    assets: Path | None,
    now: datetime,
) -> int | None:
    roms, platforms = table("roms"), table("platforms")
    saves = table("saves")
    game = conn.execute(
        select(
            roms.c.id,
            roms.c.name,
            roms.c.platform_id,
            roms.c.fs_name,
            roms.c.fs_size_bytes,
            roms.c.sha1_hash,
            platforms.c.slug,
        )
        .join_from(roms, platforms, roms.c.platform_id == platforms.c.id)
        .where(
            roms.c.id >= first_rom_id,
            roms.c.id.not_in(select(saves.c.rom_id).where(saves.c.user_id == user_id)),
        )
        .order_by(roms.c.id)
        .limit(1)
    ).first()
    if not game:
        return None

    devices_table = table("devices")
    devices = list(
        conn.scalars(
            select(devices_table.c.id)
            .where(devices_table.c.user_id == user_id)
            .order_by(devices_table.c.id)
        )
    )
    channels = {
        name: uuid.uuid5(uuid.NAMESPACE_URL, f"romm-seed/{user_id}/{game.id}/{name}")
        for name in dict.fromkeys(moment.channel for moment in STORY)
    }
    insert(
        conn,
        table("channels"),
        [
            {
                "id": channel_id,
                "user_id": user_id,
                "rom_id": game.id,
                "platform_id": game.platform_id,
                "target_file_hash": game.sha1_hash,
                "target_file_name": game.fs_name,
                "target_file_size": game.fs_size_bytes,
                "label": name,
                "is_public": name == SPEEDRUN,
                "is_hardcore": False,
            }
            for name, channel_id in channels.items()
        ],
    )

    save_id, snapshot_id = next_id(conn, "saves"), next_id(conn, "snapshots")
    placed: dict[str, int] = {}
    current: dict[str, int] = {}
    for index, moment in enumerate(STORY):
        when = now - timedelta(hours=len(STORY) - index)
        device = devices[index % len(devices)] if devices else None
        file_name = seed_name(
            "save",
            save_id,
            "srm",
            game.slug,
            f"rom-{game.id}",
            f"user-{user_id}",
            slug(game.name or ""),
            slug(moment.choice),
        )
        parts = compute_file_name_parts(file_name)
        content = label(
            file=file_name,
            kind="save",
            id=save_id,
            system=game.slug,
            title=game.name,
            rom_id=game.id,
            user_id=user_id,
            choice=moment.choice,
        )
        content_hash = hashlib.md5(content, usedforsecurity=False).hexdigest()
        folder = fs_asset_handler.build_saves_file_path(
            User(id=user_id), game.slug, game.id, "retroarch"
        )
        save: dict[str, Any] = {
            "id": save_id,
            "rom_id": game.id,
            "user_id": user_id,
            "channel_id": channels[moment.channel],
            "file_name": file_name,
            "file_name_no_tags": parts.no_tags,
            "file_name_no_ext": parts.no_ext,
            "file_extension": parts.extension,
            "file_path": folder,
            "file_size_bytes": len(content),
            "emulator": "retroarch",
            "content_hash": content_hash,
            "origin_device_id": device,
            "is_public": False,
            "missing_from_fs": False,
            "created_at": when,
            "updated_at": when,
        }
        insert(conn, saves, [save])
        entry = SaveEntry(content_hash, SaveShape.SINGLE, SaveFormat.NATIVE)
        insert(
            conn,
            table("snapshots"),
            [
                {
                    "id": snapshot_id,
                    "user_id": user_id,
                    "author_user_id": user_id,
                    "rom_id": game.id,
                    "channel_id": channels[moment.channel],
                    "parent_snapshot_id": (
                        placed[moment.parent] if moment.parent else None
                    ),
                    "kind": moment.kind,
                    "is_public": False,
                    "save_id": save_id,
                    "digest": snapshot_digest(entry, {}),
                    "rom_sha1": game.sha1_hash,
                    "is_hardcore": False,
                    "emulator": "retroarch",
                    "origin_device_id": device,
                    "created_at": when,
                    "updated_at": when,
                }
            ],
        )
        if assets:
            write_new(assets / folder / file_name, content)
        placed[moment.key] = snapshot_id
        if moment.kind == SnapshotKind.CHANNEL:
            current[moment.channel] = snapshot_id
        save_id += 1
        snapshot_id += 1

    channels_table = table("channels")
    for name, snapshot in current.items():
        conn.execute(
            update(channels_table)
            .where(channels_table.c.id == channels[name])
            .values(current_snapshot_id=snapshot)
        )
    parents = [moment.parent for moment in STORY if moment.parent]
    insert(
        conn,
        table("snapshot_pins"),
        [
            {"snapshot_id": placed[key], "user_id": user_id}
            for key in dict.fromkeys(parents)
            if parents.count(key) > 1
        ],
    )
    return int(game.id)
