"""Save channels (lanes) as a stream sees them.

A "lane" here is a save `Channel`: one line of snapshots with a current one.
A launch boots a lane's current snapshot, or one the player picked on it, and
the exit files its save as the lane's next snapshot. Only the player's own
lanes are booted or written.
"""

import os
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import NamedTuple, TypeGuard

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_save_handler
from handler.database.base_handler import sync_session
from handler.filesystem import fs_asset_handler
from handler.filesystem.assets_handler import save_shape_of
from islands.snapshots.content.hashing import identity_hash_of_file
from islands.snapshots.content.manifest import CARRY, Manifest, SaveEntry
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.legacy.slots import may_load
from islands.snapshots.queries import channel_for_slot
from islands.snapshots.write import (
    ChannelTarget,
    Outcome,
    SnapshotWrite,
    SnapshotWriteError,
    write_snapshot,
)
from islands.streaming.config import ResolvedContainer
from islands.streaming.session_store import LaneRecord
from logger.logger import log
from models.assets import AUTOSAVE_SLOT, Save, SaveFormat
from models.channel import Channel
from models.rom import Rom
from models.snapshot import Snapshot
from models.user import User


class LaneRef(NamedTuple):
    """The lane a session's exit files on, and what the launch saw there."""

    # None for a "default" lane that did not exist yet at launch.
    channel_id: uuid.UUID | None = None
    # The snapshot the launch booted. None builds on `expected_id`.
    snapshot_id: int | None = None
    # The lane's current at launch. When it has moved by the exit, the exit
    # files as a branch and the newer current stays.
    expected_id: int | None = None
    # The exit's save is kept and files on no lane at all.
    unfiled: bool = False


UNFILED = LaneRef(unfiled=True)
_LANE_RECORD_KEYS = frozenset({"channel_id", "snapshot_id", "expected_id"})


def supports_lanes(container: ResolvedContainer) -> bool:
    """Whether this container's launches boot and advance save channels."""
    return container.supports_save_picker and not container.memory_card_sync


def _is_optional_int(value: object) -> TypeGuard[int | None]:
    return value is None or (isinstance(value, int) and not isinstance(value, bool))


def lane_record(lane: LaneRef | None) -> LaneRecord | None:
    """What a session record keeps of `lane`."""
    if lane is None:
        return None
    if lane.unfiled:
        return LaneRecord(unfiled=True)
    return LaneRecord(
        channel_id=str(lane.channel_id) if lane.channel_id is not None else None,
        snapshot_id=lane.snapshot_id,
        expected_id=lane.expected_id,
    )


def lane_ref_of(record: LaneRecord | None) -> LaneRef | None:
    """The `LaneRef` a session record holds, None when it holds none."""
    if record is None:
        return None
    if not isinstance(record, Mapping):
        log.warning("treating a malformed lane record on a session as unfiled")
        return UNFILED
    if not record:
        return None
    if "unfiled" in record:
        if record["unfiled"] is not True or len(record) > 1:
            log.warning(
                "treating a malformed unfiled lane record on a session as unfiled"
            )
        return UNFILED
    if not (record.keys() <= _LANE_RECORD_KEYS):
        log.warning("treating a lane record with unknown keys on a session as unfiled")
        return UNFILED
    channel_id = record.get("channel_id")
    if channel_id is None:
        parsed = None
    elif not isinstance(channel_id, str) or not channel_id:
        log.warning("treating a malformed lane id on a session record as unfiled")
        return UNFILED
    else:
        try:
            parsed = uuid.UUID(channel_id)
        except ValueError:
            log.warning("treating a malformed lane id on a session record as unfiled")
            return UNFILED
    snapshot_id = record.get("snapshot_id")
    expected_id = record.get("expected_id")
    if not _is_optional_int(snapshot_id) or not _is_optional_int(expected_id):
        log.warning(
            "treating a malformed lane snapshot id on a session record as unfiled"
        )
        return UNFILED
    return LaneRef(parsed, snapshot_id, expected_id)


def held_save_ids(save_ids: Collection[int]) -> set[int]:
    """The ids among `save_ids` that at least one snapshot holds."""
    return db_snapshot_handler.get_held_save_ids(save_ids)


def own_lanes(user_id: int, rom_id: int) -> list[Channel]:
    """The user's own lanes on this ROM; other users' public ones are never streamed."""
    return [
        channel
        for channel in db_snapshot_handler.get_channels_for_rom(rom_id, user_id)
        if channel.user_id == user_id
    ]


