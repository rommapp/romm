"""Snapshot queries the rom, save and state handlers share, free of handler.database imports."""

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import (
    ColumnElement,
    and_,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.orm import Session

from islands.snapshots.content.file_key import FileKey
from islands.snapshots.content.manifest import Resolved, SaveEntry
from islands.snapshots.legacy.slots import (
    channel_files,
    channel_label,
    sync_key,
)
from models.assets import Save, Screenshot, State
from models.channel import Channel
from models.rom import Rom, RomFile
from models.snapshot import Snapshot, SnapshotKind, SnapshotState
from utils.sql_dialect import DialectCase


@dataclass
class ReleasedContent:
    """Rows deleted with the snapshots that held them, whose files the caller removes."""

    saves: list[Save] = field(default_factory=list)
    states: list[State] = field(default_factory=list)
    screenshots: list[Screenshot] = field(default_factory=list)


@dataclass(frozen=True)
class SlotHead:
    """A legacy slot's channel current: the save it serves, and since when."""

    save: Save
    channel_id: uuid.UUID
    snapshot_id: int
    current_since: datetime


@dataclass
class ChannelVersions:
    """The save hashes a channel has held as its current, and those its branches hold."""

    currents: set[str] = field(default_factory=set)
    branches: set[str] = field(default_factory=set)


@dataclass
class StoredContent:
    """A snapshot's content rows, keyed the way its manifest is."""

    save: Save | None = None
    states: dict[str, dict[str, State]] = field(default_factory=dict)

    @property
    def state_rows(self) -> list[State]:
        """Every state the bank holds, across cores and slots."""
        return [state for slots in self.states.values() for state in slots.values()]

    def resolved(self) -> Resolved:
        save = (
            SaveEntry(
                hash=self.save.content_hash or "",
                shape=self.save.shape,
                format=self.save.format,
            )
            if self.save
            else None
        )
        bank = {
            core: {slot: state.content_hash or "" for slot, state in slots.items()}
            for core, slots in self.states.items()
        }
        return Resolved(save=save, bank=bank)


def keyed_to(key: FileKey) -> ColumnElement[bool]:
    """Channels keyed to this file, in SQL, as `FileKey.matches` decides in Python."""
    same_name = Channel.target_file_name == key.name
    by_name = and_(
        # MariaDB's collation ignores case and `matches` doesn't; the plain
        # comparison still reads the index.
        DialectCase(
            postgresql=same_name,
            mysql=and_(same_name, func.binary(Channel.target_file_name) == key.name),
        ),
        Channel.target_file_size == key.size,
    )
    if not key.sha1:
        return by_name
    # A channel made before the file was hashed is still keyed by name.
    return or_(
        Channel.target_file_hash == key.sha1,
        and_(Channel.target_file_hash.is_(None), by_name),
    )


def reattach(
    session: Session,
    snapshots: ColumnElement[bool],
    rom_id: int,
    channel_id: uuid.UUID | None = None,
) -> None:
    """Bring the detached snapshots `snapshots` selects back to `rom_id`, with
    the rows they hold and, given `channel_id`, the rows filed under it."""
    held_saves = select(Snapshot.save_id).where(snapshots)
    held_states = (
        select(SnapshotState.state_id)
        .join(Snapshot, SnapshotState.snapshot_id == Snapshot.id)
        .where(snapshots)
    )
    for model, held in ((Save, held_saves), (State, held_states)):
        owned: ColumnElement[bool] = model.id.in_(held)
        if channel_id is not None:
            owned = or_(owned, model.channel_id == channel_id)
        session.execute(
            update(model)
            .where(model.rom_id.is_(None), owned)
            .values(rom_id=rom_id)
            .execution_options(synchronize_session=False)
        )
    session.execute(
        update(Snapshot)
        .where(snapshots, Snapshot.rom_id.is_(None))
        .values(rom_id=rom_id)
        .execution_options(synchronize_session=False)
    )


def link_channels_to_keys(
    session: Session, rom_id: int, platform_id: int, keys: Sequence[FileKey]
) -> None:
    """After a scan or a physical game's creation, reattach detached channels
    whose key is back and rekey the ROM's name-keyed channels to a hash in `keys`."""
    if not keys:
        return
    candidates = session.scalars(
        select(Channel).where(
            or_(
                and_(Channel.rom_id.is_(None), Channel.platform_id == platform_id),
                and_(Channel.rom_id == rom_id, Channel.target_file_hash.is_(None)),
            )
        )
    ).all()
    for channel in candidates:
        channel_key = FileKey.of_channel(channel)
        matches = [key for key in keys if channel_key.matches(key)]
        if not matches:
            continue
        if channel.rom_id is None:
            channel.rom_id = rom_id
            reattach(session, Snapshot.channel_id == channel.id, rom_id, channel.id)
        if channel.target_file_hash is None:
            hashed = next((key.sha1 for key in matches if key.sha1), None)
            if hashed:
                channel.target_file_hash = hashed
    reattach_archival_snapshots(session, rom_id, [key.sha1 for key in keys if key.sha1])


def _is_archival_of(hashes: Collection[str]) -> ColumnElement[bool]:
    """Matches the snapshots of removed ROMs written with one of `hashes`."""
    return and_(
        Snapshot.channel_id.is_(None),
        Snapshot.rom_id.is_(None),
        Snapshot.rom_sha1.in_(hashes),
    )


def link_channels_to_new_roms(
    session: Session, platform_id: int, keys_by_rom: Mapping[int, Sequence[FileKey]]
) -> None:
    """Run `link_channels_to_keys` for ROMs just inserted, which have no channel of their own."""
    hashes = {key.sha1 for keys in keys_by_rom.values() for key in keys if key.sha1}
    is_waiting = session.scalar(
        select(
            or_(
                exists().where(
                    Channel.rom_id.is_(None), Channel.platform_id == platform_id
                ),
                exists().where(_is_archival_of(hashes)),
            )
        )
    )
    if is_waiting:
        for rom_id, keys in keys_by_rom.items():
            link_channels_to_keys(session, rom_id, platform_id, keys)


def reattach_archival_snapshots(
    session: Session, rom_id: int, hashes: Sequence[str]
) -> None:
    """Bring archival snapshots of a removed ROM back to `rom_id` once a scan
    finds a file with the hash they were written with, content included."""
    if not hashes:
        return
    ids = session.scalars(select(Snapshot.id).where(_is_archival_of(hashes))).all()
    if ids:
        reattach(session, Snapshot.id.in_(ids), rom_id)


def move_channels(
    session: Session, rom_id: int, moves: Mapping[FileKey, Sequence[FileKey]]
) -> int:
    """Move the ROM's channels on each replaced file to the first of its targets
    where the user has no channel of that label yet, or else to the last one."""
    if not moves:
        return 0
    targets: dict[uuid.UUID, Sequence[FileKey]] = {}
    channels = session.scalars(select(Channel).where(Channel.rom_id == rom_id)).all()
    for channel in channels:
        key = FileKey.of_channel(channel)
        found = next((new for old, new in moves.items() if key.matches(old)), None)
        if found:
            targets[channel.id] = found
    if not targets:
        return 0
    taken = [
        (c.user_id, c.platform_id, c.label.lower(), FileKey.of_channel(c))
        for c in session.scalars(
            select(Channel).where(
                Channel.id.not_in(targets),
                or_(*(keyed_to(t) for ts in targets.values() for t in ts)),
            )
        ).all()
    ]
    moving: dict[FileKey, list[uuid.UUID]] = {}
    # A channel with one target goes first, so a preferred target can't take its label.
    for channel in sorted(
        (c for c in channels if c.id in targets), key=lambda c: len(targets[c.id])
    ):
        claim = (channel.user_id, channel.platform_id, channel.label.lower())
        target = next(
            (
                t
                for t in targets[channel.id]
                if not any(o[:3] == claim and o[3].matches(t) for o in taken)
            ),
            targets[channel.id][-1],
        )
        taken.append((*claim, target))
        moving.setdefault(target, []).append(channel.id)
    for target, ids in moving.items():
        session.execute(
            update(Channel)
            .where(Channel.id.in_(ids))
            .values(**target.channel_columns(), updated_at=Channel.updated_at)
            .execution_options(synchronize_session=False)
        )
    return sum(len(ids) for ids in moving.values())


def stored_contents(
    session: Session, snapshots: Sequence[Snapshot]
) -> dict[int, StoredContent]:
    """Each snapshot's content rows, in two queries however many there are."""
    save_ids = {s.save_id for s in snapshots if s.save_id is not None}
    saves = (
        {
            save.id: save
            for save in session.scalars(select(Save).where(Save.id.in_(save_ids))).all()
        }
        if save_ids
        else {}
    )
    contents = {
        s.id: StoredContent(save=saves.get(s.save_id) if s.save_id else None)
        for s in snapshots
    }
    if not contents:
        return contents
    rows = session.execute(
        select(SnapshotState, State)
        .join(State, SnapshotState.state_id == State.id)
        .where(SnapshotState.snapshot_id.in_(contents.keys()))
    ).all()
    for entry, state in rows:
        contents[entry.snapshot_id].states.setdefault(entry.core, {})[
            entry.slot
        ] = state
    return contents


def _archival_holding(
    session: Session, save_id: int | None, state_id: int | None
) -> Sequence[Snapshot]:
    query = select(Snapshot).where(Snapshot.kind == SnapshotKind.ARCHIVAL)
    if save_id is not None:
        return session.scalars(query.where(Snapshot.save_id == save_id)).all()
    return session.scalars(
        query.join(SnapshotState, SnapshotState.snapshot_id == Snapshot.id).where(
            SnapshotState.state_id == state_id
        )
    ).all()


def release_backup(
    session: Session, save_id: int | None = None, state_id: int | None = None
) -> None:
    """Take a backup row out of the archival snapshots holding it, so it can be
    deleted. A snapshot left with nothing is deleted with it."""
    for snapshot in _archival_holding(session, save_id, state_id):
        if save_id is not None:
            snapshot.save_id = None
        else:
            session.execute(
                delete(SnapshotState).where(
                    SnapshotState.snapshot_id == snapshot.id,
                    SnapshotState.state_id == state_id,
                )
            )
        session.flush()
        session.refresh(snapshot)
        content = stored_contents(session, [snapshot])[snapshot.id]
        if content.save is None and not content.states:
            session.delete(snapshot)
        else:
            snapshot.digest = content.resolved().digest
    session.flush()


def refresh_backup_digests(
    session: Session, save_id: int | None = None, state_id: int | None = None
) -> None:
    """Recompute the digest of each archival snapshot holding a backup whose bytes changed."""
    for snapshot in _archival_holding(session, save_id, state_id):
        snapshot.digest = (
            stored_contents(session, [snapshot])[snapshot.id].resolved().digest
        )
    session.flush()


def channel_for_slot(
    session: Session, user_id: int, rom_id: int, slot: str, create: bool = True
) -> uuid.UUID | None:
    """The channel a legacy upload to `slot` files its save under, created on
    first use when `create` is set. A linked slot keeps its channel."""
    label = channel_label(slot)
    if label is None:
        return None
    linked = session.scalar(
        select(Save.channel_id)
        .where(
            Save.user_id == user_id,
            Save.rom_id == rom_id,
            Save.slot == slot,
            Save.channel_id.is_not(None),
        )
        .order_by(Save.updated_at.desc())
        .limit(1)
    )
    if linked is not None:
        return linked

    rom = session.get(Rom, rom_id)
    if rom is None:
        return None
    files = channel_files(
        session.scalars(select(RomFile).where(RomFile.rom_id == rom_id))
    )
    key = FileKey.of_physical(rom) if rom.never_has_file else sync_key(files)
    if key is None:
        return None
    named = (
        select(Channel.id)
        .where(
            Channel.user_id == user_id,
            Channel.platform_id == rom.platform_id,
            # Clients vary a slot's case; MariaDB's collation ignores it, PostgreSQL's doesn't.
            func.lower(Channel.label) == label.lower(),
        )
        .order_by(Channel.created_at)
        .limit(1)
    )
    existing = session.scalar(named.where(keyed_to(key)))
    # A file added to the ROM can move its sync file, and the ROM's channel
    # on another of its files is still the slot's.
    others = [k for k in map(FileKey.of_file, files) if k != key]
    if existing is None and others:
        existing = session.scalar(
            named.where(Channel.rom_id == rom_id, or_(*map(keyed_to, others)))
        )
    if existing is not None or not create:
        return existing
    channel = key.new_channel(user_id, rom_id, rom.platform_id, label)
    session.add(channel)
    session.flush()
    return channel.id


def held_ids(
    session: Session,
    model: type[Save | State],
    ids: Collection[int],
    kinds: Sequence[SnapshotKind] | None = None,
) -> set[int]:
    """Which of these save or state rows a snapshot holds, of `kinds` when given."""
    if not ids:
        return set()
    query = (
        select(Snapshot.save_id).where(Snapshot.save_id.in_(ids))
        if model is Save
        else select(SnapshotState.state_id)
        .join(Snapshot, SnapshotState.snapshot_id == Snapshot.id)
        .where(SnapshotState.state_id.in_(ids))
    )
    if kinds is not None:
        query = query.where(Snapshot.kind.in_(kinds))
    return {id for id in session.scalars(query.distinct()).all() if id is not None}


def held_save_ids(session: Session, save_ids: Collection[int]) -> set[int]:
    return held_ids(session, Save, save_ids)
