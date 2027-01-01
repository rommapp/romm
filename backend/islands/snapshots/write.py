"""`write_snapshot`, the one path that stores a save, a state or a snapshot."""

import asyncio
import enum
import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, Literal

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from handler.assets.store import (
    AssetContent,
    claim_screenshot_name,
    remove_asset_file,
    reserve_version_name,
)
from handler.auth.rom_visibility import RomVisibilityFilter
from handler.database import (
    db_rom_handler,
    db_save_handler,
    db_state_handler,
    db_user_handler,
)
from handler.database.base_handler import sync_session
from handler.filesystem import fs_asset_handler
from islands.snapshots import retention
from islands.snapshots.content.file_key import FileKey
from islands.snapshots.content.hashing import identity_hash, identity_hash_of_file
from islands.snapshots.content.manifest import (
    CARRY,
    Carry,
    Manifest,
    Resolved,
    SaveEntry,
    resolve,
)
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.queries import StoredContent
from models.assets import Save, Screenshot, State
from models.channel import Channel
from models.rom import Rom, RomFile
from models.snapshot import ConflictReason, Snapshot, SnapshotKind, SnapshotState
from models.user import User
from utils.uploads import sanitize_asset_filename, strip_datetime_tag

SAVE_PART = "save"


def state_part(core: str, slot: str) -> str:
    """The part name, and missing-content key, of one bank slot."""
    return f"state:{core}:{slot}"


class SnapshotWriteError(Exception):
    """A push the server refuses. Nothing it wrote survives."""


class ContentMissing(SnapshotWriteError):
    def __init__(self, keys: list[str]):
        super().__init__(f"missing content for {', '.join(keys)}")
        self.keys = keys


class ContentMismatch(SnapshotWriteError):
    def __init__(self, key: str):
        super().__init__(f"{key} does not hash to the manifest's value")


class NotVisible(SnapshotWriteError):
    def __init__(self, what: str):
        super().__init__(f"{what} not found")
        self.what = what


class FileMismatch(SnapshotWriteError):
    """The ROM file is not the one the channel was made with."""


class LabelRequired(SnapshotWriteError):
    """A new channel needs a label."""


class HardcoreDowngrade(SnapshotWriteError):
    """A softcore save would replace a hardcore current without the user's approval."""


class Outcome(enum.StrEnum):
    CREATED = "created"
    UNCHANGED = "unchanged"
    BRANCHED = "branched"


@dataclass(frozen=True)
class UploadPart:
    """One part of a push. A part with no `content` carries only a screenshot
    for content the server already holds."""

    content: AssetContent | None
    file_name: str
    screenshot: AssetContent | None = None
    screenshot_name: str | None = None


class Infer(enum.Enum):
    """An expected current the client left out, so the write works it out."""

    CURRENT = "current"


INFER: Final = Infer.CURRENT


@dataclass(frozen=True)
class ChannelTarget:
    # INFER takes the latest current the device knows, or else the parent.
    expected_current_id: int | None | Literal[Infer.CURRENT]
    id: uuid.UUID | None = None
    label: str | None = None


@dataclass(frozen=True)
class SnapshotWrite:
    author: User
    rom: Rom
    manifest: Manifest
    channel: ChannelTarget
    # None for a physical game, which has no file and keys by its name.
    rom_file: RomFile | None
    # Hides the channel and the parent on a ROM the author may not see.
    visibility: RomVisibilityFilter
    # If left out, the parent is the current the push expects.
    parent_snapshot_id: int | None | Literal[Carry.PARENT] = CARRY
    # The device recorded as holding the new snapshot.
    device_id: str | None = None
    # The device that wrote the bytes, when not `device_id`: a clone keeps its source's.
    origin_device_id: str | None = None
    parts: Mapping[str, UploadPart] = field(default_factory=dict)
    # A legacy row, held by no snapshot yet, to hold as the save.
    adopt_save: Save | None = None

    @property
    def file_key(self) -> FileKey:
        return FileKey.of_game(self.rom, self.rom_file)

    @property
    def sigil_features(self) -> int | None:
        return self.rom_file.sigil_features if self.rom_file else None


@dataclass(frozen=True)
class WriteResult:
    snapshot: Snapshot
    outcome: Outcome
    current: Snapshot | None
    conflict: ConflictReason | None = None


