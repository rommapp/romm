from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from itertools import batched
from typing import Final, NamedTuple, cast

from sqlalchemy import Text
from sqlalchemy import cast as sql_cast
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from handler.snapshots.file_key import FileKey
from logger.logger import log
from models.assets import Save, Screenshot, State
from models.channel import Channel
from models.collection import CollectionRom
from models.deleted_asset import DeletedAsset
from models.platform import Platform
from models.play_session import PlaySession
from models.rom import (
    Rom,
    RomNote,
    RomStorefront,
    RomUser,
    RomUserStatus,
    rom_has_file_on_disk,
    rom_without_file,
)
from models.snapshot import Snapshot
from models.steam_library import SteamLibraryEntry
from models.user import User
from utils.database import is_non_blank

from .base_handler import DBBaseHandler
from .roms_handler import FILTER_VALUES_BUMP_KEY
from .snapshots_handler import link_channels_to_keys

# Keeps each IN list well under every database's bound-parameter limit.
STEAM_ID_CHUNK_SIZE = 1000


def _as_utc(value: datetime | None) -> datetime | None:
    """`value` as UTC-aware, since MariaDB reads timezone-aware columns back naive."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


class SteamLibraryChanges(NamedTuple):
    added: list[int]
    removed: list[int]


def _still_linked(session: Session, user_id: int, steam_id: str) -> bool:
    """Whether the user is linked to `steam_id`, locking the row until the write."""
    # Locked so an unlink or relink can't commit between the check and the write.
    linked = session.scalar(
        select(User.steam_id).where(User.id == user_id).with_for_update()
    )
    return linked == steam_id


class StoreOnlyRoms(NamedTuple):
    rom_ids: dict[int, int]
    created_ids: list[int]


class DeletedRom(NamedTuple):
    id: int
    fs_resources_path: str


# A row in any of these holds someone's data on the rom, which deleting it would lose.
USER_DATA_MODELS: Final = (
    SteamLibraryEntry,
    Save,
    State,
    Screenshot,
    Snapshot,
    Channel,
    DeletedAsset,
    RomNote,
    PlaySession,
    CollectionRom,
)


def _rom_user_is_blank(row: RomUser) -> bool:
    return not (
        row.rating
        or row.difficulty
        or row.completion
        or row.backlogged
        or row.now_playing
        or row.hidden
        or row.last_played
        or row.pinned_media is not None
    )


def _holds_user_data(session: Session, rom_id: int, kept_rom_id: int) -> bool:
    """Whether deleting `rom_id` would lose data `kept_rom_id` doesn't also hold."""
    for model in USER_DATA_MODELS:
        if session.scalar(select(model.rom_id).where(model.rom_id == rom_id).limit(1)):
            return True
    kept_statuses = dict(
        session.execute(
            select(RomUser.user_id, RomUser.status).where(RomUser.rom_id == kept_rom_id)
        ).all()
    )
    for row in session.scalars(select(RomUser).where(RomUser.rom_id == rom_id)).all():
        # A status the kept rom has for the same user, such as the completion
        # the achievements sync sets on every copy, is no loss.
        if not _rom_user_is_blank(row):
            return True
        if row.status is not None and kept_statuses.get(row.user_id) != row.status:
            return True
    return False


