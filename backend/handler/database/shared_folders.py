"""Platform rows that name the same library folder, and the ROM hides they share."""

from collections.abc import Collection, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.permission import HiddenEntity, PermEntity
from models.platform import Platform
from models.rom import Rom
from utils.filesystem import platform_folder_key


def twin_platform_ids(session: Session, platform_id: int) -> set[int]:
    """The other platform rows on this platform's folder."""
    folders = {
        id: platform_folder_key(fs_slug)
        for id, fs_slug in session.execute(select(Platform.id, Platform.fs_slug)).all()
    }
    folder = folders.pop(platform_id, None)
    return {id for id, other in folders.items() if other == folder}


def same_name_rom_ids(
    session: Session, fs_name: str, platform_ids: Collection[int]
) -> set[int]:
    """The platforms' ROMs with exactly this name, which a collation can match loosely."""
    if not platform_ids:
        return set()
    return {
        id
        for id, name in session.execute(
            select(Rom.id, Rom.fs_name).where(
                Rom.platform_id.in_(platform_ids), Rom.fs_name == fs_name
            )
        ).all()
        if name == fs_name
    }


def take_over_hides(session: Session, platform_id: int, roms: Sequence[Rom]) -> None:
    """Hide a platform's new ROMs from everyone the same files are hidden from on its twins."""
    platform_ids = twin_platform_ids(session, platform_id)
    if not platform_ids:
        return
    for rom in roms:
        twin_ids = same_name_rom_ids(session, rom.fs_name, platform_ids)
        if not twin_ids:
            continue
        hidden_from = session.execute(
            select(HiddenEntity.user_id, HiddenEntity.group_id)
            .where(
                HiddenEntity.entity == PermEntity.ROMS,
                HiddenEntity.entity_id.in_(twin_ids),
            )
            .distinct()
        ).all()
        session.add_all(
            HiddenEntity(
                entity=PermEntity.ROMS,
                entity_id=rom.id,
                user_id=user_id,
                group_id=group_id,
            )
            for user_id, group_id in hidden_from
        )