@dataclass
class _StoredFile:
    row: Save | State
    screenshot: Screenshot | None = None


@dataclass
class _Plan:
    owner: User
    channel: Channel | None
    parent: Snapshot | None
    resolved: Resolved
    expected_current_id: int | None = None
    # The current snapshot this push adds no progress to: the content matches, or
    # the save has the same identity hash because only a clock or scratch RAM moved.
    same_as: int | None = None
    saves: dict[str, Save] = field(default_factory=dict)
    states: dict[str, State] = field(default_factory=dict)
    # Another user's rows a parent holds: the owner gets copies, never references,
    # so their sharing and deletion stay theirs.
    copy_saves: dict[str, Save] = field(default_factory=dict)
    copy_states: dict[str, State] = field(default_factory=dict)
    # Filled by `_held_save`, so a push looks its held save up once.
    held_save: Save | None = None
    held_save_known: bool = False
    # Set when someone other than the owner pushes into the owner's shared
    # channel: content by hash comes only from rows that channel already holds.
    lookup_channel: uuid.UUID | None = None
    # Bank hashes to store, each with the part key it is stored under.
    uploaded_states: dict[str, str] = field(default_factory=dict)
    copied_states: dict[str, str] = field(default_factory=dict)
    # The sent save part's identity hash, once `_same_save_identity` has computed it.
    sent_save_identity: str | None = None
    written_paths: list[str] = field(default_factory=list)
    # Screenshots for rows already stored, kept even when the push changes nothing.
    shot_paths: list[str] = field(default_factory=list)

    @property
    def unchanged(self) -> bool:
        return self.same_as is not None


class _CurrentMoved(Exception):
    """The current a plan matched moved before the commit's lock."""


def part_bytes(content: AssetContent) -> bytes:
    """A part's bytes, leaving a stream where it was."""
    if isinstance(content, bytes):
        return content
    stream = content.file if isinstance(content, UploadFile) else content
    position = stream.tell()
    data: bytes = stream.read()
    stream.seek(position)
    return data


def _content(write: SnapshotWrite, key: str) -> AssetContent | None:
    """The bytes the push sends for `key`, None when it sends none or only a screenshot."""
    part = write.parts.get(key)
    return part.content if part else None


def _same_form(save: Save, entry: SaveEntry | None) -> bool:
    """Whether a stored save can stand for `entry`, which needs the same shape and format."""
    return entry is not None and (save.shape, save.format) == (
        entry.shape,
        entry.format,
    )


async def _same_save_identity(
    write: SnapshotWrite, plan: _Plan, current: Snapshot
) -> bool:
    """Whether the push has `current`'s bank and a save with the same identity
    hash, shape and format."""
    sent = _content(write, SAVE_PART)
    if plan.resolved.save is None or sent is None:
        return False
    held = db_snapshot_handler.get_stored_content(current)
    if (
        held.save is None
        or not held.save.identity_hash
        or not _same_form(held.save, plan.resolved.save)
        or held.resolved().bank != plan.resolved.bank
    ):
        return False
    plan.sent_save_identity = await identity_hash(
        await asyncio.to_thread(part_bytes, sent),
        platform_slug=write.rom.platform_slug,
        features=write.sigil_features,
        physical=write.rom.never_has_file,
    )
    return plan.sent_save_identity == held.save.identity_hash


def _expected_and_parent(
    write: SnapshotWrite, channel: Channel | None
) -> tuple[int | None, int | None]:
    """The current the push expects and the parent it builds on, inferred from
    the device's held and latest known snapshots when the push omits them."""
    expected = write.channel.expected_current_id
    named = write.parent_snapshot_id
    if not isinstance(expected, Infer):
        return expected, expected if isinstance(named, Carry) else named
    sync = (
        db_snapshot_handler.get_device_sync(write.device_id, channel.id)
        if write.device_id and channel is not None
        else None
    )
    known = sync.latest_known_id if sync else None
    held = sync.base_snapshot_id if sync else None
    if isinstance(named, Carry):
        parent = held if held is not None else known
    else:
        parent = named
    if channel is None:
        return None, parent
    return (known if known is not None else parent), parent