class DBSteamLibraryHandler(DBBaseHandler):
    @begin_session
    def get_rom_ids_by_steam_app_id(
        self,
        platform_slugs: Sequence[str],
        steam_app_ids: Sequence[int],
        session: Session = INJECTED_SESSION,
    ) -> dict[int, int]:
        """Each Steam app's rom on the given platforms.

        A rom with a file comes first, then a physical game someone added by hand,
        then a store-only rom, and the oldest of those.
        """
        rom_ids: dict[int, int] = {}
        for chunk in batched(steam_app_ids, STEAM_ID_CHUNK_SIZE, strict=False):
            rows = session.execute(
                select(Rom.steam_id, Rom.id)
                .join(Platform, Platform.id == Rom.platform_id)
                .where(Platform.slug.in_(platform_slugs), Rom.steam_id.in_(chunk))
                .order_by(rom_has_file_on_disk().desc(), Rom.is_physical.desc(), Rom.id)
            ).all()
            for app_id, rom_id in rows:
                # The IN filter already excludes a NULL steam_id.
                rom_ids.setdefault(cast(int, app_id), rom_id)
        return rom_ids

    @begin_session
    def add_store_only_roms(
        self, roms: Sequence[Rom], session: Session = INJECTED_SESSION
    ) -> StoreOnlyRoms:
        """Insert store-only roms, reusing the row already at a rom's path.

        Returns:
            Each app's rom id, and the ids of the rows that were inserted.
        """
        rom_ids: dict[int, int] = {}
        created: list[int] = []
        for rom in roms:
            app_id = rom.steam_id
            if app_id is None:
                continue
            try:
                with session.begin_nested():
                    session.add(rom)
                    session.flush()
            except IntegrityError:
                existing = session.scalar(
                    select(Rom).where(
                        Rom.platform_id == rom.platform_id,
                        Rom.full_path_hash == rom.full_path_hash,
                    )
                )
                if existing is None:
                    log.warning(f"Skipping Steam app {app_id}: its rom can't be added")
                    continue
                # An unmatch or a complete rescan can clear it, and the sync
                # finds this rom by it.
                if existing.steam_id is None:
                    existing.steam_id = app_id
                rom_ids[app_id] = existing.id
                continue
            rom_ids[app_id] = rom.id
            created.append(rom.id)
            # Channels left by an earlier copy of this game come back with it.
            link_channels_to_keys(
                session, rom.id, rom.platform_id, [FileKey.of_physical(rom)]
            )
        if created:
            session.info[FILTER_VALUES_BUMP_KEY] = True
        return StoreOnlyRoms(rom_ids=rom_ids, created_ids=created)

    @begin_session
    def delete_superseded_store_only_roms(
        self, kept_rom_ids: Mapping[int, int], session: Session = INJECTED_SESSION
    ) -> list[DeletedRom]:
        """Delete the store-only roms another rom now stands in for, if no one's data is on them.

        Args:
            kept_rom_ids: Each Steam app id's rom, as `get_rom_ids_by_steam_app_id` picks it.

        Returns:
            The deleted roms.
        """
        from handler.database import db_rom_handler

        deleted: list[DeletedRom] = []
        for chunk in batched(kept_rom_ids, STEAM_ID_CHUNK_SIZE, strict=False):
            superseded = session.scalars(
                select(Rom).where(
                    Rom.steam_id.in_(chunk),
                    Rom.storefront == RomStorefront.STEAM,
                    Rom.is_physical.is_(False),
                    Rom.id.not_in([kept_rom_ids[app_id] for app_id in chunk]),
                )
            ).all()
            for rom in superseded:
                kept_rom_id = kept_rom_ids[cast(int, rom.steam_id)]
                if _holds_user_data(session, rom.id, kept_rom_id):
                    continue
                deleted.append(DeletedRom(rom.id, rom.fs_resources_path))
                db_rom_handler.delete_rom(rom.id, session=session)
        return deleted

    @begin_session
    def get_unmatched_store_only_rom_ids(
        self, rom_ids: Sequence[int], session: Session = INJECTED_SESSION
    ) -> list[int]:
        """The store-only roms among `rom_ids` that no metadata source matched yet."""
        # Their Steam id is set at creation, so the cover a match fills in tells instead.
        unmatched: list[int] = []
        for chunk in batched(rom_ids, STEAM_ID_CHUNK_SIZE, strict=False):
            unmatched.extend(
                session.scalars(
                    select(Rom.id).where(
                        Rom.id.in_(chunk),
                        Rom.storefront.is_not(None),
                        ~is_non_blank(Rom.url_cover),
                    )
                ).all()
            )
        return unmatched

    @begin_session
    def get_file_less_rom_ids_without_steam_data(
        self, rom_ids: Sequence[int], session: Session = INJECTED_SESSION
    ) -> list[int]:
        """The roms among `rom_ids` with no file and no Steam match stored yet."""
        # A library scan only walks files, so nothing else fills these in.
        missing: list[int] = []
        for chunk in batched(rom_ids, STEAM_ID_CHUNK_SIZE, strict=False):
            missing.extend(
                session.scalars(
                    select(Rom.id).where(
                        Rom.id.in_(chunk),
                        Rom.steam_id.is_not(None),
                        rom_without_file(),
                        or_(
                            Rom.steam_metadata.is_(None),
                            sql_cast(Rom.steam_metadata, Text).in_(("{}", "null")),
                        ),
                    )
                ).all()
            )
        return missing

    @begin_session
    def get_owned_app_ids(
        self, user_id: int, session: Session = INJECTED_SESSION
    ) -> list[int]:
        return list(
            session.scalars(
                select(SteamLibraryEntry.steam_app_id)
                .where(SteamLibraryEntry.user_id == user_id)
                .order_by(SteamLibraryEntry.steam_app_id)
            ).all()
        )

    @begin_session
    def get_entries(
        self, user_id: int, session: Session = INJECTED_SESSION
    ) -> Sequence[SteamLibraryEntry]:
        return session.scalars(
            select(SteamLibraryEntry).where(SteamLibraryEntry.user_id == user_id)
        ).all()

    @begin_session
    def replace_entries(
        self,
        user_id: int,
        steam_id: str,
        entries: Sequence[SteamLibraryEntry],
        session: Session = INJECTED_SESSION,
    ) -> SteamLibraryChanges | None:
        """Make `entries` the user's whole Steam library, if still linked to `steam_id`.

        Returns:
            The app ids newly owned and the ones no longer owned, or None when
            the user's linked account changed since `entries` were fetched.
        """
        if not _still_linked(session, user_id, steam_id):
            return None

        existing = {
            entry.steam_app_id: entry
            for entry in session.scalars(
                select(SteamLibraryEntry).where(SteamLibraryEntry.user_id == user_id)
            ).all()
        }
        owned = {entry.steam_app_id for entry in entries}

        dropped = [app_id for app_id in existing if app_id not in owned]
        for chunk in batched(dropped, STEAM_ID_CHUNK_SIZE, strict=False):
            session.execute(
                delete(SteamLibraryEntry).where(
                    SteamLibraryEntry.user_id == user_id,
                    SteamLibraryEntry.steam_app_id.in_(chunk),
                )
            )

        added: list[int] = []
        for entry in entries:
            current = existing.get(entry.steam_app_id)
            if current is None:
                entry.user_id = user_id
                session.add(entry)
                added.append(entry.steam_app_id)
                continue
            # Assigning only changes keeps an unchanged game from issuing an UPDATE.
            if current.rom_id != entry.rom_id:
                current.rom_id = entry.rom_id
            if current.playtime_minutes != entry.playtime_minutes:
                current.playtime_minutes = entry.playtime_minutes
            if _as_utc(current.last_played_at) != _as_utc(entry.last_played_at):
                current.last_played_at = entry.last_played_at

        return SteamLibraryChanges(added=added, removed=dropped)

    @begin_session
    def replace_progression(
        self,
        user_id: int,
        steam_id: str,
        progression: Mapping[str, object],
        session: Session = INJECTED_SESSION,
    ) -> bool:
        """Store the user's achievement progression, if still linked to `steam_id`.

        Returns:
            Whether it was stored, which it isn't once the linked account changed.
        """
        if not _still_linked(session, user_id, steam_id):
            return False
        session.execute(
            update(User).where(User.id == user_id).values(steam_progression=progression)
        )
        return True

    @begin_session
    def complete_roms(
        self,
        user_id: int,
        steam_id: str,
        rom_ids: Collection[int],
        session: Session = INJECTED_SESSION,
    ) -> int:
        """Mark `rom_ids` completed for the user, if still linked to `steam_id`.

        Returns:
            How many statuses changed, which is none once the linked account changed.
        """
        from handler.database import db_rom_handler

        if not _still_linked(session, user_id, steam_id):
            return 0
        return db_rom_handler.set_rom_user_statuses(
            user_id,
            dict.fromkeys(rom_ids, RomUserStatus.COMPLETED_100),
            session=session,
        )

    @begin_session
    def delete_entries(
        self, user_id: int, session: Session = INJECTED_SESSION
    ) -> list[int]:
        """Forget the user's Steam library.

        Returns:
            The app ids it owned.
        """
        app_ids = list(
            session.scalars(
                select(SteamLibraryEntry.steam_app_id).where(
                    SteamLibraryEntry.user_id == user_id
                )
            ).all()
        )
        session.execute(
            delete(SteamLibraryEntry).where(SteamLibraryEntry.user_id == user_id)
        )
        return app_ids

    @begin_session
    def get_rom_ids_by_app_ids(
        self, steam_app_ids: Collection[int], session: Session = INJECTED_SESSION
    ) -> list[int]:
        """Every rom with one of the Steam app ids, on any platform."""
        rom_ids: list[int] = []
        for chunk in batched(steam_app_ids, STEAM_ID_CHUNK_SIZE, strict=False):
            rom_ids.extend(
                session.scalars(select(Rom.id).where(Rom.steam_id.in_(chunk))).all()
            )
        return rom_ids
