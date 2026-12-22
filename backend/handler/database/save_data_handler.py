from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import RowMapping, Select, select
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from handler.auth.rom_visibility import RomVisibilityFilter
from models.assets import (
    MemoryCard,
    MemoryCardVersion,
    RomAsset,
    Save,
    Screenshot,
    State,
)
from models.platform import Platform
from models.rom import Rom

from .base_handler import DBBaseHandler
from .memory_cards_handler import without_hidden_platforms


def _rom_asset_query(
    model: type[RomAsset],
    *columns: Any,
    user_id: int,
    visibility: RomVisibilityFilter,
) -> Select[*tuple[Any, ...]]:
    """Select a user's files as plain columns, so that no wide ROM row is loaded."""
    query = (
        select(
            model.file_path,
            model.file_name,
            model.updated_at,
            *columns,
            Platform.fs_slug.label("platform"),
            Rom.name.label("rom_name"),
            Rom.fs_name.label("rom_fs_name"),
            Rom.fs_name_no_ext.label("rom_fs_name_no_ext"),
            Rom.crc_hash.label("rom_crc"),
            Rom.md5_hash.label("rom_md5"),
            Rom.sha1_hash.label("rom_sha1"),
        )
        .select_from(model)
        .join(Rom, Rom.id == model.rom_id)
        .join(Platform, Platform.id == Rom.platform_id)
        .where(model.user_id == user_id)
        .order_by(model.id)
    )
    return visibility.restrict(query, model.rom_id)


class DBSaveDataHandler(DBBaseHandler):
    """Lists the files of a user's save data export across the asset tables."""

    @begin_session
    def get_saves(
        self,
        user_id: int,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[RowMapping]:
        query = _rom_asset_query(
            Save,
            Save.emulator,
            Save.core,
            Save.slot,
            user_id=user_id,
            visibility=visibility,
        )
        return session.execute(query).mappings().all()

    @begin_session
    def get_states(
        self,
        user_id: int,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[RowMapping]:
        query = _rom_asset_query(
            State, State.emulator, State.core, user_id=user_id, visibility=visibility
        )
        return session.execute(query).mappings().all()

    @begin_session
    def get_screenshots(
        self,
        user_id: int,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[RowMapping]:
        query = _rom_asset_query(Screenshot, user_id=user_id, visibility=visibility)
        return session.execute(query).mappings().all()

    @begin_session
    def get_memory_card_versions(
        self,
        user_id: int,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[RowMapping]:
        query: Select[*tuple[Any, ...]] = (
            select(
                MemoryCardVersion.file_path,
                MemoryCardVersion.file_name,
                MemoryCardVersion.updated_at,
                MemoryCard.emulator,
                MemoryCard.name.label("card_name"),
            )
            .select_from(MemoryCardVersion)
            .join(MemoryCard, MemoryCard.id == MemoryCardVersion.memory_card_id)
            .where(MemoryCard.user_id == user_id)
            .order_by(MemoryCardVersion.id)
        )
        return (
            session.execute(without_hidden_platforms(query, visibility))
            .mappings()
            .all()
        )