async def _hash_unhashed(content: StoredContent) -> None:
    """Fill content hashes older rows never recorded, so a digest can cover them."""
    rows: list[Save | State] = [content.save] if content.save else []
    rows += content.state_rows
    for row in rows:
        if row.content_hash:
            continue
        content_hash = await fs_asset_handler.compute_content_hash(row.full_path)
        if content_hash is None:
            continue
        row.content_hash = content_hash
        if isinstance(row, Save):
            db_save_handler.rehash_save(row.id, content_hash, replacing=None)
        else:
            db_state_handler.update_state(
                row.id, {"content_hash": content_hash}, touch=False
            )


def _rom_hidden(write: SnapshotWrite, rom_id: int | None) -> bool:
    return rom_id is not None and bool(
        db_rom_handler.get_hidden_rom_ids_among([rom_id], write.visibility)
    )


def _check_visible(channel: Channel, write: SnapshotWrite) -> None:
    if not channel.readable_by(write.author.id) or _rom_hidden(write, channel.rom_id):
        raise NotVisible("channel")


def _target_channel(write: SnapshotWrite) -> Channel | None:
    target = write.channel
    channel = db_snapshot_handler.get_channel(target.id) if target.id else None
    if channel is None:
        if not target.label:
            raise LabelRequired("a new channel needs a label")
        return None
    _check_visible(channel, write)
    # A physical game's key is its name, which other platforms' games share.
    same_platform = channel.platform_id == write.rom.platform_id
    if same_platform and FileKey.of_channel(channel).matches(write.file_key):
        return channel
    if channel.rom_id == write.rom.id and write.rom_file is not None:
        channel_file = db_snapshot_handler.get_channel_file(channel)
        if channel_file is not None and channel_file.id == write.rom_file.id:
            db_snapshot_handler.move_channels_to_disc_one(write.rom.id)
            return db_snapshot_handler.get_channel(channel.id) or channel
    raise FileMismatch("the channel belongs to another game")


async def _plan(write: SnapshotWrite, match_current: bool = True) -> _Plan:
    channel = _target_channel(write)
    owner = write.author
    if channel is not None and channel.user_id != owner.id:
        owner = db_user_handler.get_user(channel.user_id) or owner

    current = (
        db_snapshot_handler.get_snapshot(channel.current_snapshot_id)
        if channel and channel.current_snapshot_id
        else None
    )
    expected, parent_id = _expected_and_parent(write, channel)
    parent: Snapshot | None = None
    parent_content = StoredContent()
    if parent_id is not None:
        parent = db_snapshot_handler.get_snapshot(parent_id)
        parent_channel = (
            db_snapshot_handler.get_channel(parent.channel_id)
            if parent and parent.channel_id
            else None
        )
        if (
            parent is None
            or not parent.readable_by(write.author.id, parent_channel)
            or _rom_hidden(write, parent.rom_id)
        ):
            raise NotVisible("parent snapshot")
        parent_content = db_snapshot_handler.get_stored_content(parent)
        await _hash_unhashed(parent_content)

    resolved = resolve(write.manifest, parent_content.resolved() if parent else None)
    plan = _Plan(
        owner=owner,
        channel=channel,
        parent=parent,
        resolved=resolved,
        expected_current_id=expected,
        lookup_channel=(
            channel.id
            if channel is not None and channel.user_id != write.author.id
            else None
        ),
    )
    if (
        match_current
        and current is not None
        and current.is_hardcore == write.manifest.is_hardcore
        and (
            current.digest == resolved.digest
            or await _same_save_identity(write, plan, current)
        )
    ):
        plan.same_as = current.id
        return plan

    parent_save = parent_content.save
    if parent_save and parent_save.content_hash:
        reusable = parent_save.user_id == owner.id and _same_form(
            parent_save, resolved.save
        )
        held_saves = plan.saves if reusable else plan.copy_saves
        held_saves[parent_save.content_hash] = parent_save
    if write.adopt_save is not None and write.adopt_save.content_hash:
        plan.saves[write.adopt_save.content_hash] = write.adopt_save
    for slots in parent_content.states.values():
        for state in slots.values():
            if state.content_hash:
                held_states = (
                    plan.states if state.user_id == owner.id else plan.copy_states
                )
                held_states[state.content_hash] = state

    if resolved.save and resolved.save.hash not in plan.saves:
        held_save = _held_save(write, plan)
        if held_save is not None:
            plan.saves[resolved.save.hash] = held_save
    state_hashes = {h for slots in resolved.bank.values() for h in slots.values()}
    plan.states.update(
        db_snapshot_handler.get_states_by_hash(
            owner.id,
            write.rom.id,
            state_hashes - plan.states.keys(),
            channel_id=plan.lookup_channel,
        )
    )

    missing = []
    if (
        resolved.save
        and resolved.save.hash not in plan.saves
        and resolved.save.hash not in plan.copy_saves
        and _content(write, SAVE_PART) is None
    ):
        missing.append(SAVE_PART)
    uploaded = _state_parts(write, resolved)
    plan.uploaded_states = {
        state_hash: key
        for state_hash, key in uploaded.items()
        if state_hash not in plan.states
    }
    for core, bank_slots in resolved.bank.items():
        for slot, state_hash in bank_slots.items():
            if state_hash in plan.states or state_hash in uploaded:
                continue
            if state_hash in plan.copy_states:
                plan.copied_states.setdefault(state_hash, state_part(core, slot))
            else:
                missing.append(state_part(core, slot))
    if missing:
        raise ContentMissing(missing)
    return plan


