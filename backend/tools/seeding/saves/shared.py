from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, select

from islands.snapshots.content.file_key import FileKey
from islands.snapshots.content.manifest import SaveEntry
from models.rom import RomFile, RomFileCategory


def game_file_keys(conn: Connection) -> dict[int, FileKey]:
    """The channel key of each ROM's first game file."""
    keys: dict[int, FileKey] = {}
    for file in conn.execute(
        select(
            RomFile.rom_id,
            RomFile.sha1_hash,
            RomFile.file_name,
            RomFile.file_size_bytes,
        )
        .where(RomFile.category == RomFileCategory.GAME)
        .order_by(RomFile.id)
    ).all():
        keys.setdefault(
            file.rom_id,
            FileKey(file.sha1_hash, file.file_name, file.file_size_bytes),
        )
    return keys


def save_entry(save: Mapping[str, Any]) -> SaveEntry:
    """The digest's view of a save row."""
    return SaveEntry(save["content_hash"], save["shape"], save["format"])
