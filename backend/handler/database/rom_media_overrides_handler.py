from collections.abc import Collection, Mapping, Sequence
from typing import Any

from sqlalchemy import Row, select, update
from sqlalchemy.orm import Session

from config.config_manager import MetadataMediaType
from decorators.database import INJECTED_SESSION, begin_session
from models.rom import (
    MEDIA_OVERRIDES_KEY,
    Rom,
    RomMediaOverride,
    media_overrides_from,
)

from .base_handler import DBBaseHandler


class DBRomMediaOverridesHandler(DBBaseHandler):
    @begin_session
    def get_rom_names(
        self,
        platform_id: int,
        rom_ids: Collection[int] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Row[int, str, str, str, bool, dict[str, Any] | None]]:
        """The id, `fs_path`, `fs_name`, `fs_name_no_ext`, `multi_file` and `manual_metadata` of a platform's roms that have a file, limited to `rom_ids` when given."""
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
        media_type: MetadataMediaType,
        session: Session = INJECTED_SESSION,
    ) -> RomMediaOverride | None:
        manual_metadata = session.scalar(
            select(Rom.manual_metadata).where(Rom.id == rom_id)
        )
        return media_overrides_from(rom_id, manual_metadata).get(media_type)

    @begin_session
    def set_overrides(
        self,
        changes: Mapping[int, Mapping[MetadataMediaType, RomMediaOverride | None]],
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Record or clear media folder overrides in each rom's manual metadata.

        Args:
            changes: The override to record for each media type, keyed by rom id.
                None clears an override, and types left out keep theirs.
        """
        if not changes:
            return
        rows = session.execute(
            select(Rom.id, Rom.manual_metadata)
            .where(Rom.id.in_(changes))
            .with_for_update()
        ).all()
        updates: list[dict[str, Any]] = []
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
            updates.append({"id": rom_id, "manual_metadata": manual})
        if updates:
            session.execute(update(Rom), updates)