def _state_parts(write: SnapshotWrite, resolved: Resolved) -> dict[str, str]:
    """The part that carries each state hash; one part covers every slot holding it."""
    found: dict[str, str] = {}
    for core, slots in resolved.bank.items():
        for slot, state_hash in slots.items():
            key = state_part(core, slot)
            if _content(write, key) is not None:
                found.setdefault(state_hash, key)
    return found


async def copied_part(row: Save | State) -> UploadPart:
    """A part holding a copy of a stored row's bytes and screenshot, so the copy
    becomes a row of its own."""
    path = fs_asset_handler.validate_path(row.full_path)
    content = await asyncio.to_thread(path.read_bytes)
    screenshot = row.screenshot
    shot_bytes = None
    shot_name = None
    if screenshot is not None:
        shot_path = fs_asset_handler.validate_path(screenshot.full_path)
        if shot_path.is_file():
            shot_bytes = await asyncio.to_thread(shot_path.read_bytes)
            shot_name = screenshot.file_name
    return UploadPart(
        content=content,
        file_name=strip_datetime_tag(row.file_name),
        screenshot=shot_bytes,
        screenshot_name=shot_name,
    )


async def _store_part(
    write: SnapshotWrite,
    plan: _Plan,
    key: str,
    expected_hash: str,
    part: UploadPart | None = None,
) -> _StoredFile:
    """Store the bytes for `key`: the push's own part, or `part` when given."""
    sent = part is None
    part = part or write.parts[key]
    assert part.content is not None, "only parts that carry bytes are stored"
    is_save = key == SAVE_PART
    build_path = (
        fs_asset_handler.build_saves_file_path
        if is_save
        else fs_asset_handler.build_states_file_path
    )
    folder = build_path(
        user=plan.owner,
        platform_fs_slug=write.rom.platform.fs_slug,
        rom_id=write.rom.id,
        emulator=write.manifest.emulator,
    )
    file_name = sanitize_asset_filename(
        await reserve_version_name(
            plan.owner.id,
            write.rom.id,
            folder,
            sanitize_asset_filename(part.file_name, "content"),
        ),
        "content",
    )
    plan.written_paths.append(f"{folder}/{file_name}")
    await fs_asset_handler.write_file(
        file=part.content, path=folder, filename=file_name
    )
    path = f"{folder}/{file_name}"

    content_hash = await fs_asset_handler.compute_content_hash(path)
    if content_hash != expected_hash:
        raise ContentMismatch(key)

    common = {
        "file_name": file_name,
        "file_path": folder,
        "file_size_bytes": await fs_asset_handler.get_file_size(path),
        "content_hash": content_hash,
        "rom_id": write.rom.id,
        "user_id": plan.owner.id,
        "emulator": write.manifest.emulator,
        "emulator_version": write.manifest.emulator_version,
        "origin_device_id": write.origin_device_id or write.device_id,
    }
    row: Save | State
    if is_save:
        entry = plan.resolved.save
        assert entry is not None
        row = Save(
            **common,
            identity_hash=(
                plan.sent_save_identity
                if sent and plan.sent_save_identity
                else await identity_hash_of_file(
                    fs_asset_handler.validate_path(path),
                    platform_slug=write.rom.platform_slug,
                    features=write.sigil_features,
                    physical=write.rom.never_has_file,
                )
            ),
            shape=entry.shape,
            format=entry.format,
            core=write.manifest.core,
            core_version=write.manifest.core_version,
        )
    else:
        _, core, _ = key.split(":", 2)
        ran = write.manifest.core
        row = State(
            **common,
            core=core,
            # The push names one core's version; a bank slot from another core has none.
            core_version=(
                write.manifest.core_version
                if ran and ran.lower() == core.lower()
                else None
            ),
        )
    stored = _StoredFile(row=row)

    if part.screenshot is not None:
        stored.screenshot = await _store_screenshot(
            write,
            plan,
            file_name,
            part.screenshot,
            part.screenshot_name,
            plan.written_paths,
        )
    return stored