def lanes_by_current(user_id: int, rom_id: int) -> list[tuple[Channel, Snapshot, Save]]:
    """The lanes a launch with no pick may boot, with their current snapshots
    and bootable saves, the one whose current snapshot is newest first.

    Hardcore lanes are left out, since a stream exit cannot advance them, and
    so are lanes with no current snapshot yet, no save or a neutral save.
    """
    eligible = [
        channel
        for channel in own_lanes(user_id, rom_id)
        if not channel.is_hardcore and channel.current_snapshot_id is not None
    ]
    if not eligible:
        return []
    snapshots = db_snapshot_handler.get_snapshots(
        [
            channel.current_snapshot_id
            for channel in eligible
            if channel.current_snapshot_id is not None
        ]
    )
    ordered = sorted(
        [
            (channel, current)
            for channel in eligible
            if channel.current_snapshot_id is not None
            and (current := snapshots.get(channel.current_snapshot_id)) is not None
        ],
        key=lambda lane: (lane[1].created_at, lane[1].id),
        reverse=True,
    )
    contents = db_snapshot_handler.get_stored_contents(
        [current for _channel, current in ordered]
    )
    result: list[tuple[Channel, Snapshot, Save]] = []
    for channel, current in ordered:
        save = contents[current.id].save
        if save is not None and save.format != SaveFormat.NEUTRAL:
            result.append((channel, current, save))
    return result


def _default_lane_id(user_id: int, rom_id: int, *, create: bool) -> uuid.UUID | None:
    """The lane RetroArch's `autosave` uploads file on, made first when `create`
    is set. None when the ROM has no file a lane can be keyed to."""
    with sync_session.begin() as session:
        return channel_for_slot(session, user_id, rom_id, AUTOSAVE_SLOT, create=create)


def default_lane_ref(
    user_id: int, rom_id: int, booted_ids: Collection[int]
) -> LaneRef | None:
    """Where the exit of a launch that booted no lane's snapshot files: the
    lane RetroArch's `autosave` uploads use, as it stands at launch.

    Args:
        booted_ids: the saves the launch restored.

    Returns:
        That lane, or None when another lane's snapshot holds one of
        `booted_ids`, whose progress must not file on "default", when
        "default" is hardcore, or when "default" already has a current
        snapshot while no save booted or that current snapshot's save is
        absent or missing from disk.
    """
    channel_id = _default_lane_id(user_id, rom_id, create=False)
    # The holding snapshots decide. A save row's own `channel_id` need not name
    # the lane that holds it.
    holding = db_snapshot_handler.get_holding_channel_ids(booted_ids)
    if holding and holding != {channel_id}:
        return None
    channel = (
        db_snapshot_handler.get_channel(channel_id) if channel_id is not None else None
    )
    if channel is None:
        return LaneRef()
    if channel.is_hardcore:
        return None
    if channel.current_snapshot_id is not None:
        if not booted_ids:
            return None
        current_save = _stored_save_of(channel.current_snapshot_id)
        if current_save is None or current_save.missing_from_fs:
            return None
    return LaneRef(channel.id, None, channel.current_snapshot_id)


def exit_lane(
    user_id: int,
    rom_id: int,
    booted_ids: Collection[int],
    *,
    uses_lanes: bool,
    booted: LaneRef | None,
    lost: bool = False,
) -> LaneRef | None:
    """Where a launch's exit files its save.

    Args:
        booted_ids: the saves the launch restored.
        uses_lanes: the container supports save channels (takes a save pick and
            does not sync whole memory cards). Only then may its exit move a
            lane.
        booted: the lane whose snapshot the launch booted, if it booted one.
        lost: a save meant for this launch never reached the container, so the
            game's exit must not replace it.

    Returns:
        The lane, `UNFILED` when the exit must move none, or None for a
        container that does not support save channels, whose exit files as it
        did before lanes.
    """
    if booted is not None and not lost:
        return booted
    if not uses_lanes:
        return None
    if lost:
        return UNFILED
    try:
        return default_lane_ref(user_id, rom_id, booted_ids) or UNFILED
    except Exception:
        log.exception("could not tell which lane this launch's exit files on")
        return UNFILED


def stored_save(snapshot: Snapshot | None) -> Save | None:
    """The save a snapshot holds in any format, or None for none."""
    if snapshot is None:
        return None
    return db_snapshot_handler.get_stored_content(snapshot).save


def find_pick(
    user_id: int, rom: Rom, channel_id: uuid.UUID, snapshot_id: int | None
) -> tuple[Channel, Snapshot | None] | None:
    """The picked lane and snapshot (its current when none is named), or None
    when the lane is not the user's own on this ROM or the snapshot is not on it."""
    channel = db_snapshot_handler.get_channel(channel_id)
    if channel is None or channel.user_id != user_id or channel.rom_id != rom.id:
        return None
    if snapshot_id is None:
        current = (
            db_snapshot_handler.get_snapshot(channel.current_snapshot_id)
            if channel.current_snapshot_id is not None
            else None
        )
        return channel, current
    snapshot = db_snapshot_handler.get_snapshot(snapshot_id)
    if snapshot is None or snapshot.channel_id != channel.id:
        return None
    return channel, snapshot


