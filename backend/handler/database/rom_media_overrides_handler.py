from collections import defaultdict
from collections.abc import Collection, Sequence

from sqlalchemy import Row, delete, select
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from models.rom import Rom, RomMediaOverride, RomMediaType

from .base_handler import DBBaseHandler


class DBRomMediaOverridesHandler(DBBaseHandler):
    @begin_session
    def get_overrides_for_roms(
        self,
        rom_ids: Collection[int],
        session: Session = INJECTED_SESSION,
    ) -> dict[int, list[RomMediaOverride]]:
        """Each rom's overrides, keyed by rom id; a rom with none is left out."""
        if not rom_ids:
            return {}
        by_rom: dict[int, list[RomMediaOverride]] = defaultdict(list)
        for override in session.scalars(
            select(RomMediaOverride).where(RomMediaOverride.rom_id.in_(rom_ids))
        ).all():
            by_rom[override.rom_id].append(override)
        return dict(by_rom)

    @begin_session
    def get_rom_names(
        self,
        platform_id: int,
        rom_ids: Collection[int] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Row[int, str, str, str, bool]]:
        """The id, `fs_path`, `fs_name`, `fs_name_no_ext` and `multi_file` of a platform's roms that have a file, all of them or only `rom_ids`."""
        query = select(
            Rom.id, Rom.fs_path, Rom.fs_name, Rom.fs_name_no_ext, Rom.multi_file
        ).where(Rom.platform_id == platform_id, Rom.fs_name != "")
        if rom_ids is not None:
            query = query.where(Rom.id.in_(rom_ids))
        return session.execute(query).all()

    @begin_session
    def get_roms(
        self,
        rom_ids: Collection[int],
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Rom]:
        if not rom_ids:
            return []
        return session.scalars(select(Rom).where(Rom.id.in_(rom_ids))).all()

    @begin_session
    def get_overrides_for_platform(
        self,
        platform_id: int,
        rom_ids: Collection[int] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[RomMediaOverride]:
        query = (
            select(RomMediaOverride)
            .join(Rom, Rom.id == RomMediaOverride.rom_id)
            .where(Rom.platform_id == platform_id)
        )
        if rom_ids is not None:
            query = query.where(RomMediaOverride.rom_id.in_(rom_ids))
        return session.scalars(query).all()

    @begin_session
    def get_override(
        self,
        rom_id: int,
        media_type: RomMediaType,
        session: Session = INJECTED_SESSION,
    ) -> RomMediaOverride | None:
        return session.scalar(
            select(RomMediaOverride).where(
                RomMediaOverride.rom_id == rom_id,
                RomMediaOverride.media_type == media_type,
            )
        )

    @begin_session
    def set_override(
        self,
        rom_id: int,
        media_type: RomMediaType,
        *,
        file_path: str,
        file_size_bytes: int,
        last_modified: float,
        session: Session = INJECTED_SESSION,
    ) -> RomMediaOverride:
        """Record the file a rom shows for `media_type`, replacing any earlier one."""
        override = session.scalar(
            select(RomMediaOverride).where(
                RomMediaOverride.rom_id == rom_id,
                RomMediaOverride.media_type == media_type,
            )
        )
        if override is None:
            override = RomMediaOverride(rom_id=rom_id, media_type=media_type)
            session.add(override)
        override.file_path = file_path
        override.file_size_bytes = file_size_bytes
        override.last_modified = last_modified
        session.flush()
        return override

    @begin_session
    def delete_overrides(
        self,
        override_ids: Collection[int],
        session: Session = INJECTED_SESSION,
    ) -> None:
        if override_ids:
            session.execute(
                delete(RomMediaOverride)
                .where(RomMediaOverride.id.in_(override_ids))
                .execution_options(synchronize_session=False)
            )