async def _store_screenshot(
    write: SnapshotWrite,
    plan: _Plan,
    file_name: str,
    content: AssetContent,
    upload_name: str | None,
    written: list[str],
) -> Screenshot:
    """Write a screenshot named after the content row it belongs to, or under a
    name of its own when the owner has one by that name."""
    stem = file_name.rsplit(".", 1)[0]
    extension = (upload_name or "screenshot.png").rsplit(".", 1)[-1]
    shot_name = sanitize_asset_filename(f"{stem}.{extension}", "screenshot")
    shot_folder = fs_asset_handler.build_screenshots_file_path(
        user=plan.owner,
        platform_fs_slug=write.rom.platform_slug,
        rom_id=write.rom.id,
    )
    if not await claim_screenshot_name(
        plan.owner.id, write.rom.id, shot_folder, shot_name
    ):
        shot_name = f"{uuid.uuid4().hex}{os.path.splitext(shot_name)[1]}"
    await fs_asset_handler.write_file(
        file=content, path=shot_folder, filename=shot_name
    )
    shot_path = f"{shot_folder}/{shot_name}"
    written.append(shot_path)
    return Screenshot(
        file_name=shot_name,
        file_path=shot_folder,
        file_size_bytes=await fs_asset_handler.get_file_size(shot_path),
        rom_id=write.rom.id,
        user_id=plan.owner.id,
    )


def _held_save(write: SnapshotWrite, plan: _Plan) -> Save | None:
    """The owner's stored save in the push's content, shape and format, looked up once."""
    if not plan.held_save_known and plan.resolved.save:
        plan.held_save = db_snapshot_handler.get_held_save(
            plan.owner.id,
            write.rom.id,
            plan.resolved.save,
            channel_id=plan.lookup_channel,
        )
        plan.held_save_known = True
    return plan.held_save


async def _attach_screenshots(
    write: SnapshotWrite, plan: _Plan, stored: list[_StoredFile]
) -> list[Screenshot]:
    """Screenshots sent beside content the server already holds, for the rows
    that have none yet."""
    new_hashes = {file.row.content_hash for file in stored}
    wanted: list[tuple[str, bool, UploadPart]] = []
    for key, part in write.parts.items():
        if part.screenshot is None:
            continue
        if key == SAVE_PART:
            content_hash = plan.resolved.save.hash if plan.resolved.save else None
        else:
            _, core, slot = key.split(":", 2)
            content_hash = plan.resolved.bank.get(core, {}).get(slot)
        if content_hash and content_hash not in new_hashes:
            wanted.append((content_hash, key == SAVE_PART, part))
    if not wanted:
        return []

    saves: dict[str, Save] = {}
    if plan.resolved.save and any(is_save for _, is_save, _ in wanted):
        held_save = _held_save(write, plan)
        if held_save is not None:
            saves[plan.resolved.save.hash] = held_save
    states = db_snapshot_handler.get_states_by_hash(
        plan.owner.id,
        write.rom.id,
        {h for h, is_save, _ in wanted if not is_save},
        channel_id=plan.lookup_channel,
    )
    save_shots, state_shots = db_snapshot_handler.get_thumbnails(
        [row.id for row in saves.values()], [row.id for row in states.values()]
    )
    shots: list[Screenshot] = []
    attached: set[tuple[bool, int]] = set()
    for content_hash, is_save, part in wanted:
        row: Save | State | None = (saves if is_save else states).get(content_hash)
        if row is None or (is_save, row.id) in attached:
            continue
        if row.id in (save_shots if is_save else state_shots):
            continue
        assert part.screenshot is not None
        shot = await _store_screenshot(
            write,
            plan,
            row.file_name,
            part.screenshot,
            part.screenshot_name,
            plan.shot_paths,
        )
        if is_save:
            shot.save_id = row.id
        else:
            shot.state_id = row.id
        shot.is_public = row.is_public
        shots.append(shot)
        attached.add((is_save, row.id))
    return shots