def is_default_lane(user_id: int, rom: Rom, lane: LaneRef) -> bool:
    """Whether `lane` is the one RetroArch's `autosave` uploads file on."""
    if lane.channel_id is None:
        return True
    return _default_lane_id(user_id, rom.id, create=False) == lane.channel_id


def default_accepts_raw_exit(
    user_id: int,
    rom: Rom,
    lane: LaneRef,
    *,
    emulators: Sequence[str],
    cores: Sequence[str | None],
) -> bool:
    """Whether `lane` is the default channel and may store a raw `autosave` exit.

    Refuses the `autosave` slot when "default" turned hardcore, neutral,
    another emulator's, or moved mid-session, so a refused or branched exit
    never lands in `slot=autosave` where `served_head` would fall back to it.
    """
    if not is_default_lane(user_id, rom, lane):
        return False
    channel_id = (
        lane.channel_id
        if lane.channel_id is not None
        else _default_lane_id(user_id, rom.id, create=False)
    )
    if channel_id is None:
        return True
    channel = db_snapshot_handler.get_channel(channel_id)
    if channel is None or channel.user_id != user_id or channel.rom_id != rom.id:
        return False
    if channel.is_hardcore:
        return False
    if channel.current_snapshot_id != lane.expected_id:
        return False
    base_id = lane.snapshot_id if lane.snapshot_id is not None else lane.expected_id
    for sid in {
        sid for sid in (channel.current_snapshot_id, base_id) if sid is not None
    }:
        held = _stored_save_of(sid)
        if held is None:
            continue
        if held.format == SaveFormat.NEUTRAL or not may_load(held, emulators, cores):
            return False
    return True


def _exit_lane(user: User, rom: Rom, lane: LaneRef) -> uuid.UUID | None:
    if lane.channel_id is not None:
        return lane.channel_id
    # The lane `autosave` uploads use, so stream and device exits share one.
    return _default_lane_id(user.id, rom.id, create=True)


def _stored_save_of(snapshot_id: int | None) -> Save | None:
    if snapshot_id is None:
        return None
    return stored_save(db_snapshot_handler.get_snapshot(snapshot_id))


async def _prepare(save: Save, rom: Rom, rom_file_features: int | None) -> Save:
    """Record the shape, format and identity hash a snapshot needs, as the bridge does."""
    if save.format is not None and save.shape is not None and save.identity_hash:
        return save
    path = fs_asset_handler.validate_path(save.full_path)
    return db_save_handler.update_save(
        save.id,
        {
            "shape": save_shape_of(path),
            "format": SaveFormat.NATIVE,
            "identity_hash": await identity_hash_of_file(
                path,
                platform_slug=rom.platform_slug,
                features=rom_file_features,
                physical=rom.never_has_file,
            ),
        },
        touch=False,
    )


def _refusal(
    held: Save,
    emulators: Sequence[str],
    cores: Sequence[str | None],
    same_lineage: Callable[[Save], bool],
) -> str | None:
    """Why an exit may not follow or replace `held`, if it may not."""
    if held.format == SaveFormat.NEUTRAL:
        return "is neutral"
    if not may_load(held, emulators, cores):
        return "is another emulator's"
    if not same_lineage(held):
        return "is not this emulator's archive"
    return None


