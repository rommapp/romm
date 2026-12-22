from collections.abc import Collection, Mapping, Sequence
from typing import Any

from sqlalchemy import Row, select, update
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from models.rom import MEDIA_OVERRIDES_KEY, Rom, RomMediaOverride, RomMediaType

from .base_handler import DBBaseHandler


class DBRomMediaOverridesHandler(DBBaseHandler):
    @begin_session
    def get_rom_names(
        self,
        platform_id: int,
        rom_ids: Collection[int] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Row[int, str, str, str, bool, dict[str, Any] | None]]:
        """The id, `fs_path`, `fs_name`, `fs_name_no_ext`, `multi_file` and `manual_metadata` of a platform's roms that have a file, all of them or only `rom_ids`."""
        query = select(
            Rom.id,
            Rom.fs_path,
            Rom.fs_name,
            Rom.fs_name_no_ext,
            Rom.multi_file,
            Rom.manual_metadata,
        ).where(Rom.platform_id == platform_id, Rom.fs_name != "")
        if rom_ids is not None:
            query = query.where(Rom.id.in_(rom_ids))
        return session.execute(query).all()

    @begin_session
    def get_override(
        self,
        rom_id: int,
        media_type: RomMediaType,
        session: Session = INJECTED_SESSION,
    ) -> RomMediaOverride | None:
        manual_metadata = session.scalar(
            select(Rom.manual_metadata).where(Rom.id == rom_id)
        )
        entry = ((manual_metadata or {}).get(MEDIA_OVERRIDES_KEY) or {}).get(
            media_type.value
        )
        return RomMediaOverride.from_json(rom_id, media_type, entry) if entry else None

    @begin_session
    def set_overrides(
        self,
        changes: Mapping[int, Mapping[RomMediaType, RomMediaOverride | None]],
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Record or clear media folder overrides in each rom's manual metadata.

        Args:
            changes: By rom id, the override to record for each media type, or
                None to clear it. Types left out keep their override.
        """
        if not changes:
            return
        rows = session.execute(
            select(Rom.id, Rom.manual_metadata)
            .where(Rom.id.in_(changes))
            .with_for_update()
        ).all()
        for rom_id, manual_metadata in rows:
            manual = dict(manual_metadata or {})
            media = dict(manual.get(MEDIA_OVERRIDES_KEY) or {})
            for media_type, override in changes[rom_id].items():
                if override is None:
                    media.pop(media_type.value, None)
                else:
                    media[media_type.value] = override.to_json()
            if media:
                manual[MEDIA_OVERRIDES_KEY] = media
            else:
                manual.pop(MEDIA_OVERRIDES_KEY, None)
            session.execute(
                update(Rom)
                .where(Rom.id == rom_id)
                .values(manual_metadata=manual)
                .execution_options(synchronize_session=False)
            )