async def _store_parts(write: SnapshotWrite, plan: _Plan) -> list[_StoredFile]:
    """Write every part whose hash the server lacks; parts it already holds are ignored."""
    stored: list[_StoredFile] = []
    resolved = plan.resolved
    if resolved.save and resolved.save.hash not in plan.saves:
        source = plan.copy_saves.get(resolved.save.hash)
        copy = (
            await copied_part(source)
            if source is not None and _content(write, SAVE_PART) is None
            else None
        )
        stored.append(
            await _store_part(write, plan, SAVE_PART, resolved.save.hash, copy)
        )
    for state_hash, key in plan.uploaded_states.items():
        stored.append(await _store_part(write, plan, key, state_hash))
    for state_hash, key in plan.copied_states.items():
        copy = await copied_part(plan.copy_states[state_hash])
        stored.append(await _store_part(write, plan, key, state_hash, copy))
    return stored


def _lock_or_create_channel(
    write: SnapshotWrite, plan: _Plan, session: Session
) -> Channel:
    target = write.channel
    if target.id is not None:
        channel = db_snapshot_handler.lock_channel(target.id, session=session)
        if channel is not None:
            # The owner may have unshared the channel since the plan read it.
            _check_visible(channel, write)
            return channel
    if plan.channel is not None:
        # Deleted since the plan read it.
        raise NotVisible("channel")
    assert target.label, "the plan refused a new channel with no label"
    channel = write.file_key.new_channel(
        write.author.id,
        write.rom.id,
        write.rom.platform_id,
        target.label,
        id=target.id,
    )
    session.add(channel)
    session.flush()
    return channel


def _hold_planned_rows(plan: _Plan, session: Session) -> None:
    """Lock the parent and the stored rows the plan reuses, refusing the push
    when a prune removed one after the plan read it."""
    if plan.parent is not None and not _locked_ids(session, Snapshot, [plan.parent.id]):
        raise NotVisible("parent snapshot")
    resolved = plan.resolved
    save = plan.saves.get(resolved.save.hash) if resolved.save else None
    held_states = {
        state_part(core, slot): state
        for core, slots in resolved.bank.items()
        for slot, state_hash in slots.items()
        if (state := plan.states.get(state_hash)) is not None
    }
    live_saves = _locked_ids(session, Save, [save.id] if save else [])
    live_states = _locked_ids(session, State, [s.id for s in held_states.values()])
    missing = [SAVE_PART] if save is not None and save.id not in live_saves else []
    missing += [
        key for key, state in held_states.items() if state.id not in live_states
    ]
    if missing:
        raise ContentMissing(missing)


def _locked_ids(
    session: Session, model: type[Snapshot | Save | State], ids: list[int]
) -> set[int]:
    """The ids that still exist, share-locked against a concurrent delete."""
    if not ids:
        return set()
    return set(
        session.scalars(
            select(model.id).where(model.id.in_(ids)).with_for_update(read=True)
        ).all()
    )


def _record_held(
    write: SnapshotWrite, channel: Channel, snapshot: Snapshot, session: Session
) -> None:
    if write.device_id:
        db_snapshot_handler.record_device_base(
            write.device_id, channel.id, snapshot.id, session=session
        )