async def file_exit(
    user: User,
    rom: Rom,
    save: Save,
    lane: LaneRef,
    *,
    new_row: bool,
    emulators: Sequence[str],
    cores: Sequence[str | None] = (),
    same_lineage: Callable[[Save], bool],
) -> bool:
    """File a stream exit's save as the next snapshot on its lane, a child of
    the snapshot the session booted.

    The save is already stored. When the lane can't take it, the row is left
    as it was and a warning says why. When the lane's current moved during the
    session, the exit files as a branch and that current stays.

    Args:
        lane: the lane the session booted and what it saw there.
        new_row: the exit stored a new row. A row it matched instead is filed
            only when a snapshot holds it, so exiting unchanged from an older
            snapshot moves the lane back to it, while a legacy save the
            session started from stays out of every lane.
        emulators: the folder the save is filed under first, then any other
            name the booted save may carry for the same emulator.
        cores: the core names that wrote the save, checked against the saves below.
        same_lineage: whether a save on the lane is one this exit may follow, so
            a device never gets served a save it cannot read.

    The booted save is checked, and so is the lane's current at launch when it
    is another save the exit would replace. An exit that only branches replaces
    nothing.

    Returns:
        Whether the lane's current moved to the save.
    """
    content_hash = save.content_hash
    if not content_hash:
        return False
    held_ids = db_snapshot_handler.get_held_save_ids([save.id])
    if not new_row and not held_ids:
        return False
    if save.format == SaveFormat.NEUTRAL:
        log.warning(
            "kept exit save %s out of its lane: save is in the neutral format",
            save.id,
        )
        return False
    channel_id = _exit_lane(user, rom, lane)
    if channel_id is None:
        log.warning(
            "kept exit save %s out of every lane: no lane for this ROM", save.id
        )
        return False
    channel = db_snapshot_handler.get_channel(channel_id)
    if channel is None or channel.user_id != user.id or channel.rom_id != rom.id:
        log.warning("kept exit save %s out of its lane: the lane is gone", save.id)
        return False
    if channel.is_hardcore:
        log.warning("kept exit save %s out of hardcore lane %s", save.id, channel.id)
        return False
    moved = channel.current_snapshot_id != lane.expected_id
    base_id = lane.snapshot_id if lane.snapshot_id is not None else lane.expected_id
    # Read in any format so the neutral guard sees a neutral save.
    booted = _stored_save_of(base_id)
    if booted is not None and booted.content_hash == content_hash and moved:
        # Nothing new to file, and the lane has moved on without it.
        return False
    checked: list[tuple[str, Save]] = []
    if booted is not None:
        checked.append(("the booted save", booted))
    if not moved and lane.expected_id != base_id:
        head = _stored_save_of(lane.expected_id)
        if head is not None and (booted is None or head.id != booted.id):
            checked.append(("the current save", head))
    for name, held in checked:
        reason = _refusal(held, emulators, cores, same_lineage)
        if reason is not None:
            log.warning(
                "kept exit save %s out of lane %s: %s %s",
                save.id,
                channel.id,
                name,
                reason,
            )
            return False

    # Only a row no snapshot holds yet is adopted. A held one, the same bytes
    # another snapshot already has, is found by its hash and keeps its lane.
    adopt = not held_ids
    reused: Save | None = None
    if not adopt and (booted is None or booted.content_hash != content_hash):
        reused = db_snapshot_handler.get_saves_by_hash(
            user.id, rom.id, {content_hash}
        ).get(content_hash)
        if reused is not None:
            reused_reason: str | None
            if reused.missing_from_fs:
                reused_reason = "is missing from disk"
            elif (
                os.path.splitext(reused.file_name)[1].lower()
                != os.path.splitext(save.file_name)[1].lower()
            ):
                reused_reason = "has another file extension"
            else:
                reused_reason = _refusal(reused, emulators, cores, same_lineage)
            if reused_reason is not None:
                log.warning(
                    "kept exit save %s out of lane %s: matched held save %s %s",
                    save.id,
                    channel.id,
                    reused.id,
                    reused_reason,
                )
                return False

    rom_file = None
    if not rom.never_has_file:
        rom_file = db_snapshot_handler.get_channel_file(channel)
        if rom_file is None:
            log.warning(
                "kept exit save %s out of lane %s: no file", save.id, channel.id
            )
            return False
    if adopt:
        save = await _prepare(save, rom, rom_file.sigil_features if rom_file else None)
        linked = save
    elif booted is not None and booted.content_hash == content_hash:
        linked = booted
    else:
        linked = reused or save
    try:
        # route-errors: ignore, the write only adopts a save already stored.
        result = await write_snapshot(
            SnapshotWrite(
                author=user,
                rom=rom,
                rom_file=rom_file,
                visibility=UNRESTRICTED,
                manifest=Manifest(
                    save=SaveEntry(
                        hash=content_hash, shape=linked.shape, format=linked.format
                    ),
                    emulator=emulators[0],
                ),
                channel=ChannelTarget(
                    expected_current_id=lane.expected_id, id=channel.id
                ),
                parent_snapshot_id=(
                    lane.snapshot_id if lane.snapshot_id is not None else CARRY
                ),
                device_id=None,
                adopt_save=save if adopt else None,
            )
        )
    except SnapshotWriteError as exc:
        log.warning("kept exit save %s out of lane %s: %s", save.id, channel.id, exc)
        return False
    if result.outcome == Outcome.UNCHANGED:
        return False
    if adopt and save.channel_id is None:
        # Listed under its lane from now on, not with the legacy saves, as
        # upstream lists every row a snapshot on the lane stores.
        db_save_handler.update_save(save.id, {"channel_id": channel.id}, touch=False)
    if result.outcome == Outcome.BRANCHED:
        log.warning(
            "filed exit save %s as a branch of lane %s, whose current moved "
            "during the session",
            save.id,
            channel.id,
        )
        return False
    log.info("exit save %s is now lane %s's current snapshot", save.id, channel.id)
    return True