def _commit(
    write: SnapshotWrite,
    plan: _Plan,
    stored: list[_StoredFile],
    shots: list[Screenshot],
    session: Session,
) -> WriteResult:
    session.add_all(shots)
    channel = _lock_or_create_channel(write, plan, session)
    digest = plan.resolved.digest
    current = (
        session.get(Snapshot, channel.current_snapshot_id)
        if channel.current_snapshot_id
        else None
    )

    if plan.unchanged and (current is None or current.id != plan.same_as):
        raise _CurrentMoved
    if (
        current is not None
        and current.is_hardcore == write.manifest.is_hardcore
        and (plan.unchanged or current.digest == digest)
    ):
        _record_held(write, channel, current, session)
        return WriteResult(snapshot=current, outcome=Outcome.UNCHANGED, current=current)

    stale = channel.current_snapshot_id != plan.expected_current_id
    kind = SnapshotKind.BRANCH if stale else SnapshotKind.CHANNEL
    if (
        kind == SnapshotKind.CHANNEL
        and channel.is_hardcore
        and not write.manifest.is_hardcore
        and not write.manifest.approve_hardcore_downgrade
    ):
        raise HardcoreDowngrade("the channel's current save is hardcore")

    _hold_planned_rows(plan, session)
    for file in stored:
        file.row.channel_id = channel.id
        session.add(file.row)
    session.flush()
    for file in stored:
        if isinstance(file.row, Save) and file.row.content_hash:
            plan.saves[file.row.content_hash] = file.row
        elif isinstance(file.row, State) and file.row.content_hash:
            plan.states[file.row.content_hash] = file.row
        if file.screenshot is not None:
            if isinstance(file.row, Save):
                file.screenshot.save_id = file.row.id
            else:
                file.screenshot.state_id = file.row.id
            session.add(file.screenshot)

    resolved = plan.resolved
    snapshot = Snapshot(
        user_id=plan.owner.id,
        author_user_id=write.author.id,
        rom_id=write.rom.id,
        channel_id=channel.id,
        parent_snapshot_id=plan.parent.id if plan.parent else None,
        kind=kind,
        save_id=plan.saves[resolved.save.hash].id if resolved.save else None,
        digest=digest,
        rom_sha1=channel.target_file_hash,
        is_hardcore=write.manifest.is_hardcore,
        save_target=write.rom.save_target,
        emulator=write.manifest.emulator,
        origin_device_id=write.origin_device_id or write.device_id,
    )
    snapshot.states = [
        SnapshotState(core=core, slot=slot, state_id=plan.states[state_hash].id)
        for core, slots in resolved.bank.items()
        for slot, state_hash in slots.items()
    ]
    session.add(snapshot)
    session.flush()

    # An adopted legacy row may carry its own sharing, which the snapshot now decides.
    if channel.is_public or write.adopt_save is not None:
        db_snapshot_handler.sync_content_visibility(
            [snapshot.save_id] if snapshot.save_id else [],
            [entry.state_id for entry in snapshot.states],
            session=session,
        )

    # After a branch the device plays on from it, and the 409 tells it the current it missed.
    _record_held(write, channel, snapshot, session)
    if kind == SnapshotKind.BRANCH:
        parent_id = plan.parent.id if plan.parent else None
        from_older = (
            parent_id is not None
            and plan.expected_current_id is not None
            and parent_id != plan.expected_current_id
        )
        return WriteResult(
            snapshot=snapshot,
            outcome=Outcome.BRANCHED,
            current=current,
            conflict=(
                ConflictReason.MOVED_FROM_OLDER if from_older else ConflictReason.MOVED
            ),
        )

    channel.current_snapshot_id = snapshot.id
    channel.is_hardcore = write.manifest.is_hardcore
    return WriteResult(snapshot=snapshot, outcome=Outcome.CREATED, current=snapshot)


async def write_snapshot(write: SnapshotWrite) -> WriteResult:
    """Store a push's new content and its snapshot, and move the channel's pointer.

    Raises:
        SnapshotWriteError: the push is refused; see its subclasses.
    """
    try:
        return await _write(write, match_current=True)
    except _CurrentMoved:
        return await _write(write, match_current=False)


async def _write(write: SnapshotWrite, match_current: bool) -> WriteResult:
    plan = await _plan(write, match_current)
    try:
        stored = [] if plan.unchanged else await _store_parts(write, plan)
        shots = await _attach_screenshots(write, plan, stored)
        with sync_session.begin() as session:
            result = _commit(write, plan, stored, shots, session)
    except BaseException:
        for path in [*plan.written_paths, *plan.shot_paths]:
            await remove_asset_file(path, "Snapshot content")
        raise
    # Another push landed the same content between the plan and the lock.
    if result.outcome == Outcome.UNCHANGED:
        for path in plan.written_paths:
            await remove_asset_file(path, "Snapshot content")
    if result.outcome == Outcome.CREATED and result.snapshot.channel_id:
        await retention.prune(result.snapshot.channel_id, write.author.id)
    return result
