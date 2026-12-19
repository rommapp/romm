"""A stream exit files as a snapshot on the save channel it booted, and a launch
boots a channel's current snapshot."""

import asyncio
import hashlib
import io
import json
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, NamedTuple, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from main import app
from sqlalchemy import select
from tests.auth_helpers import bearer
from tests.factories import make_platform, make_rom, make_save, make_state

from config import OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS
from handler.auth.base_handler import oauth_handler
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_collection_handler, db_rom_handler, db_save_handler
from handler.database.base_handler import sync_session
from handler.filesystem import fs_asset_handler
from handler.redis_handler import async_cache
from handler.scan_handler import scan_save
from handler.sync.retroarch.sync_handler import served_head
from islands.snapshots.content.manifest import Manifest, SaveEntry
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.queries import channel_for_slot
from islands.snapshots.write import ChannelTarget, SnapshotWrite, write_snapshot
from islands.streaming import session_store
from islands.streaming.config import (
    ResolvedContainer,
    containers_for_platform,
    reset_cache,
    resolve_entry,
)
from islands.streaming.containers import webstation
from islands.streaming.containers.broker import ImportRefusedError
from islands.streaming.session_store import StreamingSession
from islands.streaming.sessions import launch, lifecycle
from islands.streaming.sync import lanes, saves
from models.assets import AUTOSAVE_SLOT, Save, SaveFormat, SaveLineage
from models.channel import Channel
from models.collection import Collection
from models.platform import Platform
from models.rom import Rom, RomFile
from models.snapshot import Snapshot, SnapshotKind
from models.user import User

EMULATOR = "retroarch"


@pytest.fixture(autouse=True)
def _assets_dir(tmp_path, monkeypatch) -> Path:
    base = Path(tmp_path).resolve()
    monkeypatch.setattr(fs_asset_handler, "base_path", base)
    return base


@pytest.fixture(autouse=True)
def _clean_streaming():
    """Sessions live in Redis and the import-spec cache is process-wide."""
    asyncio.run(async_cache.flushall())
    with patch.dict(webstation._import_spec_cache, clear=True):
        yield


@pytest.fixture
def game_file(rom: Rom) -> RomFile:
    return db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="game.sfc",
            file_path=rom.fs_path,
            file_size_bytes=1024,
            sha1_hash="e" * 40,
        )
    )


def _md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _archive(
    rom: Rom,
    user: User,
    data: bytes,
    *,
    emulator: str = EMULATOR,
    name: str | None = None,
    **overrides: Any,
) -> Save:
    """A stored broker archive holding `data`, its file on disk."""
    file_name = name or f"Game [{emulator} {_md5(data)[:8]}].saves.zip"
    folder = f"{rom.platform_slug}/saves/{emulator}"
    path = fs_asset_handler.base_path / folder
    path.mkdir(parents=True, exist_ok=True)
    (path / file_name).write_bytes(data)
    stem = file_name.rsplit(".", 1)[0]
    return make_save(
        rom,
        user,
        file_name,
        **(
            {
                "file_path": folder,
                "file_name_no_tags": stem,
                "file_name_no_ext": stem,
                "file_extension": "zip",
                "emulator": emulator,
                "content_hash": _md5(data),
                "file_size_bytes": float(len(data)),
            }
            | overrides
        ),
    )


def _file(
    user: User,
    rom: Rom,
    save: Save,
    lane: lanes.LaneRef,
    *,
    new_row: bool = True,
    emulator: str = EMULATOR,
) -> bool:
    return asyncio.run(
        lanes.file_exit(
            user,
            rom,
            save,
            lane,
            new_row=new_row,
            emulators=[emulator],
            cores=(),
            same_lineage=lambda booted: saves._is_restorable(booted, emulator),
            is_copy=saves._copy_rule(emulator, save.file_name),
        )
    )


def _lane(channel_id: uuid.UUID) -> Channel:
    channel = db_snapshot_handler.get_channel(channel_id)
    assert channel is not None
    return channel


def _snapshot(snapshot_id: int | None) -> Snapshot:
    assert snapshot_id is not None
    snapshot = db_snapshot_handler.get_snapshot(snapshot_id)
    assert snapshot is not None
    return snapshot


def _on(lane: Channel) -> lanes.LaneRef:
    """A launch that booted `lane`'s current."""
    return lanes.LaneRef(lane.id, lane.current_snapshot_id, lane.current_snapshot_id)


def _lane_snapshots(lane_id: uuid.UUID) -> list[tuple[int, int | None, str]]:
    """(id, parent id, kind) of every snapshot on the lane, oldest first."""
    with sync_session.begin() as session:
        return [
            (s.id, s.parent_snapshot_id, str(s.kind))
            for s in session.scalars(
                select(Snapshot)
                .where(Snapshot.channel_id == lane_id)
                .order_by(Snapshot.id)
            )
        ]


def _drop_save(snapshot_id: int | None) -> None:
    """Leave a snapshot holding no save, as one holding only states does."""
    with sync_session.begin() as session:
        session.get_one(Snapshot, snapshot_id).save_id = None


def _default_lane_id(user: User, rom: Rom) -> uuid.UUID:
    with sync_session.begin() as session:
        found = channel_for_slot(session, user.id, rom.id, AUTOSAVE_SLOT, create=False)
    assert found is not None
    return found


def _first_on_default(
    user: User, rom: Rom, data: bytes, *, emulator: str = EMULATOR
) -> tuple[Channel, Save]:
    """A launch before any lane existed exits with `data`: the default lane's
    first snapshot."""
    save = _archive(rom, user, data, emulator=emulator)
    assert _file(user, rom, save, lanes.LaneRef(), emulator=emulator)
    lane = _lane(_default_lane_id(user, rom))
    stored = lanes.stored_save(_snapshot(lane.current_snapshot_id))
    assert stored is not None
    return lane, stored


def _named_lane(user: User, rom: Rom, label: str, data: bytes) -> tuple[Channel, Save]:
    """A second lane of the user's with one snapshot holding `data`."""
    lane_id = uuid.uuid4()
    first = _archive(rom, user, data)
    with sync_session.begin() as session:
        default = session.get_one(Channel, _default_lane_id(user, rom))
        session.add(
            Channel(
                id=lane_id,
                user_id=user.id,
                rom_id=rom.id,
                platform_id=rom.platform_id,
                target_file_hash=default.target_file_hash,
                target_file_name=default.target_file_name,
                target_file_size=default.target_file_size,
                label=label,
            )
        )
    assert _file(user, rom, first, lanes.LaneRef(lane_id))
    lane = _lane(lane_id)
    stored = lanes.stored_save(_snapshot(lane.current_snapshot_id))
    assert stored is not None
    return lane, stored


def _restore(
    user: User,
    rom: Rom,
    lane_id: uuid.UUID,
    snapshot_id: int,
    *,
    emulator: str = EMULATOR,
) -> int:
    """Make an older snapshot's save the lane's current again, as a device or
    the web UI does: a new snapshot built on it."""
    held = lanes.stored_save(_snapshot(snapshot_id))
    assert held is not None and held.content_hash
    channel = _lane(lane_id)
    result = asyncio.run(
        write_snapshot(
            SnapshotWrite(
                author=user,
                rom=rom,
                rom_file=db_snapshot_handler.get_channel_file(channel),
                visibility=UNRESTRICTED,
                manifest=Manifest(
                    save=SaveEntry(
                        hash=held.content_hash, shape=held.shape, format=held.format
                    ),
                    emulator=emulator,
                ),
                channel=ChannelTarget(
                    expected_current_id=channel.current_snapshot_id, id=channel.id
                ),
                parent_snapshot_id=snapshot_id,
            )
        )
    )
    return result.snapshot.id


def _webstation(rom: Rom, **extra: Any) -> ResolvedContainer:
    container = resolve_entry({**_webstation_entry(rom), **extra})
    assert container is not None
    return container


def _webstation_entry(rom: Rom) -> dict[str, Any]:
    return {
        "platform": rom.platform_slug,
        "host": "http://192.168.1.10:3000",
        "broker_host": "http://192.168.1.10:8000",
        "protocol": "webstation",
        "emulator": EMULATOR,
    }


# ── Filing an exit ────────────────────────────────────────────────────────────


def test_the_first_exit_starts_the_default_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, save = _first_on_default(admin_user, rom, b"first")

    assert lane.label == "default"
    current = _snapshot(lane.current_snapshot_id)
    assert current.save_id == save.id
    stored = db_save_handler.get_save(user_id=admin_user.id, id=save.id)
    assert stored is not None
    assert stored.format == SaveFormat.NATIVE
    assert stored.channel_id == lane.id


def test_an_exit_from_the_lane_current_moves_it_to_a_child(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    s1 = lane.current_snapshot_id

    s2_save = _archive(rom, admin_user, b"s2")
    assert _file(admin_user, rom, s2_save, _on(lane))

    s2 = _snapshot(_lane(lane.id).current_snapshot_id)
    assert s2.save_id == s2_save.id
    assert s2.parent_snapshot_id == s1


def test_an_exit_from_an_older_snapshot_files_as_its_child(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Booting S1 while S2 is current and exiting makes S3 a child of S1, and
    the lane's current."""
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    s1 = lane.current_snapshot_id
    assert _file(admin_user, rom, _archive(rom, admin_user, b"s2"), _on(lane))
    s2 = _lane(lane.id).current_snapshot_id

    s3_save = _archive(rom, admin_user, b"s3")
    assert _file(admin_user, rom, s3_save, lanes.LaneRef(lane.id, s1, s2))

    s3 = _snapshot(_lane(lane.id).current_snapshot_id)
    assert s3.save_id == s3_save.id
    assert s3.parent_snapshot_id == s1


def test_an_exit_after_a_device_moved_the_lane_branches_and_keeps_its_current(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A device that synced during the session keeps its progress as current."""
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    launched = _on(lane)
    assert _file(admin_user, rom, _archive(rom, admin_user, b"device"), launched)
    device_current = _lane(lane.id).current_snapshot_id

    exit_save = _archive(rom, admin_user, b"stream")
    assert not _file(admin_user, rom, exit_save, launched)

    assert _lane(lane.id).current_snapshot_id == device_current
    branch = [s for s in _lane_snapshots(lane.id) if s[2] == SnapshotKind.BRANCH]
    assert branch == [(branch[0][0], launched.snapshot_id, SnapshotKind.BRANCH)]
    assert _snapshot(branch[0][0]).save_id == exit_save.id
    kept = db_save_handler.get_save(user_id=admin_user.id, id=exit_save.id)
    assert kept is not None
    assert kept.channel_id == lane.id


def test_an_exit_on_one_lane_leaves_the_other_alone(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane_a, _ = _first_on_default(admin_user, rom, b"a1")
    lane_b, _ = _named_lane(admin_user, rom, "Speedrun", b"b1")
    a_current = lane_a.current_snapshot_id

    exit_save = _archive(rom, admin_user, b"b2")
    assert _file(admin_user, rom, exit_save, _on(lane_b))

    assert _lane(lane_a.id).current_snapshot_id == a_current
    assert _snapshot(_lane(lane_b.id).current_snapshot_id).save_id == exit_save.id


def test_an_exit_from_a_legacy_save_files_on_default_and_leaves_the_save(
    rom: Rom, admin_user: User, game_file: RomFile
):
    legacy = db_save_handler.get_save(
        user_id=admin_user.id, id=_archive(rom, admin_user, b"legacy").id
    )
    assert legacy is not None
    before = (legacy.channel_id, legacy.format, legacy.updated_at)

    exit_save = _archive(rom, admin_user, b"after-legacy")
    assert _file(admin_user, rom, exit_save, lanes.LaneRef())

    lane = _lane(_default_lane_id(admin_user, rom))
    assert _snapshot(lane.current_snapshot_id).save_id == exit_save.id
    kept = db_save_handler.get_save(user_id=admin_user.id, id=legacy.id)
    assert kept is not None
    assert (kept.channel_id, kept.format, kept.updated_at) == before


def test_an_unchanged_legacy_save_stays_out_of_every_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """An exit that matched a legacy row no snapshot holds files nothing."""
    legacy = _archive(rom, admin_user, b"legacy")

    assert not _file(admin_user, rom, legacy, lanes.LaneRef(), new_row=False)

    assert db_snapshot_handler.get_channels_for_rom(rom.id, admin_user.id) == []


def test_an_exit_identical_to_the_lane_current_files_nothing(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, save = _first_on_default(admin_user, rom, b"same")
    current = lane.current_snapshot_id

    assert not _file(admin_user, rom, save, _on(lane), new_row=False)

    assert _lane(lane.id).current_snapshot_id == current
    assert len(_lane_snapshots(lane.id)) == 1


def test_an_exit_with_new_bytes_equal_to_current_files_nothing(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A fresh row holding the current's bytes adds no snapshot."""
    lane, _ = _first_on_default(admin_user, rom, b"same")
    current = lane.current_snapshot_id
    copy = _archive(rom, admin_user, b"same", name="Game [copy].saves.zip")

    assert not _file(admin_user, rom, copy, _on(lane))

    assert _lane(lane.id).current_snapshot_id == current
    assert len(_lane_snapshots(lane.id)) == 1


@pytest.mark.parametrize(
    "spoil",
    [
        pytest.param({"is_hardcore": True}, id="hardcore lane"),
        pytest.param({"format": SaveFormat.NEUTRAL}, id="neutral save"),
        pytest.param({"emulator": "mgba"}, id="another emulator's save"),
        pytest.param({"file_name": "Game.srm"}, id="a device's save, not a zip"),
    ],
)
def test_an_exit_the_lane_cannot_take_stays_a_legacy_save(
    rom: Rom, admin_user: User, game_file: RomFile, spoil: dict[str, Any]
):
    """The current stays put and the exit is kept, so a device is never served
    a save it cannot read."""
    lane, held = _first_on_default(admin_user, rom, b"s1")
    current = lane.current_snapshot_id
    if "is_hardcore" in spoil:
        db_snapshot_handler.update_channel(lane.id, spoil)
    else:
        db_save_handler.update_save(held.id, spoil, touch=False)

    exit_save = _archive(rom, admin_user, b"s2")
    assert not _file(admin_user, rom, exit_save, _on(lane))

    assert _lane(lane.id).current_snapshot_id == current
    kept = db_save_handler.get_save(user_id=admin_user.id, id=exit_save.id)
    assert kept is not None
    assert kept.channel_id is None


def test_an_older_pick_never_replaces_a_current_this_emulator_cannot_read(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The booted archive is followable, but the current is a device's save, and
    devices must keep being served that one."""
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    s1 = lane.current_snapshot_id
    device = _archive(rom, admin_user, b"device")
    assert _file(admin_user, rom, device, _on(lane))
    db_save_handler.update_save(device.id, {"file_name": "Game.srm"}, touch=False)
    s2 = _lane(lane.id).current_snapshot_id

    exit_save = _archive(rom, admin_user, b"s3")
    assert not _file(admin_user, rom, exit_save, lanes.LaneRef(lane.id, s1, s2))

    assert _lane(lane.id).current_snapshot_id == s2
    kept = db_save_handler.get_save(user_id=admin_user.id, id=exit_save.id)
    assert kept is not None
    assert kept.channel_id is None


def test_an_exit_is_never_filed_on_another_users_lane(
    rom: Rom, admin_user: User, viewer_user: User, game_file: RomFile
):
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=viewer_user.id)
    theirs, _ = _first_on_default(viewer_user, rom, b"theirs")
    current = theirs.current_snapshot_id

    mine = _archive(rom, admin_user, b"mine")
    assert not _file(admin_user, rom, mine, _on(theirs))

    assert _lane(theirs.id).current_snapshot_id == current


def test_an_exit_naming_a_lane_that_does_not_exist_is_refused(
    rom: Rom, admin_user: User, game_file: RomFile
):
    exit_save = _archive(rom, admin_user, b"s1")

    assert not _file(admin_user, rom, exit_save, lanes.LaneRef(uuid.uuid4()))

    assert db_snapshot_handler.get_channels_for_rom(rom.id, admin_user.id) == []


@pytest.mark.parametrize("listed", [True, False], ids=["listed on A", "unlisted"])
def test_an_exit_equal_to_another_lanes_save_leaves_that_save_on_its_lane(
    rom: Rom, admin_user: User, game_file: RomFile, listed: bool
):
    """The same bytes held on lane A, exited from lane B: B moves, the row is not
    adopted, so it never moves under B."""
    lane_a, held = _first_on_default(admin_user, rom, b"shared")
    a_current = lane_a.current_snapshot_id
    if not listed:
        db_save_handler.update_save(held.id, {"channel_id": None}, touch=False)
    listed_on = lane_a.id if listed else None
    lane_b, _ = _named_lane(admin_user, rom, "Speedrun", b"b1")
    b_current = lane_b.current_snapshot_id

    # The exit matched the row lane A holds, so that row is what gets filed.
    row = db_save_handler.get_save(admin_user.id, held.id)
    assert row is not None
    assert _file(admin_user, rom, row, _on(lane_b), new_row=False)

    moved = _snapshot(_lane(lane_b.id).current_snapshot_id)
    assert moved.parent_snapshot_id == b_current
    assert moved.save_id == held.id
    assert _lane(lane_a.id).current_snapshot_id == a_current
    after = db_save_handler.get_save(admin_user.id, held.id)
    assert after is not None
    assert after.channel_id == listed_on


# ── Picking what a launch boots ───────────────────────────────────────────────


def test_a_launch_with_no_pick_boots_the_restored_current_not_the_newest(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """S1 made current again wins over the newer S2's save."""
    lane, s1_save = _first_on_default(admin_user, rom, b"s1")
    s1 = lane.current_snapshot_id
    assert s1 is not None
    assert _file(admin_user, rom, _archive(rom, admin_user, b"s2"), _on(lane))
    restored = _restore(admin_user, rom, lane.id, s1)

    save, foreign, ref = saves.default_save(admin_user.id, rom.id, _webstation(rom))

    assert save is not None and save.id == s1_save.id
    assert foreign is False
    assert ref == lanes.LaneRef(lane.id, restored, restored)


def test_a_launch_with_no_pick_boots_the_lane_with_the_newest_current(
    rom: Rom, admin_user: User, game_file: RomFile
):
    _first_on_default(admin_user, rom, b"a1")
    lane_b, b_save = _named_lane(admin_user, rom, "Speedrun", b"b1")

    save, _foreign, ref = saves.default_save(admin_user.id, rom.id, _webstation(rom))

    assert save is not None and save.id == b_save.id
    assert ref == _on(lane_b)


def test_a_resume_boots_its_paired_archive_over_the_newest_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The state's own exit archive wins, and the exit lane is decided from it."""
    paired = _archive(rom, admin_user, b"paired")
    _first_on_default(admin_user, rom, b"a1")
    state = make_state(rom, admin_user, "Game.state", save_id=paired.id)

    save, foreign, ref = saves.default_save(
        admin_user.id, rom.id, _webstation(rom), state
    )

    assert save is not None and save.id == paired.id
    assert foreign is False
    assert ref is None


def test_a_launch_with_no_pick_skips_a_lane_this_container_cannot_boot(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The lane with the newest current holds another emulator's save, so the
    next one boots, under its own name."""
    lane_a, a_save = _first_on_default(admin_user, rom, b"a1")
    _lane_b, b_save = _named_lane(admin_user, rom, "Speedrun", b"b1")
    db_save_handler.update_save(b_save.id, {"emulator": "mgba"}, touch=False)

    save, _foreign, ref = saves.default_save(admin_user.id, rom.id, _webstation(rom))

    assert save is not None and save.id == a_save.id
    assert ref == _on(lane_a)


def test_a_launch_with_no_lane_boots_the_newest_save(rom: Rom, admin_user: User):
    """No lane on the ROM keeps the newest-archive pick and names no lane."""
    newest = _archive(rom, admin_user, b"legacy")

    save, foreign, ref = saves.default_save(admin_user.id, rom.id, _webstation(rom))

    assert save is not None and save.id == newest.id
    assert foreign is False
    assert ref is None


def test_a_container_that_keeps_its_own_files_boots_the_newest_save(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Its own newer files would win over a lane's older current, so lanes
    are not consulted."""
    _first_on_default(admin_user, rom, b"s1")
    newer = _archive(rom, admin_user, b"newer legacy")

    save, _foreign, ref = saves.default_save(
        admin_user.id, rom.id, _webstation(rom, clears_stale_saves=False)
    )

    assert save is not None and save.id == newer.id
    assert ref is None


def test_a_lane_pick_boots_its_current(rom: Rom, admin_user: User, game_file: RomFile):
    lane, held = _first_on_default(admin_user, rom, b"s1")

    save, foreign, ref = saves.resolve_lane_pick(
        admin_user.id, rom, _webstation(rom), lane.id, None
    )

    assert save is not None and save.id == held.id
    assert foreign is False
    assert ref == _on(lane)


def test_a_snapshot_pick_boots_that_snapshot(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, s1_save = _first_on_default(admin_user, rom, b"s1")
    s1 = lane.current_snapshot_id
    assert _file(admin_user, rom, _archive(rom, admin_user, b"s2"), _on(lane))

    save, _foreign, ref = saves.resolve_lane_pick(
        admin_user.id, rom, _webstation(rom), lane.id, s1
    )

    assert save is not None and save.id == s1_save.id
    assert ref == lanes.LaneRef(lane.id, s1, _lane(lane.id).current_snapshot_id)


def _other_rom(platform: Platform, user: User) -> Rom:
    other = make_rom(platform, "other_rom", slug="other_rom_slug")
    db_rom_handler.add_rom_user(rom_id=other.id, user_id=user.id)
    return other


@pytest.mark.parametrize(
    "case",
    [
        "their lane",
        "their public lane",
        "their hardcore lane",
        "other rom",
        "stray snapshot",
        "none",
    ],
)
def test_a_lane_pick_that_is_not_the_players_is_a_404(
    rom: Rom,
    admin_user: User,
    viewer_user: User,
    platform: Platform,
    game_file: RomFile,
    case: str,
):
    """One 404 body for every case, so none of them leaks a lane."""
    mine, _ = _first_on_default(admin_user, rom, b"mine")
    channel_id: uuid.UUID = mine.id
    snapshot_id = None
    target = rom
    if case.startswith("their"):
        db_rom_handler.add_rom_user(rom_id=rom.id, user_id=viewer_user.id)
        theirs, _ = _first_on_default(viewer_user, rom, b"theirs")
        if "hardcore" in case:
            db_snapshot_handler.update_channel(theirs.id, {"is_hardcore": True})
        if "public" in case:
            db_snapshot_handler.update_channel(theirs.id, {"is_public": True})
        channel_id = theirs.id
    elif case == "other rom":
        target = _other_rom(platform, admin_user)
    elif case == "stray snapshot":
        lane_b, _ = _named_lane(admin_user, rom, "Speedrun", b"b1")
        snapshot_id = lane_b.current_snapshot_id
    else:
        channel_id = uuid.uuid4()

    with pytest.raises(HTTPException) as exc:
        saves.resolve_lane_pick(
            admin_user.id, target, _webstation(target), channel_id, snapshot_id
        )

    assert exc.value.status_code == 404
    assert exc.value.detail == "Save channel not found"
    if case == "their public lane":
        save, foreign, picked = saves.default_save(
            admin_user.id, rom.id, _webstation(rom)
        )
        assert foreign is False
        assert picked == _on(_lane(mine.id))
        assert save is not None and save.user_id == admin_user.id


def test_a_hardcore_lane_pick_is_a_400(rom: Rom, admin_user: User, game_file: RomFile):
    """A stream exit could never advance it."""
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    db_snapshot_handler.update_channel(lane.id, {"is_hardcore": True})

    with pytest.raises(HTTPException) as exc:
        saves.resolve_lane_pick(admin_user.id, rom, _webstation(rom), lane.id, None)

    assert exc.value.status_code == 400


def test_a_lane_pick_refuses_a_save_that_will_not_restore(
    rom: Rom, admin_user: User, game_file: RomFile, monkeypatch
):
    """A lane whose current is not a `.saves.zip` gets the same check as a save pick."""
    lane, held = _first_on_default(admin_user, rom, b"s1")
    db_save_handler.update_save(held.id, {"file_name": "Game.zip"}, touch=False)
    monkeypatch.setattr(webstation, "require_import_spec", lambda *_a, **_k: None)

    with pytest.raises(HTTPException) as exc:
        saves.resolve_lane_pick(admin_user.id, rom, _webstation(rom), lane.id, None)

    assert exc.value.status_code == 400


def test_a_lane_with_a_neutral_current_boots_with_no_save(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The lane is still named, and refuses the exit of the blank game."""
    lane, held = _first_on_default(admin_user, rom, b"s1")
    db_save_handler.update_save(held.id, {"format": SaveFormat.NEUTRAL}, touch=False)

    save, foreign, ref = saves.resolve_lane_pick(
        admin_user.id, rom, _webstation(rom), lane.id, None
    )

    assert save is None
    assert foreign is False
    assert ref == _on(lane)
    assert not _file(admin_user, rom, _archive(rom, admin_user, b"blank"), ref)
    assert _lane(lane.id).current_snapshot_id == lane.current_snapshot_id


def test_a_pick_of_a_snapshot_with_no_save_is_a_400(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    _drop_save(lane.current_snapshot_id)

    with pytest.raises(HTTPException) as exc:
        saves.resolve_lane_pick(admin_user.id, rom, _webstation(rom), lane.id, None)

    assert exc.value.status_code == 400
    assert exc.value.detail == "This save channel snapshot holds no save"


def test_a_pick_of_an_empty_lane_boots_with_no_save(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    db_snapshot_handler.update_channel(lane.id, {"current_snapshot_id": None})

    save, _foreign, ref = saves.resolve_lane_pick(
        admin_user.id, rom, _webstation(rom), lane.id, None
    )

    assert save is None
    assert ref == lanes.LaneRef(lane.id)


def test_a_session_record_round_trips_its_lane():
    lane_id = uuid.uuid4()
    ref = lanes.LaneRef(lane_id, 3, 4)
    assert lanes.lane_ref_of(lanes.lane_record(ref)) == ref
    assert lanes.lane_ref_of(lanes.lane_record(lanes.LaneRef())) == lanes.LaneRef()
    assert lanes.lane_record(None) is None
    assert lanes.lane_ref_of(None) is None
    assert lanes.lane_ref_of(cast(Any, {})) is None
    assert lanes.lane_ref_of(lanes.lane_record(lanes.UNFILED)) == lanes.UNFILED
    malformed = lanes.lane_ref_of({"channel_id": "not-a-uuid", "snapshot_id": 3})
    assert malformed == lanes.UNFILED
    empty_id = lanes.lane_ref_of({"channel_id": "", "snapshot_id": 3})
    assert empty_id == lanes.UNFILED
    wrong_type = lanes.lane_ref_of(cast(Any, {"channel_id": 123, "snapshot_id": 3}))
    assert wrong_type == lanes.UNFILED
    bad_records: tuple[Any, ...] = (
        "not-a-dict",
        123,
        [],
        True,
        {"bogus": 1},
        {"channel_id": str(lane_id), "bogus": 1},
        {"unfiled": False},
        {"unfiled": True, "bogus": 1},
    )
    for bad in bad_records:
        assert lanes.lane_ref_of(bad) == lanes.UNFILED
    for bad_id in (True, False, "3"):
        assert (
            lanes.lane_ref_of(
                cast(Any, {"channel_id": str(lane_id), "snapshot_id": bad_id})
            )
            == lanes.UNFILED
        )
        assert (
            lanes.lane_ref_of(
                cast(Any, {"channel_id": str(lane_id), "expected_id": bad_id})
            )
            == lanes.UNFILED
        )


# ── The exit pull ─────────────────────────────────────────────────────────────


def _exit_zip(data: bytes, member: str = "data/save00") -> bytes:
    """A broker exit archive with one save member holding `data`."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(member, data)
        zf.writestr(
            ".broker-manifest.json",
            json.dumps({"files": [{"path": member, "kind": "save"}]}),
        )
    return buf.getvalue()


def _pcsx2(rom: Rom) -> ResolvedContainer:
    container = resolve_entry(
        {
            "platform": rom.platform_slug,
            "host": "http://192.168.1.10:3000",
            "broker_host": "http://192.168.1.10:8000",
            "label": "PCSX2",
        }
    )
    assert container is not None
    return container


def _pull(
    user: User,
    rom: Rom,
    container: ResolvedContainer,
    content: bytes,
    lane: lanes.LaneRef | None,
    base: Save | None = None,
) -> bool:
    with patch("islands.streaming.sync.saves.fetch_save_archive", return_value=content):
        return asyncio.run(
            saves.pull_saves_to_library(
                user.id,
                rom.id,
                container,
                base_save_id=base.id if base else None,
                base_save_hash=base.content_hash if base else None,
                lane=lane,
            )
        )


def _current_save(lane_id: uuid.UUID) -> Save:
    save = lanes.stored_save(_snapshot(_lane(lane_id).current_snapshot_id))
    assert save is not None
    return save


def test_an_exit_pull_files_on_the_lane_the_session_booted(
    rom: Rom, admin_user: User, game_file: RomFile
):
    container = _pcsx2(rom)
    assert _pull(admin_user, rom, container, _exit_zip(b"s1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    assert s1 is not None

    assert _pull(admin_user, rom, container, _exit_zip(b"s2"), _on(lane))

    s2 = _snapshot(_lane(lane.id).current_snapshot_id)
    assert s2.id != s1
    assert s2.parent_snapshot_id == s1


def test_an_exit_pull_with_no_lane_is_stored_as_before(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A session that booted no lane, such as one on a legacy broker, keeps its
    exit out of every lane."""
    assert _pull(admin_user, rom, _pcsx2(rom), _exit_zip(b"s1"), None)

    assert db_snapshot_handler.get_channels_for_rom(rom.id, admin_user.id) == []
    stored = db_save_handler.get_saves(
        user_id=admin_user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
    )
    assert [s.channel_id for s in stored] == [None]


def test_an_idle_exit_pull_adds_no_snapshot(
    rom: Rom, admin_user: User, game_file: RomFile
):
    container = _pcsx2(rom)
    assert _pull(admin_user, rom, container, _exit_zip(b"s1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    assert s1 is not None
    before = _lane_snapshots(lane.id)

    _pull(admin_user, rom, container, _exit_zip(b"s1"), _on(lane))

    assert _lane(lane.id).current_snapshot_id == s1
    assert _lane_snapshots(lane.id) == before


def test_an_exit_equal_to_an_older_snapshot_moves_the_lane_back(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Booting S1 and leaving it unchanged makes the lane follow the pick."""
    container = _pcsx2(rom)
    assert _pull(admin_user, rom, container, _exit_zip(b"s1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    assert _pull(admin_user, rom, container, _exit_zip(b"s2"), _on(lane))
    s2 = _lane(lane.id).current_snapshot_id
    assert s2 != s1

    _pull(admin_user, rom, container, _exit_zip(b"s1"), lanes.LaneRef(lane.id, s1, s2))

    current = _snapshot(_lane(lane.id).current_snapshot_id)
    assert current.save_id == _snapshot(s1).save_id
    assert current.parent_snapshot_id == s1


def test_an_exit_over_a_snapshot_base_files_the_merged_archive(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The exit delta is laid over the booted snapshot's archive."""
    container = _pcsx2(rom)
    assert _pull(admin_user, rom, container, _exit_zip(b"s1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    base = _current_save(lane.id)

    assert _pull(
        admin_user,
        rom,
        container,
        _exit_zip(b"new", member="data/save01"),
        _on(lane),
        base=base,
    )

    merged = _current_save(lane.id)
    assert merged.id != base.id
    path = fs_asset_handler.base_path / merged.full_path
    with zipfile.ZipFile(path) as zf:
        assert zf.read("data/save00") == b"s1"
        assert zf.read("data/save01") == b"new"


def _raw_exit(
    data: bytes, *, core: str = "mgba", library_name: str | None = None
) -> bytes:
    """A RetroArch exit holding one `.srm`, which files as a raw save."""
    session: dict[str, Any] = {"core": core}
    if library_name is not None:
        session["library_name"] = library_name
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("saves/mGBA/Game.srm", data)
        zf.writestr(
            ".broker-manifest.json",
            json.dumps(
                {
                    "version": 1,
                    "session": session,
                    "files": [{"path": "saves/mGBA/Game.srm", "kind": "save"}],
                }
            ),
        )
    return buf.getvalue()


def _pull_raw(
    user: User,
    rom: Rom,
    content: bytes,
    lane: lanes.LaneRef | None,
    container: ResolvedContainer | None = None,
) -> None:
    spec = webstation.ImportSpec(
        kinds=frozenset({"save"}), state_channel="push", state_slot=None
    )
    with patch(
        "islands.streaming.sync.saves.webstation.import_spec", return_value=spec
    ):
        _pull(user, rom, container or _webstation(rom), content, lane)


def _autosaves(user: User, rom: Rom) -> list[Save]:
    return [
        s
        for s in db_save_handler.get_saves(
            user_id=user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
        )
        if s.slot == AUTOSAVE_SLOT
    ]


def test_a_raw_exit_starts_the_default_lane_as_an_autosave_version(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The first `.srm` exit of a launch with no lane yet is the lane's first
    snapshot, and the next one its child."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    first = lane.current_snapshot_id
    assert first is not None

    _pull_raw(admin_user, rom, _raw_exit(b"sram-2"), _on(lane))

    autosaves = _autosaves(admin_user, rom)
    assert len(autosaves) == 2
    assert all(s.channel_id == lane.id for s in autosaves)
    current = _snapshot(_lane(lane.id).current_snapshot_id)
    assert current.parent_snapshot_id == first
    assert _current_save(lane.id).file_name.endswith(".srm")


def test_a_raw_exit_from_an_older_default_snapshot_files_as_its_child(
    rom: Rom, admin_user: User, game_file: RomFile
):
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    _pull_raw(admin_user, rom, _raw_exit(b"sram-2"), _on(lane))
    s2 = _lane(lane.id).current_snapshot_id

    _pull_raw(admin_user, rom, _raw_exit(b"sram-3"), lanes.LaneRef(lane.id, s1, s2))

    current = _snapshot(_lane(lane.id).current_snapshot_id)
    assert current.parent_snapshot_id == s1
    assert _current_save(lane.id).slot == AUTOSAVE_SLOT


def test_a_raw_exit_on_another_lane_files_there_unslotted(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A session booted on a lane other than "default" files its `.srm` on that
    lane, and leaves the `autosave` slot, which RetroArch syncs, where it was."""
    _first_on_default(admin_user, rom, b"a1")
    lane_b, _ = _named_lane(admin_user, rom, "Speedrun", b"b1")

    _pull_raw(admin_user, rom, _raw_exit(b"sram-b"), _on(lane_b))

    filed = _current_save(lane_b.id)
    assert filed.file_name.endswith(".srm")
    assert filed.slot is None
    assert _autosaves(admin_user, rom) == []


@pytest.mark.parametrize(
    "prepared", [True, False], ids=["prepared neutral", "unprepared neutral"]
)
def test_a_raw_exit_matching_a_held_neutral_save_never_reuses_or_mutates_it(
    rom: Rom, admin_user: User, game_file: RomFile, prepared: bool
):
    """Direct `file_exit` refuses a held neutral row, while `_pull_raw` skips
    it and adopts a new NATIVE `.srm` row without mutating the frozen row."""
    lane_a, held = _first_on_default(admin_user, rom, b"neutral-sram")
    a_current = lane_a.current_snapshot_id
    updates: dict[str, Any] = {"format": SaveFormat.NEUTRAL}
    if not prepared:
        updates["shape"] = None
        updates["identity_hash"] = None
    db_save_handler.update_save(held.id, updates, touch=False)
    before_row = db_save_handler.get_save(user_id=admin_user.id, id=held.id)
    assert before_row is not None
    assert before_row.format == SaveFormat.NEUTRAL
    lane_b, _ = _named_lane(admin_user, rom, "Speedrun", b"b1")
    b_current = lane_b.current_snapshot_id

    assert not _file(admin_user, rom, before_row, _on(lane_b), new_row=False)
    assert _lane(lane_b.id).current_snapshot_id == b_current
    assert len(_lane_snapshots(lane_b.id)) == 1

    # A raw exit with the same bytes skips the incompatible neutral row and
    # creates/adopts its own NATIVE `.srm` row without mutating the neutral row.
    _pull_raw(admin_user, rom, _raw_exit(b"neutral-sram"), _on(lane_b))

    assert _lane(lane_a.id).current_snapshot_id == a_current
    adopted = _current_save(lane_b.id)
    assert adopted.id != held.id
    assert adopted.format == SaveFormat.NATIVE
    assert adopted.file_name.lower().endswith(".srm")
    after_row = db_save_handler.get_save(user_id=admin_user.id, id=held.id)
    assert after_row is not None
    assert after_row.format == SaveFormat.NEUTRAL
    assert after_row.shape == before_row.shape
    assert after_row.identity_hash == before_row.identity_hash


def test_an_unchanged_raw_exit_on_default_after_a_device_moved_it_adds_no_branch(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """An unchanged raw exit after a device moves `default` deduplicates with no branch or autosave leak."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    launched = _on(lane)
    _pull_raw(admin_user, rom, _raw_exit(b"sram-device"), launched)
    device_current = _lane(lane.id).current_snapshot_id
    before = _lane_snapshots(lane.id)
    before_autosaves = [s.id for s in _autosaves(admin_user, rom)]

    outcomes: list[bool] = []
    real_file_exit = lanes.file_exit

    async def _record(*args: Any, **kwargs: Any) -> bool:
        filed = await real_file_exit(*args, **kwargs)
        outcomes.append(filed)
        return filed

    with patch("islands.streaming.sync.lanes.file_exit", side_effect=_record):
        _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), launched)

    assert outcomes == [False]
    assert _lane(lane.id).current_snapshot_id == device_current
    assert _lane_snapshots(lane.id) == before
    assert [s.id for s in _autosaves(admin_user, rom)] == before_autosaves


def test_a_changed_raw_exit_on_default_after_a_device_moved_it_branches_unslotted(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """After a device moves `default`, a changed raw `.srm` exit branches on
    `default` while staying unslotted so `slot=autosave` stays on the device's
    save."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    launched = _on(lane)
    _pull_raw(admin_user, rom, _raw_exit(b"sram-device"), launched)
    device_current = _lane(lane.id).current_snapshot_id
    before_ids = {sid for sid, _parent, _kind in _lane_snapshots(lane.id)}
    before_autosaves = [s.id for s in _autosaves(admin_user, rom)]

    _pull_raw(admin_user, rom, _raw_exit(b"sram-branch"), launched)

    assert _lane(lane.id).current_snapshot_id == device_current
    assert [s.id for s in _autosaves(admin_user, rom)] == before_autosaves
    added = [
        (sid, parent, kind)
        for sid, parent, kind in _lane_snapshots(lane.id)
        if sid not in before_ids
    ]
    assert len(added) == 1
    branch_id, branch_parent, branch_kind = added[0]
    assert branch_kind == str(SnapshotKind.BRANCH)
    assert branch_parent == s1
    branch_save = lanes.stored_save(_snapshot(branch_id))
    assert branch_save is not None
    assert branch_save.slot is None
    assert branch_save.channel_id == lane.id


def test_a_queued_exit_pull_without_lane_fields_still_runs(rom: Rom, admin_user: User):
    """A job an older backend queued carries no lane, and stores the exit as before."""
    container = _pcsx2(rom)
    with (
        patch(
            "islands.streaming.sessions.lifecycle.container_for_session",
            return_value=container,
        ),
        patch(
            "islands.streaming.sync.saves.pull_saves_to_library", new=AsyncMock()
        ) as pull,
        patch("islands.streaming.sync.saves.clear_save_pull_pending", new=AsyncMock()),
    ):
        asyncio.run(
            lifecycle.pull_exit_saves(
                user_id=admin_user.id,
                rom_id=rom.id,
                token="t",
                container_key=container.key,
                platform=container.platform,
                broker_session=None,
                settled=True,
            )
        )
        lane_id = uuid.uuid4()
        asyncio.run(
            lifecycle.pull_exit_saves(
                user_id=admin_user.id,
                rom_id=rom.id,
                token="t",
                container_key=container.key,
                platform=container.platform,
                broker_session=None,
                settled=True,
                lane={"channel_id": str(lane_id), "snapshot_id": 3, "expected_id": 4},
            )
        )

    assert [c.kwargs["lane"] for c in pull.call_args_list] == [
        None,
        lanes.LaneRef(lane_id, 3, 4),
    ]


def test_default_lane_ref_refuses_blank_boot_over_existing_default_current(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A blank launch or a fallback over an unbootable `default` current must
    not overwrite an existing `default` current snapshot."""
    older = _archive(rom, admin_user, b"older")
    lane, held = _first_on_default(admin_user, rom, b"s1")
    s1 = lane.current_snapshot_id
    assert s1 is not None

    assert lanes.default_lane_ref(admin_user.id, rom.id, []) is None
    assert lanes.default_lane_ref(admin_user.id, rom.id, [older.id]) == lanes.LaneRef(
        lane.id, None, s1
    )

    db_save_handler.update_save(held.id, {"missing_from_fs": True}, touch=False)
    assert lanes.default_lane_ref(admin_user.id, rom.id, [older.id]) is None
    db_save_handler.update_save(held.id, {"missing_from_fs": False}, touch=False)

    _drop_save(s1)
    assert lanes.default_lane_ref(admin_user.id, rom.id, [older.id]) is None

    db_snapshot_handler.update_channel(lane.id, {"current_snapshot_id": None})
    assert lanes.default_lane_ref(admin_user.id, rom.id, []) == lanes.LaneRef(
        lane.id, None, None
    )


def test_an_unheld_legacy_duplicate_never_shadows_a_held_snapshot_on_rollback(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """When an older unheld legacy copy shares bytes with a held snapshot,
    rolling back matches the held row and advances the lane."""
    s1_bytes = _exit_zip(b"s1")
    unheld = _archive(rom, admin_user, s1_bytes, name="legacy.saves.zip")
    zip_hash = asyncio.run(fs_asset_handler.compute_content_hash(unheld.full_path))
    assert zip_hash is not None
    db_save_handler.update_save(unheld.id, {"content_hash": zip_hash}, touch=False)
    held_s1 = _archive(
        rom, admin_user, s1_bytes, name="held.saves.zip", content_hash=zip_hash
    )
    assert _file(admin_user, rom, held_s1, lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    assert unheld.id < held_s1.id
    s2_save = _archive(rom, admin_user, _exit_zip(b"s2"))
    assert _file(admin_user, rom, s2_save, _on(lane))
    s2 = _lane(lane.id).current_snapshot_id
    assert s2 is not None

    assert _pull(admin_user, rom, _webstation(rom), s1_bytes, _on(_lane(lane.id)))

    s3 = _lane(lane.id).current_snapshot_id
    assert s3 != s2
    assert _snapshot(s3).parent_snapshot_id == s2
    assert _current_save(lane.id).id == held_s1.id


@pytest.mark.parametrize("existing_kind", ["sav", "bsnes"])
def test_a_non_default_raw_exit_never_reuses_another_cores_or_extensions_save(
    rom: Rom, admin_user: User, game_file: RomFile, existing_kind: str
):
    """A non-default RetroArch `.srm` exit creates its own row instead of
    deduplicating against a `.sav` or another core's `.srm`."""
    payload = b"snes-sram"
    if existing_kind == "sav":
        existing = _archive(
            rom,
            admin_user,
            payload,
            emulator="snes9x",
            name="Game.sav",
            file_extension="sav",
        )
    else:
        existing = _archive(
            rom,
            admin_user,
            payload,
            emulator="bsnes",
            name="Game.srm",
            file_extension="srm",
        )
    _first_on_default(admin_user, rom, b"d1")
    lane_b, _ = _named_lane(admin_user, rom, "Speedrun", b"seed")
    db_snapshot_handler.update_channel(lane_b.id, {"current_snapshot_id": None})

    _pull_raw(
        admin_user,
        rom,
        _raw_exit(payload, core="snes9x", library_name="Snes9x"),
        lanes.LaneRef(lane_b.id),
    )

    first = _current_save(lane_b.id)
    assert first.id != existing.id
    assert first.file_name.lower().endswith(".srm")
    assert first.emulator == "snes9x"
    s1 = _lane(lane_b.id).current_snapshot_id
    assert s1 is not None

    _pull_raw(
        admin_user,
        rom,
        _raw_exit(b"snes-sram-2", core="snes9x", library_name="Snes9x"),
        _on(_lane(lane_b.id)),
    )

    s2 = _lane(lane_b.id).current_snapshot_id
    assert s2 != s1
    assert _snapshot(s2).parent_snapshot_id == s1


def test_a_rollback_links_the_native_row_when_an_older_held_neutral_row_shares_its_hash(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """`write_snapshot` only reuses a held row of the same format, so the
    rollback links the native row and never the neutral one."""
    shared = b"shared-sram"
    lane_a, neutral = _first_on_default(admin_user, rom, shared)
    db_save_handler.update_save(neutral.id, {"format": SaveFormat.NEUTRAL}, touch=False)
    lane_b, _ = _named_lane(admin_user, rom, "Speedrun", b"seed")
    db_snapshot_handler.update_channel(lane_b.id, {"current_snapshot_id": None})
    # Creates and adopts a newer NATIVE `.srm` row with the same bytes.
    _pull_raw(
        admin_user,
        rom,
        _raw_exit(shared, core="snes9x", library_name="Snes9x"),
        lanes.LaneRef(lane_b.id),
    )
    native_s1 = _current_save(lane_b.id)
    assert native_s1.id > neutral.id
    assert native_s1.format == SaveFormat.NATIVE
    _pull_raw(
        admin_user,
        rom,
        _raw_exit(b"b2", core="snes9x", library_name="Snes9x"),
        _on(_lane(lane_b.id)),
    )
    before = _lane_snapshots(lane_b.id)

    _pull_raw(
        admin_user,
        rom,
        _raw_exit(shared, core="snes9x", library_name="Snes9x"),
        _on(_lane(lane_b.id)),
    )

    current = _lane(lane_b.id).current_snapshot_id
    assert current not in [snapshot_id for snapshot_id, _, _ in before]
    assert _current_save(lane_b.id).id == native_s1.id
    assert _lane(lane_a.id).current_snapshot_id is not None


def test_a_raw_rollback_is_refused_when_an_older_held_sav_shares_its_hash(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Rolling back a `.srm` lane must not attach an older held `.sav` row
    that happens to share the same content hash."""
    shared = b"shared-sav-srm"
    older_sav = _archive(
        rom,
        admin_user,
        shared,
        emulator="snes9x",
        name="Game.sav",
        file_extension="sav",
    )
    assert asyncio.run(
        lanes.file_exit(
            admin_user,
            rom,
            older_sav,
            lanes.LaneRef(),
            new_row=True,
            emulators=["snes9x"],
            cores=(),
            same_lineage=lambda _booted: True,
            is_copy=saves._copy_rule("snes9x", older_sav.file_name),
        )
    )
    lane_b, _ = _named_lane(admin_user, rom, "Speedrun", b"seed")
    db_snapshot_handler.update_channel(lane_b.id, {"current_snapshot_id": None})

    _pull_raw(
        admin_user,
        rom,
        _raw_exit(shared, core="snes9x", library_name="Snes9x"),
        lanes.LaneRef(lane_b.id),
    )
    native_s1 = _current_save(lane_b.id)
    assert native_s1.id > older_sav.id
    assert native_s1.file_name.lower().endswith(".srm")

    _pull_raw(
        admin_user,
        rom,
        _raw_exit(b"b2", core="snes9x", library_name="Snes9x"),
        _on(_lane(lane_b.id)),
    )
    b2 = _lane(lane_b.id).current_snapshot_id
    before = _lane_snapshots(lane_b.id)

    _pull_raw(
        admin_user,
        rom,
        _raw_exit(shared, core="snes9x", library_name="Snes9x"),
        _on(_lane(lane_b.id)),
    )

    assert _lane(lane_b.id).current_snapshot_id == b2
    assert _lane_snapshots(lane_b.id) == before


def test_a_rollback_is_refused_when_an_older_held_missing_row_shares_its_hash(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Rolling back a lane must not attach an older held `missing_from_fs` row
    that shares the same content hash."""
    shared = _exit_zip(b"shared-missing")
    assert _pull(admin_user, rom, _webstation(rom), shared, lanes.LaneRef())
    lane_a = _lane(_default_lane_id(admin_user, rom))
    missing_row = _current_save(lane_a.id)
    db_save_handler.update_save(missing_row.id, {"missing_from_fs": True}, touch=False)

    lane_b, _ = _named_lane(admin_user, rom, "Speedrun", _exit_zip(b"seed"))
    db_snapshot_handler.update_channel(lane_b.id, {"current_snapshot_id": None})
    assert _pull(admin_user, rom, _webstation(rom), shared, lanes.LaneRef(lane_b.id))
    present_s1 = _current_save(lane_b.id)
    assert present_s1.id > missing_row.id
    assert not present_s1.missing_from_fs

    assert _pull(
        admin_user, rom, _webstation(rom), _exit_zip(b"b2"), _on(_lane(lane_b.id))
    )
    b2 = _lane(lane_b.id).current_snapshot_id
    before = _lane_snapshots(lane_b.id)

    assert _pull(admin_user, rom, _webstation(rom), shared, _on(_lane(lane_b.id)))

    assert _lane(lane_b.id).current_snapshot_id == b2
    assert _lane_snapshots(lane_b.id) == before
    assert _lane(lane_a.id).current_snapshot_id is not None


@pytest.mark.parametrize(
    ("prior_emulator", "prior_core", "exit_core", "exit_library"),
    [
        pytest.param("beetle_psx", None, "beetle_psx", "Beetle PSX", id="beetle-dir"),
        pytest.param(
            "retroarch", "mednafen_psx", "beetle_psx", "Beetle PSX", id="mednafen-alias"
        ),
        pytest.param(
            "Genesis Plus GX",
            None,
            "genesis_plus_gx",
            "Genesis Plus GX",
            id="genesis-dir",
        ),
        pytest.param(
            "retroarch",
            "melondsds",
            "melonds_ds",
            "melonDS DS",
            id="melonds-alias",
        ),
    ],
)
def test_a_raw_exit_advances_a_channel_stored_under_a_retroarch_alias(
    rom: Rom,
    admin_user: User,
    game_file: RomFile,
    prior_emulator: str,
    prior_core: str | None,
    exit_core: str,
    exit_library: str,
):
    """RetroArch core aliases (dir name, core id, mednafen/beetle) match in `may_load`."""
    prior = _archive(
        rom,
        admin_user,
        b"sram-1",
        emulator=prior_emulator,
        name="Game.srm",
        core=prior_core,
        file_extension="srm",
    )
    assert asyncio.run(
        lanes.file_exit(
            admin_user,
            rom,
            prior,
            lanes.LaneRef(),
            new_row=True,
            emulators=[prior_emulator],
            cores=[prior_core] if prior_core else (),
            same_lineage=lambda _booted: True,
            is_copy=saves._copy_rule(prior_emulator, prior.file_name),
        )
    )
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    assert s1 is not None

    _pull_raw(
        admin_user,
        rom,
        _raw_exit(b"sram-2", core=exit_core, library_name=exit_library),
        _on(lane),
    )

    s2 = _lane(lane.id).current_snapshot_id
    assert s2 != s1
    assert _snapshot(s2).parent_snapshot_id == s1


@pytest.mark.parametrize("reason", ["hardcore", "neutral"])
def test_a_raw_exit_on_a_default_lane_that_turned_hardcore_or_neutral_never_leaks_to_autosave(
    rom: Rom, admin_user: User, game_file: RomFile, reason: str
):
    """If `default` turns hardcore or neutral mid-session, a refused raw exit
    is stored unslotted with no channel and never replaces `served_head`."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    assert s1 is not None
    first = _current_save(lane.id)
    lineage = SaveLineage.of(first.emulator, first.file_name)
    before_autosaves = [s.id for s in _autosaves(admin_user, rom)]
    before_served = served_head(admin_user, rom, lineage)
    assert before_served is not None

    if reason == "hardcore":
        db_snapshot_handler.update_channel(lane.id, {"is_hardcore": True})
    else:
        db_save_handler.update_save(
            first.id, {"format": SaveFormat.NEUTRAL}, touch=False
        )

    _pull_raw(admin_user, rom, _raw_exit(b"sram-2"), _on(lane))

    assert _lane(lane.id).current_snapshot_id == s1
    assert [s.id for s in _autosaves(admin_user, rom)] == before_autosaves
    after_served = served_head(admin_user, rom, lineage)
    assert after_served is not None and after_served.id == before_served.id
    unslotted = [
        s
        for s in db_save_handler.get_saves(
            user_id=admin_user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
        )
        if s.slot is None
    ]
    assert len(unslotted) == 1
    assert unslotted[0].channel_id is None


def test_a_raw_exit_stays_unslotted_when_default_turns_hardcore_during_store(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Turning `default` hardcore while `_store_save_file` runs leaves the refused exit unslotted."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    assert s1 is not None
    first = _current_save(lane.id)
    lineage = SaveLineage.of(first.emulator, first.file_name)
    before_autosaves = [s.id for s in _autosaves(admin_user, rom)]
    before_served = served_head(admin_user, rom, lineage)
    assert before_served is not None

    real_scan = scan_save

    async def _flip_hardcore_during_scan(*args: Any, **kwargs: Any) -> Any:
        scanned = await real_scan(*args, **kwargs)
        db_snapshot_handler.update_channel(lane.id, {"is_hardcore": True})
        return scanned

    with patch(
        "islands.streaming.sync.saves.scan_save",
        side_effect=_flip_hardcore_during_scan,
    ):
        _pull_raw(admin_user, rom, _raw_exit(b"sram-2"), _on(lane))

    assert _lane(lane.id).current_snapshot_id == s1
    assert [s.id for s in _autosaves(admin_user, rom)] == before_autosaves
    after_served = served_head(admin_user, rom, lineage)
    assert after_served is not None and after_served.id == before_served.id
    unslotted = [
        s
        for s in db_save_handler.get_saves(
            user_id=admin_user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
        )
        if s.slot is None
    ]
    assert len(unslotted) == 1
    assert unslotted[0].channel_id is None


def test_a_raw_exit_stays_unslotted_when_default_turns_hardcore_before_write_snapshot(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Turning `default` hardcore between `file_exit`'s read and `write_snapshot` leaves the exit unslotted."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    assert s1 is not None
    first = _current_save(lane.id)
    lineage = SaveLineage.of(first.emulator, first.file_name)
    before_autosaves = [s.id for s in _autosaves(admin_user, rom)]
    before_served = served_head(admin_user, rom, lineage)
    assert before_served is not None

    real_prepare = lanes._prepare

    async def _flip_hardcore_during_prepare(*args: Any, **kwargs: Any) -> Any:
        prepared = await real_prepare(*args, **kwargs)
        db_snapshot_handler.update_channel(lane.id, {"is_hardcore": True})
        return prepared

    with patch(
        "islands.streaming.sync.lanes._prepare",
        side_effect=_flip_hardcore_during_prepare,
    ):
        _pull_raw(admin_user, rom, _raw_exit(b"sram-2"), _on(lane))

    assert _lane(lane.id).current_snapshot_id == s1
    assert [s.id for s in _autosaves(admin_user, rom)] == before_autosaves
    after_served = served_head(admin_user, rom, lineage)
    assert after_served is not None and after_served.id == before_served.id
    unslotted = [
        s
        for s in db_save_handler.get_saves(
            user_id=admin_user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
        )
        if s.slot is None
    ]
    assert len(unslotted) == 1
    assert unslotted[0].channel_id is None


def test_a_raw_exit_stays_unslotted_when_default_moves_during_store(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Advancing `default` while `_store_save_file` runs branches the exit without publishing it to `autosave`."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    launched = _on(lane)
    first = _current_save(lane.id)
    lineage = SaveLineage.of(first.emulator, first.file_name)

    real_scan = scan_save
    moved_once = False

    async def _advance_during_scan(*args: Any, **kwargs: Any) -> Any:
        nonlocal moved_once
        scanned = await real_scan(*args, **kwargs)
        if not moved_once:
            moved_once = True
            spec = webstation.ImportSpec(
                kinds=frozenset({"save"}), state_channel="push", state_slot=None
            )
            with (
                patch(
                    "islands.streaming.sync.saves.webstation.import_spec",
                    return_value=spec,
                ),
                patch(
                    "islands.streaming.sync.saves.fetch_save_archive",
                    return_value=_raw_exit(b"sram-device"),
                ),
            ):
                await saves.pull_saves_to_library(
                    admin_user.id,
                    rom.id,
                    _webstation(rom),
                    lane=launched,
                )
        return scanned

    with patch(
        "islands.streaming.sync.saves.scan_save",
        side_effect=_advance_during_scan,
    ):
        _pull_raw(admin_user, rom, _raw_exit(b"sram-branch"), launched)

    device_save = _current_save(lane.id)
    assert device_save.content_hash != first.content_hash
    after_served = served_head(admin_user, rom, lineage)
    assert after_served is not None and after_served.id == device_save.id
    unslotted = [
        s
        for s in db_save_handler.get_saves(
            user_id=admin_user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
        )
        if s.slot is None
    ]
    assert len(unslotted) == 1
    assert unslotted[0].channel_id == lane.id


def test_a_raw_exit_skips_autosave_publish_when_default_turns_hardcore_after_write_snapshot(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Turning `default` hardcore after `write_snapshot` commits prevents guarded `autosave` publication."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    first = _current_save(lane.id)
    lineage = SaveLineage.of(first.emulator, first.file_name)
    before_autosaves = [s.id for s in _autosaves(admin_user, rom)]

    real_write = write_snapshot

    async def _flip_hardcore_after_write(*args: Any, **kwargs: Any) -> Any:
        result = await real_write(*args, **kwargs)
        db_snapshot_handler.update_channel(lane.id, {"is_hardcore": True})
        return result

    with patch(
        "islands.streaming.sync.lanes.write_snapshot",
        side_effect=_flip_hardcore_after_write,
    ):
        _pull_raw(admin_user, rom, _raw_exit(b"sram-2"), _on(lane))

    assert [s.id for s in _autosaves(admin_user, rom)] == before_autosaves
    after_served = served_head(admin_user, rom, lineage)
    assert after_served is not None and after_served.id == first.id
    filed = _current_save(lane.id)
    assert filed.id != first.id
    assert filed.slot is None
    assert filed.channel_id == lane.id


# ── The claim route ───────────────────────────────────────────────────────────


def test_state_picks_name_the_lane_a_launch_with_no_pick_boots(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The play screen highlights the backend's default rather than guessing it."""
    _first_on_default(admin_user, rom, b"a1")
    lane_b, _b_save = _named_lane(admin_user, rom, "Speedrun", b"b1")

    with _streaming(_webstation_entry(rom)), TestClient(app) as client:
        with (
            patch(
                "islands.streaming.containers.webstation.require_import_spec",
                return_value=None,
            ),
            patch(
                "islands.streaming.containers.webstation.default_core",
                return_value=None,
            ),
        ):
            resp = client.get(
                f"/api/streaming/states/{rom.id}", headers=bearer(_token(admin_user))
            )

    assert resp.status_code == 200
    assert resp.json()["default_channel_id"] == str(lane_b.id)


def test_no_default_lane_when_the_newest_save_boots(rom: Rom, admin_user: User):
    _archive(rom, admin_user, b"legacy")

    assert (
        saves.default_lane_id(
            admin_user.id, rom.id, _webstation(rom), imports_raw=False
        )
        is None
    )


@contextmanager
def _streaming(container: dict[str, Any]) -> Iterator[None]:
    cfg = MagicMock()
    cfg.STREAMING_ENABLED = True
    cfg.STREAMING_CONTAINERS = [container]
    reset_cache()
    with patch("islands.streaming.config.cm.get_config", return_value=cfg):
        try:
            yield
        finally:
            reset_cache()


def _token(user: User) -> str:
    return oauth_handler.create_access_token(
        data={
            "sub": user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(user.oauth_scopes),
        },
        expires_delta=timedelta(seconds=OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS),
    )


def _stored(user: User, rom: Rom) -> list[Save]:
    return list(
        db_save_handler.get_saves(
            user_id=user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
        )
    )


def _assert_exit_moves_no_lane(
    user: User, rom: Rom, record: dict[str, Any], content: bytes | None = None
) -> None:
    """Pull the exit of the session `record` describes, a raw one unless
    `content` says otherwise: "default" keeps its current, and the save is kept
    on no lane."""
    assert record["lane"] == {"unfiled": True}
    default_id = _default_lane_id(user, rom)
    current = _lane(default_id).current_snapshot_id
    before = {save.id for save in _stored(user, rom)}

    lane = lanes.lane_ref_of(record["lane"])
    if content is None:
        _pull_raw(user, rom, _raw_exit(b"after-the-launch"), lane)
    else:
        _pull(user, rom, _webstation(rom), content, lane)

    assert _lane(default_id).current_snapshot_id == current
    [kept] = [save for save in _stored(user, rom) if save.id not in before]
    assert (kept.slot, kept.channel_id) == (None, None)


def _claim(
    user: User,
    rom: Rom,
    body: dict[str, Any],
    *,
    upload: MagicMock | None = None,
    activate: MagicMock | None = None,
    **entry: Any,
) -> tuple[Any, MagicMock, dict[str, Any]]:
    """Claim with `body`, returning the response, the upload mock and the record."""
    container = {**_webstation_entry(rom), **entry}
    activate = activate or MagicMock(return_value={"url": "/room/x"})
    upload = upload or MagicMock(return_value="/config/picked.zip")
    with _streaming(container), TestClient(app) as client:
        with (
            patch("islands.streaming.containers.webstation.activate", activate),
            patch("islands.streaming.containers.webstation.upload_archive", upload),
            patch(
                "islands.streaming.background.spawn_sync_task",
                side_effect=lambda coro: coro.close(),
            ),
            patch(
                "islands.streaming.sync.states.hydrate_states_to_broker",
                new=MagicMock(),
            ),
            patch("islands.streaming.sessions.launch.push_to_user", new=AsyncMock()),
        ):
            resp = client.post(
                "/api/streaming/sessions",
                json={"rom_id": rom.id, **body},
                headers=bearer(_token(user)),
            )
        key = session_store.session_redis_key(_webstation(rom, **entry).key)
        raw = asyncio.run(async_cache.get(key))
    return resp, upload, json.loads(raw) if raw else {}


def test_a_claim_with_a_lane_pick_boots_its_snapshot_and_stamps_the_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, s1_save = _first_on_default(admin_user, rom, b"s1")
    s1 = lane.current_snapshot_id
    assert _file(admin_user, rom, _archive(rom, admin_user, b"s2"), _on(lane))
    s2 = _lane(lane.id).current_snapshot_id

    resp, upload, record = _claim(
        admin_user, rom, {"channel_id": str(lane.id), "snapshot_id": s1}
    )

    assert resp.status_code == 202, resp.text
    assert upload.call_args[0][2] == b"s1"
    assert record["lane"] == {
        "channel_id": str(lane.id),
        "snapshot_id": s1,
        "expected_id": s2,
    }
    assert record["restored_save_id"] == s1_save.id


def test_a_claim_with_no_pick_stamps_the_lane_it_booted(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, _ = _first_on_default(admin_user, rom, b"s1")

    resp, upload, record = _claim(admin_user, rom, {})

    assert resp.status_code == 202, resp.text
    assert upload.call_args[0][2] == b"s1"
    assert lanes.lane_ref_of(record["lane"]) == _on(lane)


def test_a_claim_with_a_save_id_boots_that_save_and_files_on_default(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A `save_id`-only request boots the save as before, and its exit goes on
    the "default" lane as it stands at launch."""
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    legacy = _archive(rom, admin_user, b"legacy")

    resp, upload, record = _claim(admin_user, rom, {"save_id": legacy.id})

    assert resp.status_code == 202, resp.text
    assert upload.call_args[0][2] == b"legacy"
    assert lanes.lane_ref_of(record["lane"]) == lanes.LaneRef(
        lane.id, None, lane.current_snapshot_id
    )


def test_a_claim_on_a_container_that_keeps_its_own_files_stamps_no_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Its exit is stored as before and moves no lane."""
    _first_on_default(admin_user, rom, b"s1")
    newer = _archive(rom, admin_user, b"newer")

    resp, upload, record = _claim(admin_user, rom, {}, clears_stale_saves=False)

    assert resp.status_code == 202, resp.text
    assert upload.call_args[0][2] == b"newer"
    assert record["restored_save_id"] == newer.id
    assert "lane" not in record


@pytest.mark.parametrize("pick", [True, False], ids=["lane pick", "no pick"])
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(MagicMock(return_value=None), id="upload refused"),
        pytest.param(MagicMock(side_effect=OSError("broker down")), id="upload error"),
        pytest.param(None, id="file gone"),
    ],
)
def test_a_claim_whose_lane_save_did_not_hydrate_stamps_no_lane(
    rom: Rom,
    admin_user: User,
    game_file: RomFile,
    pick: bool,
    failure: MagicMock | None,
):
    """The game boots blank, and that blank game's exit must not become the
    lane's save."""
    lane, held = _first_on_default(admin_user, rom, b"s1")
    if failure is None:
        (fs_asset_handler.base_path / held.full_path).unlink()
    failure = failure or MagicMock(return_value="/config/picked.zip")
    failure.reset_mock()

    resp, _upload, record = _claim(
        admin_user, rom, {"channel_id": str(lane.id)} if pick else {}, upload=failure
    )

    assert resp.status_code == 202, resp.text
    assert "restored_save_id" not in record
    _assert_exit_moves_no_lane(admin_user, rom, record)


def test_a_claim_whose_foreign_lane_save_did_not_import_stamps_no_lane(
    rom: Rom, admin_user: User, game_file: RomFile, monkeypatch
):
    lane, held = _first_on_default(admin_user, rom, b"s1")
    db_save_handler.update_save(held.id, {"file_name": "Game.srm"}, touch=False)
    spec = webstation.ImportSpec(
        kinds=frozenset({"save"}), state_channel="push", state_slot=None
    )
    monkeypatch.setattr(webstation, "require_import_spec", lambda *_a, **_k: spec)
    monkeypatch.setattr(
        "islands.streaming.sync.imports.hydrate_import_archive",
        AsyncMock(side_effect=OSError("broker down")),
    )

    resp, _upload, record = _claim(admin_user, rom, {"channel_id": str(lane.id)})

    assert resp.status_code == 202, resp.text
    _assert_exit_moves_no_lane(admin_user, rom, record)


@pytest.mark.parametrize("hardcore", [False, True], ids=["theirs", "their hardcore"])
def test_a_claim_for_another_users_lane_is_a_404(
    rom: Rom,
    admin_user: User,
    viewer_user: User,
    game_file: RomFile,
    hardcore: bool,
):
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=viewer_user.id)
    theirs, _ = _first_on_default(viewer_user, rom, b"theirs")
    if hardcore:
        db_snapshot_handler.update_channel(theirs.id, {"is_hardcore": True})

    resp, upload, _record = _claim(admin_user, rom, {"channel_id": str(theirs.id)})

    assert resp.status_code == 404
    upload.assert_not_called()


def test_a_claim_for_a_hardcore_lane_is_a_400(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    db_snapshot_handler.update_channel(lane.id, {"is_hardcore": True})

    resp, upload, _record = _claim(admin_user, rom, {"channel_id": str(lane.id)})

    assert resp.status_code == 400
    upload.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"snapshot_id": 1}, id="snapshot without lane"),
        pytest.param({"save_id": 1, "channel_id": str(uuid.uuid4())}, id="two picks"),
        pytest.param({"channel_id": "not-a-uuid"}, id="bad lane id"),
    ],
)
def test_a_claim_with_a_malformed_pick_is_a_422(
    rom: Rom, admin_user: User, body: dict[str, Any]
):
    resp, upload, _record = _claim(admin_user, rom, body)

    assert resp.status_code == 422
    upload.assert_not_called()


@pytest.mark.parametrize(
    "newest", ["unheld", "held on default", "held on another lane"]
)
def test_a_claim_no_lane_could_boot_files_on_default_unless_another_holds_the_save(
    rom: Rom, admin_user: User, game_file: RomFile, newest: str
):
    """No lane's current boots here, so the newest save does. Another lane's
    progress must not file on "default"."""
    lane, first = _first_on_default(admin_user, rom, b"s1")
    unbootable = first
    booted = b"s1"
    if newest == "held on default":
        unbootable = _archive(rom, admin_user, b"s2")
        assert _file(admin_user, rom, unbootable, _on(lane))
    elif newest == "held on another lane":
        other, _ = _named_lane(admin_user, rom, "Speedrun", b"b1")
        db_snapshot_handler.update_channel(other.id, {"is_hardcore": True})
        booted = b"b1"
    else:
        _archive(rom, admin_user, b"legacy")
        booted = b"legacy"
    db_save_handler.update_save(unbootable.id, {"emulator": "mgba"}, touch=False)

    resp, upload, record = _claim(admin_user, rom, {})

    assert resp.status_code == 202, resp.text
    assert upload.call_args[0][2] == booted
    if newest == "held on another lane":
        _assert_exit_moves_no_lane(admin_user, rom, record)
    else:
        assert lanes.lane_ref_of(record["lane"]) == lanes.LaneRef(
            lane.id, None, _lane(lane.id).current_snapshot_id
        )


def test_a_claim_for_a_snapshot_with_no_save_is_a_400(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    _drop_save(lane.current_snapshot_id)

    resp, upload, _record = _claim(admin_user, rom, {"channel_id": str(lane.id)})

    assert resp.status_code == 400
    upload.assert_not_called()


def _device_current(user: User, rom: Rom) -> Channel:
    """A default lane whose current is a device's `.srm`, which a stream imports."""
    lane, held = _first_on_default(user, rom, b"sram")
    path = fs_asset_handler.base_path / held.full_path
    path.rename(path.with_name("Game.srm"))
    db_save_handler.update_save(held.id, {"file_name": "Game.srm"}, touch=False)
    return lane


@contextmanager
def _imports_srm() -> Iterator[None]:
    spec = webstation.ImportSpec(
        kinds=frozenset({"save"}), state_channel="push", state_slot=None
    )
    with (
        patch("islands.streaming.containers.webstation.import_spec", return_value=spec),
        patch(
            "islands.streaming.containers.webstation.require_import_spec",
            return_value=spec,
        ),
    ):
        yield


def _refusing_once() -> MagicMock:
    return MagicMock(side_effect=[ImportRefusedError([], 0), {"url": "/room/x"}])


@pytest.mark.parametrize(
    "native, second_upload, stamped",
    [
        pytest.param(True, "/config/native.zip", True, id="archive restored"),
        pytest.param(True, None, False, id="archive upload failed"),
        pytest.param(False, None, False, id="no archive"),
    ],
)
def test_a_refused_default_import_keeps_a_lane_only_with_an_archive_restored(
    rom: Rom,
    admin_user: User,
    game_file: RomFile,
    native: bool,
    second_upload: str | None,
    stamped: bool,
):
    if native:
        # Older than the device's save, so the import is what boots first.
        _archive(rom, admin_user, b"native")
    lane = _device_current(admin_user, rom)
    activate = _refusing_once()
    upload = MagicMock(side_effect=["/config/import.zip", second_upload])

    with _imports_srm():
        resp, _upload, record = _claim(
            admin_user, rom, {}, upload=upload, activate=activate
        )

    assert resp.status_code == 202, resp.text
    assert activate.call_count == 2
    if stamped:
        assert lanes.lane_ref_of(record["lane"]) == lanes.LaneRef(
            lane.id, None, lane.current_snapshot_id
        )
    else:
        assert record["lane"] == {"unfiled": True}


def test_a_claim_whose_default_import_failed_with_no_archive_stamps_no_lane(
    rom: Rom, admin_user: User, game_file: RomFile, monkeypatch
):
    """The device's save was lost and the game boots blank, so its exit must not
    replace that save."""
    _device_current(admin_user, rom)
    monkeypatch.setattr(
        "islands.streaming.sync.imports.hydrate_import_archive",
        AsyncMock(side_effect=OSError("broker down")),
    )

    with _imports_srm():
        resp, _upload, record = _claim(admin_user, rom, {})

    assert resp.status_code == 202, resp.text
    _assert_exit_moves_no_lane(admin_user, rom, record)


def test_a_claim_on_a_legacy_broker_stamps_no_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    _first_on_default(admin_user, rom, b"s1")
    entry = {
        "platform": rom.platform_slug,
        "host": "http://192.168.1.10:3000",
        "broker_host": "http://192.168.1.10:8000",
        "label": "PCSX2",
    }
    with _streaming(entry), TestClient(app) as client:
        with (
            patch("islands.streaming.containers.commands.launch") as launch,
            patch(
                "islands.streaming.sync.saves.hydrate_saves_to_broker", new=AsyncMock()
            ),
            patch(
                "islands.streaming.background.spawn_sync_task",
                side_effect=lambda coro: coro.close(),
            ),
            patch(
                "islands.streaming.sync.states.hydrate_states_to_broker",
                new=MagicMock(),
            ),
            patch("islands.streaming.sessions.launch.push_to_user", new=AsyncMock()),
        ):
            resp = client.post(
                "/api/streaming/sessions",
                json={"rom_id": rom.id},
                headers=bearer(_token(admin_user)),
            )
        resolved = resolve_entry(entry)
        assert resolved is not None
        raw = asyncio.run(
            async_cache.get(session_store.session_redis_key(resolved.key))
        )

    assert resp.status_code == 202, resp.text
    launch.assert_called_once()
    assert raw is not None
    assert "lane" not in json.loads(raw)


def _foreign_state(user: User, rom: Rom) -> int:
    """Another emulator's state on disk, which only an import archive delivers."""
    folder = f"{rom.platform_slug}/states/dolphin"
    path = fs_asset_handler.base_path / folder
    path.mkdir(parents=True, exist_ok=True)
    (path / "Game.00.dolphin").write_bytes(b"state")
    return make_state(
        rom, user, "Game.00.dolphin", file_path=folder, emulator="dolphin"
    ).id


@contextmanager
def _imports_states() -> Iterator[None]:
    spec = webstation.ImportSpec(
        kinds=frozenset({"save", "state"}), state_channel="archive", state_slot=0
    )
    with (
        patch("islands.streaming.containers.webstation.import_spec", return_value=spec),
        patch(
            "islands.streaming.containers.webstation.require_import_spec",
            return_value=spec,
        ),
    ):
        yield


def _uploaded(upload: MagicMock) -> dict[str, bytes]:
    """The save and state files of the archive the claim uploaded."""
    with zipfile.ZipFile(io.BytesIO(upload.call_args[0][2])) as zf:
        return {
            name: zf.read(name)
            for name in zf.namelist()
            if name != ".broker-manifest.json"
        }


@pytest.mark.parametrize("foreign", [False, True], ids=["native", "foreign"])
@pytest.mark.parametrize("gone", [False, True], ids=["save carried", "save gone"])
def test_a_claim_with_a_state_stamps_the_lane_only_with_its_save_carried(
    rom: Rom, admin_user: User, game_file: RomFile, foreign: bool, gone: bool
):
    """A state alone still uploads, and its exit must not become the lane's save."""
    if foreign:
        lane = _device_current(admin_user, rom)
    else:
        lane, _ = _first_on_default(admin_user, rom, _exit_zip(b"s1"))
    held = lanes.stored_save(_snapshot(lane.current_snapshot_id))
    assert held is not None
    if gone:
        (fs_asset_handler.base_path / held.full_path).unlink()
    state_id = _foreign_state(admin_user, rom)

    with _imports_states():
        resp, upload, record = _claim(
            admin_user, rom, {"channel_id": str(lane.id), "state_id": state_id}
        )

    assert resp.status_code == 202, resp.text
    assert any(name.startswith(".import/state/") for name in _uploaded(upload))
    if gone:
        assert "restored_save_id" not in record
        _assert_exit_moves_no_lane(admin_user, rom, record)
    else:
        assert lanes.lane_ref_of(record["lane"]) == _on(lane)


def test_a_claim_whose_defaulted_lane_save_is_lost_files_where_the_archive_came_from(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The newest archive boots in place of the lane's save, so the exit goes on
    that archive's lane, not the lost one's."""
    default, _ = _first_on_default(admin_user, rom, _exit_zip(b"a1"))
    _lane_b, held = _named_lane(admin_user, rom, "Speedrun", b"b1")
    path = fs_asset_handler.base_path / held.full_path
    db_save_handler.update_save(held.id, {"file_name": "Game.srm"}, touch=False)
    path.unlink()
    state_id = _foreign_state(admin_user, rom)

    with _imports_states():
        resp, upload, record = _claim(admin_user, rom, {"state_id": state_id})

    assert resp.status_code == 202, resp.text
    assert _uploaded(upload)["data/save00"] == b"a1"
    assert lanes.lane_ref_of(record["lane"]) == lanes.LaneRef(
        default.id, None, default.current_snapshot_id
    )


def test_a_claim_whose_defaulted_lane_save_is_lost_with_no_archive_stamps_no_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane = _device_current(admin_user, rom)
    held = lanes.stored_save(_snapshot(lane.current_snapshot_id))
    assert held is not None
    (fs_asset_handler.base_path / held.full_path).unlink()
    state_id = _foreign_state(admin_user, rom)

    with _imports_states():
        resp, upload, record = _claim(admin_user, rom, {"state_id": state_id})

    assert resp.status_code == 202, resp.text
    upload.assert_called_once()
    _assert_exit_moves_no_lane(admin_user, rom, record)


@pytest.mark.parametrize("current", ["empty", "neutral"])
def test_a_claim_for_a_lane_with_no_save_imports_a_state_over_none(
    rom: Rom, admin_user: User, game_file: RomFile, current: str
):
    """The newest archive stays off, so another lane's progress never files here."""
    lane, held = _first_on_default(admin_user, rom, _exit_zip(b"s1"))
    if current == "empty":
        db_snapshot_handler.update_channel(lane.id, {"current_snapshot_id": None})
    else:
        db_save_handler.update_save(
            held.id, {"format": SaveFormat.NEUTRAL}, touch=False
        )
    _archive(rom, admin_user, _exit_zip(b"newest"))
    state_id = _foreign_state(admin_user, rom)

    with _imports_states():
        resp, upload, record = _claim(
            admin_user, rom, {"channel_id": str(lane.id), "state_id": state_id}
        )

    assert resp.status_code == 202, resp.text
    assert all(name.startswith(".import/state/") for name in _uploaded(upload))
    assert lanes.lane_ref_of(record["lane"]) == _on(_lane(lane.id))
    assert "restored_save_id" not in record


@pytest.mark.parametrize("moved", [False, True], ids=["replaces it", "branches"])
def test_a_raw_exit_from_an_older_pick_never_replaces_a_neutral_current(
    rom: Rom, admin_user: User, game_file: RomFile, moved: bool
):
    """Refused while the neutral save would be replaced. Once a device has moved
    the lane the exit only branches, so it is kept on the lane."""
    _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    s1 = lane.current_snapshot_id
    assert s1 is not None
    _pull_raw(admin_user, rom, _raw_exit(b"sram-2"), _on(lane))
    s2 = _lane(lane.id).current_snapshot_id
    second = _current_save(lane.id)
    current = _restore(admin_user, rom, lane.id, s1) if moved else s2
    db_save_handler.update_save(second.id, {"format": SaveFormat.NEUTRAL}, touch=False)
    before = _lane_snapshots(lane.id)

    _pull_raw(admin_user, rom, _raw_exit(b"sram-3"), lanes.LaneRef(lane.id, s1, s2))

    assert _lane(lane.id).current_snapshot_id == current
    added = _lane_snapshots(lane.id)[len(before) :]
    if moved:
        assert [(parent, kind) for _id, parent, kind in added] == [(s1, "branch")]
    else:
        assert added == []


@pytest.mark.parametrize(
    "case, stamped",
    [
        pytest.param("held on another lane", False, id="held on another lane"),
        pytest.param("unlisted on default", True, id="unlisted on default"),
        pytest.param("listed on default", False, id="listed default, held elsewhere"),
    ],
)
def test_a_save_id_pick_files_on_default_only_when_no_other_lane_holds_the_save(
    rom: Rom, admin_user: User, game_file: RomFile, case: str, stamped: bool
):
    """The snapshots holding the save decide, not the lane its row is listed on."""
    default, picked = _first_on_default(admin_user, rom, b"s1")
    if case == "unlisted on default":
        db_save_handler.update_save(picked.id, {"channel_id": None}, touch=False)
    else:
        _other, picked = _named_lane(admin_user, rom, "Speedrun", b"b1")
        if case == "listed on default":
            db_save_handler.update_save(
                picked.id,
                {"channel_id": default.id, "slot": AUTOSAVE_SLOT},
                touch=False,
            )

    resp, _upload, record = _claim(admin_user, rom, {"save_id": picked.id})

    assert resp.status_code == 202, resp.text
    if stamped:
        assert lanes.lane_ref_of(record["lane"]) == lanes.LaneRef(
            default.id, None, default.current_snapshot_id
        )
    else:
        _assert_exit_moves_no_lane(admin_user, rom, record)


def test_a_refused_import_of_a_save_on_no_bootable_lane_files_on_default(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The refused save is another lane's and the archive booted instead is held
    by none, so the exit goes on "default", as when the import fails earlier."""
    lane, first = _first_on_default(admin_user, rom, b"s1")
    db_save_handler.update_save(first.id, {"emulator": "mgba"}, touch=False)
    _archive(rom, admin_user, b"native")
    other, held = _named_lane(admin_user, rom, "Speedrun", b"sram")
    path = fs_asset_handler.base_path / held.full_path
    path.rename(path.with_name("Game.srm"))
    db_save_handler.update_save(held.id, {"file_name": "Game.srm"}, touch=False)
    db_snapshot_handler.update_channel(other.id, {"is_hardcore": True})
    activate = _refusing_once()
    upload = MagicMock(side_effect=["/config/import.zip", "/config/native.zip"])

    with _imports_srm():
        resp, _upload, record = _claim(
            admin_user, rom, {}, upload=upload, activate=activate
        )

    assert resp.status_code == 202, resp.text
    assert activate.call_count == 2
    assert upload.call_args[0][2] == b"native"
    assert lanes.lane_ref_of(record["lane"]) == lanes.LaneRef(
        lane.id, None, lane.current_snapshot_id
    )


@pytest.mark.parametrize("native", [False, True], ids=["raw", "native"])
def test_an_unfiled_exit_pull_keeps_the_save_off_every_lane(
    rom: Rom, admin_user: User, game_file: RomFile, native: bool
):
    _first_on_default(admin_user, rom, b"s1")

    _assert_exit_moves_no_lane(
        admin_user,
        rom,
        {"lane": lanes.lane_record(lanes.UNFILED)},
        _exit_zip(b"s2") if native else None,
    )


@pytest.mark.parametrize("keeps_default", [True, False], ids=["default", "no default"])
def test_a_save_id_pick_of_a_deleted_lanes_save_files_on_default(
    rom: Rom, admin_user: User, game_file: RomFile, keeps_default: bool
):
    """The archival snapshot a deleted lane leaves is no lane's progress."""
    default, _ = _first_on_default(admin_user, rom, b"s1")
    other, picked = _named_lane(admin_user, rom, "Speedrun", b"b1")
    db_snapshot_handler.delete_channel(other.id)
    if not keeps_default:
        db_snapshot_handler.delete_channel(default.id)
    assert db_snapshot_handler.get_held_save_ids([picked.id])

    resp, _upload, record = _claim(admin_user, rom, {"save_id": picked.id})

    assert resp.status_code == 202, resp.text
    assert lanes.lane_ref_of(record["lane"]) == (
        lanes.LaneRef(default.id, None, default.current_snapshot_id)
        if keeps_default
        else lanes.LaneRef()
    )


def test_a_claim_with_a_state_over_a_corrupt_lane_archive_stamps_no_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """The archive reads but is not a zip, so only the state lands."""
    lane, _ = _first_on_default(admin_user, rom, b"not a zip")
    state_id = _foreign_state(admin_user, rom)

    with _imports_states():
        resp, upload, record = _claim(
            admin_user, rom, {"channel_id": str(lane.id), "state_id": state_id}
        )

    assert resp.status_code == 202, resp.text
    assert all(name.startswith(".import/state/") for name in _uploaded(upload))
    assert "restored_save_id" not in record
    _assert_exit_moves_no_lane(admin_user, rom, record)


def test_a_claim_with_a_state_whose_newest_archive_is_gone_stamps_no_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """No lane boots here and the newest archive is gone off disk."""
    with sync_session.begin() as session:
        assert (
            channel_for_slot(session, admin_user.id, rom.id, AUTOSAVE_SLOT, create=True)
            is not None
        )
    archive = _archive(rom, admin_user, _exit_zip(b"s1"))
    (fs_asset_handler.base_path / archive.full_path).unlink()
    state_id = _foreign_state(admin_user, rom)

    with _imports_states():
        resp, _upload, record = _claim(admin_user, rom, {"state_id": state_id})

    assert resp.status_code == 202, resp.text
    assert "restored_save_id" not in record
    _assert_exit_moves_no_lane(admin_user, rom, record)


@pytest.mark.parametrize("path", ["import", "plain"])
def test_a_claim_that_cannot_tell_its_lane_launches_unfiled(
    rom: Rom, admin_user: User, game_file: RomFile, path: str, monkeypatch
):
    """A database error while choosing the lane never fails the launch."""
    _archive(rom, admin_user, _exit_zip(b"legacy"))
    monkeypatch.setattr(
        lanes, "default_lane_ref", MagicMock(side_effect=OSError("database gone"))
    )
    body = {"state_id": _foreign_state(admin_user, rom)} if path == "import" else {}

    with _imports_states():
        resp, _upload, record = _claim(admin_user, rom, body)

    assert resp.status_code == 202, resp.text
    assert record["lane"] == {"unfiled": True}


@pytest.mark.parametrize(
    "picker, session",
    [(True, {}), (False, {}), (True, {"launched_at": "2026-01-01T00:00:00+00:00"})],
    ids=["picker", "keeps its files", "launched with no lane recorded"],
)
def test_the_lane_an_exit_pull_is_queued_with_when_the_session_has_none(
    rom: Rom,
    admin_user: User,
    game_file: RomFile,
    picker: bool,
    session: StreamingSession,
):
    """A session that ended while the game was still starting says nothing of
    what it booted. A launched one with no lane recorded came from an older
    backend."""
    container = (
        _webstation(rom) if picker else _webstation(rom, clears_stale_saves=False)
    )
    assert container.supports_save_picker is picker
    mark = saves.SavePullMark(admin_user.id, rom.id, "token")

    with patch(
        "islands.streaming.sessions.lifecycle.streaming_queue.enqueue"
    ) as enqueue:
        asyncio.run(
            lifecycle.collect_exit_saves(container, session, mark, settled=True)
        )

    record = enqueue.call_args.kwargs["kwargs"]["lane"]
    if session:
        assert record is None
    elif picker:
        _first_on_default(admin_user, rom, b"s1")
        _assert_exit_moves_no_lane(admin_user, rom, {"lane": record})
    else:
        assert record is None
        _pull_raw(admin_user, rom, _raw_exit(b"sram-1"), lanes.LaneRef())
        default_id = _default_lane_id(admin_user, rom)
        current = _lane(default_id).current_snapshot_id
        before = {save.id for save in _stored(admin_user, rom)}

        _pull_raw(admin_user, rom, _raw_exit(b"sram-2"), record, container)

        [kept] = [s for s in _stored(admin_user, rom) if s.id not in before]
        assert (kept.slot, kept.channel_id) == (AUTOSAVE_SLOT, default_id)
        moved = _lane(default_id).current_snapshot_id
        assert moved != current
        assert _snapshot(moved).save_id == kept.id


def test_a_claim_with_a_state_over_a_base_that_stages_nothing_stamps_no_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A valid zip holding only junk puts nothing of the lane's save on the
    container."""
    lane, _ = _first_on_default(admin_user, rom, _exit_zip(b"s1", ".junk"))
    state_id = _foreign_state(admin_user, rom)

    with _imports_states():
        resp, upload, record = _claim(
            admin_user, rom, {"channel_id": str(lane.id), "state_id": state_id}
        )

    assert resp.status_code == 202, resp.text
    assert all(name.startswith(".import/state/") for name in _uploaded(upload))
    assert "restored_save_id" not in record
    _assert_exit_moves_no_lane(admin_user, rom, record)


def test_a_raw_exit_is_kept_when_the_default_lane_cannot_be_read(
    rom: Rom, admin_user: User, game_file: RomFile, monkeypatch
):
    lane, _ = _first_on_default(admin_user, rom, b"s1")
    monkeypatch.setattr(
        lanes, "_publish_filed_save", MagicMock(side_effect=OSError("database gone"))
    )

    _pull_raw(admin_user, rom, _raw_exit(b"sram"), _on(lane))

    assert len(_stored(admin_user, rom)) == 2
    assert _autosaves(admin_user, rom) == []
    filed = _current_save(lane.id)
    assert filed.slot is None
    assert filed.channel_id == lane.id


def test_a_no_pick_claim_with_a_hardcore_default_lane_launches_unfiled(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """When `default` is hardcore, a no-pick launch must stamp unfiled so a raw
    exit leaves `slot=autosave` and the hardcore lane untouched."""
    _pull_raw(admin_user, rom, _raw_exit(b"hc-sram"), lanes.LaneRef())
    lane = _lane(_default_lane_id(admin_user, rom))
    hc_current = lane.current_snapshot_id
    hc_autosaves = _autosaves(admin_user, rom)
    assert len(hc_autosaves) == 1
    db_snapshot_handler.update_channel(lane.id, {"is_hardcore": True})

    with _imports_srm():
        resp, _upload, record = _claim(admin_user, rom, {})

    assert resp.status_code == 202, resp.text
    assert lanes.lane_ref_of(record["lane"]) == lanes.UNFILED

    _pull_raw(
        admin_user,
        rom,
        _raw_exit(b"softcore-exit"),
        lanes.lane_ref_of(record["lane"]),
    )

    assert _lane(lane.id).current_snapshot_id == hc_current
    assert len(_lane_snapshots(lane.id)) == 1
    assert [s.id for s in _autosaves(admin_user, rom)] == [hc_autosaves[0].id]
    unslotted = [
        s
        for s in db_save_handler.get_saves(
            user_id=admin_user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
        )
        if s.slot is None and s.file_name.endswith(".srm")
    ]
    assert len(unslotted) == 1
    assert unslotted[0].channel_id is None


def _rpcs3_state(user: User, rom: Rom, data: bytes = b"state") -> int:
    """An RPCS3 exit state on disk, which normally resumes from the newest archive."""
    folder = f"{rom.platform_slug}/states/rpcs3"
    path = fs_asset_handler.base_path / folder
    path.mkdir(parents=True, exist_ok=True)
    (path / "Game.SAVESTAT").write_bytes(data)
    return make_state(rom, user, "Game.SAVESTAT", file_path=folder, emulator="rpcs3").id


def test_a_no_pick_claim_on_an_archive_resume_picker_imports_state_over_restored_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """When the winning lane's current is a restored older snapshot, the newest
    state is not in that archive and must be imported into it."""
    lane, s1_save = _first_on_default(
        admin_user, rom, _exit_zip(b"s1"), emulator="rpcs3"
    )
    s1 = lane.current_snapshot_id
    assert s1 is not None
    assert _file(
        admin_user,
        rom,
        _archive(rom, admin_user, _exit_zip(b"s2"), emulator="rpcs3"),
        _on(lane),
        emulator="rpcs3",
    )
    _restore(admin_user, rom, lane.id, s1, emulator="rpcs3")
    state_id = _rpcs3_state(admin_user, rom)

    with _imports_states():
        resp, upload, record = _claim(
            admin_user, rom, {"state_id": state_id}, emulator="rpcs3"
        )

    assert resp.status_code == 202, resp.text
    uploaded = _uploaded(upload)
    assert uploaded["data/save00"] == b"s1"
    assert any(name.startswith(".import/state/") for name in uploaded)
    assert lanes.lane_ref_of(record["lane"]) == _on(_lane(lane.id))
    assert record["restored_save_id"] == s1_save.id


@pytest.mark.parametrize("current", ["empty", "neutral"])
def test_a_lane_pick_with_no_save_on_an_archive_resume_picker_imports_newest_state(
    rom: Rom, admin_user: User, game_file: RomFile, current: str
):
    """Picking an empty or neutral-current lane boots no archive, so even the
    newest state must ride an import archive rather than drop the resume."""
    lane, held = _first_on_default(admin_user, rom, _exit_zip(b"s1"), emulator="rpcs3")
    if current == "empty":
        db_snapshot_handler.update_channel(lane.id, {"current_snapshot_id": None})
    else:
        db_save_handler.update_save(
            held.id, {"format": SaveFormat.NEUTRAL}, touch=False
        )
    state_id = _rpcs3_state(admin_user, rom)
    activate = MagicMock(return_value={"url": "/room/x"})

    with _imports_states():
        resp, upload, record = _claim(
            admin_user,
            rom,
            {"channel_id": str(lane.id), "state_id": state_id},
            activate=activate,
            emulator="rpcs3",
        )

    assert resp.status_code == 202, resp.text
    uploaded = _uploaded(upload)
    assert uploaded
    assert all(name.startswith(".import/state/") for name in uploaded)
    assert activate.call_args.kwargs["resume_slot"] == 0
    assert lanes.lane_ref_of(record["lane"]) == _on(_lane(lane.id))


@pytest.mark.parametrize("fault", ["missing_from_fs", "no_save"])
def test_a_no_pick_claim_stamps_unfiled_when_default_current_cannot_boot(
    rom: Rom, admin_user: User, game_file: RomFile, fault: str
):
    """When `default` already has a current snapshot that cannot boot, a blank
    launch stamps `UNFILED` rather than letting its exit overwrite `default`."""
    lane, held = _first_on_default(admin_user, rom, _exit_zip(b"s1"))
    s1 = lane.current_snapshot_id
    assert s1 is not None
    if fault == "missing_from_fs":
        db_save_handler.update_save(held.id, {"missing_from_fs": True}, touch=False)
    else:
        _drop_save(s1)
        db_save_handler.delete_save(held.id)

    resp, upload, record = _claim(admin_user, rom, {})

    assert resp.status_code == 202, resp.text
    upload.assert_not_called()
    assert record["lane"] == {"unfiled": True}
    _assert_exit_moves_no_lane(admin_user, rom, record)
    assert _lane(lane.id).current_snapshot_id == s1


@pytest.mark.parametrize("fault", ["missing_from_fs", "no_save"])
def test_a_no_pick_claim_falling_back_to_an_older_save_stamps_unfiled_when_default_current_cannot_boot(
    rom: Rom, admin_user: User, game_file: RomFile, fault: str
):
    """When `default`'s current snapshot has a missing or absent save while an
    older unheld archive exists on disk, a no-pick claim boots the older
    archive, stamps `UNFILED`, and leaves `default`'s current unchanged."""
    _archive(rom, admin_user, _exit_zip(b"older"), name="older.saves.zip")
    lane, held = _first_on_default(admin_user, rom, _exit_zip(b"s1"))
    s1 = lane.current_snapshot_id
    assert s1 is not None
    if fault == "missing_from_fs":
        db_save_handler.update_save(held.id, {"missing_from_fs": True}, touch=False)
    else:
        _drop_save(s1)
        db_save_handler.delete_save(held.id)

    resp, upload, record = _claim(admin_user, rom, {})

    assert resp.status_code == 202, resp.text
    assert _uploaded(upload)["data/save00"] == b"older"
    assert record["lane"] == {"unfiled": True}
    _assert_exit_moves_no_lane(admin_user, rom, record)
    assert _lane(lane.id).current_snapshot_id == s1


def test_an_explicit_channel_pick_re_resolves_after_wait_for_save_pull(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """An explicit `channel_id` pick without `snapshot_id` refreshes the lane's
    current after waiting out an in-flight exit pull, so it boots the latest
    snapshot and advances it instead of branching."""
    lane, _ = _first_on_default(admin_user, rom, _exit_zip(b"s1"))
    s2_bytes = _exit_zip(b"s2")

    async def _finish_pull(_user_id: int, _rom_id: int) -> bool:
        assert await lanes.file_exit(
            admin_user,
            rom,
            _archive(rom, admin_user, s2_bytes),
            _on(_lane(lane.id)),
            new_row=True,
            emulators=[EMULATOR],
            cores=(),
            same_lineage=lambda booted: saves._is_restorable(booted, EMULATOR),
            is_copy=saves._copy_rule(EMULATOR, saves.BROKER_ARCHIVE_SUFFIX),
        )
        return True

    with patch(
        "islands.streaming.sync.saves.wait_for_save_pull", side_effect=_finish_pull
    ):
        resp, upload, record = _claim(admin_user, rom, {"channel_id": str(lane.id)})

    assert resp.status_code == 202, resp.text
    s2 = _lane(lane.id).current_snapshot_id
    assert s2 is not None and s2 != lane.current_snapshot_id
    assert _uploaded(upload)["data/save00"] == b"s2"
    assert lanes.lane_ref_of(record["lane"]) == _on(_lane(lane.id))
    assert _pull(
        admin_user,
        rom,
        _webstation(rom),
        _exit_zip(b"s3"),
        lanes.lane_ref_of(record["lane"]),
    )
    s3 = _lane(lane.id).current_snapshot_id
    assert s3 != s2
    assert _snapshot(s3).parent_snapshot_id == s2
    assert _snapshot(s3).kind == SnapshotKind.CHANNEL


def test_an_explicit_snapshot_pick_refreshes_the_lane_current_after_wait_for_save_pull(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A pick of an older snapshot expects the current the in-flight exit pull
    files, so its exit rewinds the lane instead of branching."""
    lane, _ = _first_on_default(admin_user, rom, _exit_zip(b"s1"))
    s1 = lane.current_snapshot_id
    assert _pull(
        admin_user, rom, _webstation(rom), _exit_zip(b"s2"), _on(_lane(lane.id))
    )

    async def _finish_pull(_user_id: int, _rom_id: int) -> bool:
        assert await lanes.file_exit(
            admin_user,
            rom,
            _archive(rom, admin_user, _exit_zip(b"s3")),
            _on(_lane(lane.id)),
            new_row=True,
            emulators=[EMULATOR],
            cores=(),
            same_lineage=lambda booted: saves._is_restorable(booted, EMULATOR),
            is_copy=saves._copy_rule(EMULATOR, saves.BROKER_ARCHIVE_SUFFIX),
        )
        return True

    with patch(
        "islands.streaming.sync.saves.wait_for_save_pull", side_effect=_finish_pull
    ):
        resp, upload, record = _claim(
            admin_user, rom, {"channel_id": str(lane.id), "snapshot_id": s1}
        )

    assert resp.status_code == 202, resp.text
    assert _uploaded(upload)["data/save00"] == b"s1"
    s3 = _lane(lane.id).current_snapshot_id
    assert lanes.lane_ref_of(record["lane"]) == lanes.LaneRef(lane.id, s1, s3)
    assert _pull(
        admin_user,
        rom,
        _webstation(rom),
        _exit_zip(b"s4"),
        lanes.lane_ref_of(record["lane"]),
    )
    s4 = _lane(lane.id).current_snapshot_id
    assert s4 != s3
    assert _snapshot(s4).parent_snapshot_id == s1
    assert _snapshot(s4).kind == SnapshotKind.CHANNEL


def test_a_claim_on_an_archive_resume_picker_refreshes_resume_plan_after_save_pull(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """When an in-flight pull files a newer unfiled archive while the winning
    lane stays on an older one, the post-barrier resume plan still imports the
    newest state into the lane's archive."""
    lane, s1_save = _first_on_default(
        admin_user, rom, _exit_zip(b"s1"), emulator="rpcs3"
    )
    state_id = _rpcs3_state(admin_user, rom)

    async def _finish_unfiled_pull(_user_id: int, _rom_id: int) -> bool:
        _archive(
            rom,
            admin_user,
            _exit_zip(b"newer-unfiled"),
            emulator="rpcs3",
            updated_at=s1_save.updated_at + timedelta(seconds=10),
        )
        return True

    with (
        _imports_states(),
        patch(
            "islands.streaming.sync.saves.wait_for_save_pull",
            side_effect=_finish_unfiled_pull,
        ),
    ):
        resp, upload, record = _claim(
            admin_user, rom, {"state_id": state_id}, emulator="rpcs3"
        )

    assert resp.status_code == 202, resp.text
    uploaded = _uploaded(upload)
    assert uploaded["data/save00"] == b"s1"
    assert any(name.startswith(".import/state/") for name in uploaded)
    assert lanes.lane_ref_of(record["lane"]) == _on(_lane(lane.id))


def test_a_whole_card_picker_container_refuses_channel_picks_and_stamps_no_lane(
    admin_user: User,
):
    """A container that combines `memory_card_sync` and `clears_stale_saves`
    evacuates whole memory cards instead of exit save pulls, so it refuses
    channel picks and leaves no-pick launches unlaned."""
    ps2 = make_platform("ps2")
    ps2_rom = make_rom(ps2, "ps2-rom", fs_stem="ps2")
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=ps2_rom.id,
            file_name="game.iso",
            file_path=ps2_rom.fs_path,
            file_size_bytes=1024,
            sha1_hash="c" * 40,
        )
    )
    lane, _ = _first_on_default(admin_user, ps2_rom, _exit_zip(b"s1"), emulator="pcsx2")
    container = _webstation(
        ps2_rom,
        emulator="pcsx2",
        memory_card_sync=True,
        clears_stale_saves=True,
    )
    assert container.supports_save_picker is True
    assert container.memory_card_sync is True
    assert lanes.supports_lanes(container) is False

    with pytest.raises(HTTPException) as exc:
        saves.resolve_lane_pick(admin_user.id, ps2_rom, container, lane.id, None)
    assert exc.value.status_code == 400

    with (
        patch(
            "islands.streaming.endpoints.claim._probe_container_card",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "islands.streaming.endpoints.claim._settle_memory_card",
            new=AsyncMock(return_value=None),
        ),
    ):
        resp, _upload, record = _claim(
            admin_user,
            ps2_rom,
            {},
            emulator="pcsx2",
            memory_card_sync=True,
            clears_stale_saves=True,
        )

    assert resp.status_code == 202, resp.text
    assert "lane" not in record


# ── Swapping games ────────────────────────────────────────────────────────────


def _rom_on_another_platform() -> Rom:
    """A rom on a second platform the same station serves, with the file a lane needs."""
    platform = make_platform("n64")
    other = make_rom(platform, "n64-rom", fs_stem="n64")
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=other.id,
            file_name="game.n64",
            file_path=other.fs_path,
            file_size_bytes=1024,
            sha1_hash="f" * 40,
        )
    )
    return other


def _station(*roms: Rom, emulator: str = EMULATOR) -> dict[str, Any]:
    """One webstation container serving every rom's platform."""
    return {
        "host": "http://192.168.1.10:3000",
        "broker_host": "http://192.168.1.10:8000",
        "protocol": "webstation",
        "platforms": {rom.platform_slug: emulator for rom in roms},
    }


def _room(platform: str) -> dict[str, Any]:
    """The stored session of the station serving `platform`."""
    [container] = containers_for_platform(platform)
    raw = asyncio.run(async_cache.get(session_store.session_redis_key(container.key)))
    assert raw is not None
    return cast(dict[str, Any], json.loads(raw))


class _Swapped(NamedTuple):
    response: Any
    # The room after the claim, then after the swap.
    before: dict[str, Any]
    after: dict[str, Any]
    upload: MagicMock
    # The outgoing game's exit pull, as it was queued.
    enqueue: MagicMock


def _swap(
    user: User,
    first: Rom,
    second: Rom,
    *,
    upload: MagicMock | None = None,
    swap_in: MagicMock | None = None,
    emulator: str = EMULATOR,
    state_id: int | None = None,
) -> _Swapped:
    """Claim `first` on a station serving both games, then swap the room to `second`."""
    collection = db_collection_handler.add_collection(
        Collection(name="Game Night", description="", user_id=user.id),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        collection.id, [first.id, second.id], visibility=UNRESTRICTED
    )
    upload = upload or MagicMock(return_value="/config/picked.zip")
    swap_in = swap_in or MagicMock(return_value={"game_id": "r1-g1", "url": "/room/x"})
    headers = bearer(_token(user))
    status = {"active": True, "supports_game_swap": True, "viewers": []}
    with (
        _streaming(_station(first, second, emulator=emulator)),
        TestClient(app) as client,
        patch(
            "islands.streaming.containers.webstation.activate",
            return_value={"url": "/room/x"},
        ),
        patch("islands.streaming.containers.webstation.upload_archive", upload),
        patch(
            "islands.streaming.containers.webstation.session_status",
            return_value=status,
        ),
        patch(
            "islands.streaming.background.spawn_sync_task",
            side_effect=lambda coro: coro.close(),
        ),
        patch(
            "islands.streaming.sync.states.hydrate_states_to_broker", new=MagicMock()
        ),
        patch("islands.streaming.sessions.launch.push_to_user", new=AsyncMock()),
        patch("islands.streaming.sessions.game_swap.push_to_user", new=AsyncMock()),
    ):
        claimed = client.post(
            "/api/streaming/sessions", json={"rom_id": first.id}, headers=headers
        )
        assert claimed.status_code == 202, claimed.text
        before = _room(first.platform_slug)
        picked = client.get(
            f"/api/streaming/sessions/{first.platform_slug}/swap-candidates",
            params={"collection_id": collection.id},
            headers=headers,
        )
        assert picked.status_code == 200, picked.text
        report = {
            "game_id": before["broker_session_id"],
            "state_saved": False,
            "state_slot": 0,
        }
        swap_body: dict[str, Any] = {"rom_id": second.id}
        if state_id is not None:
            swap_body["state_id"] = state_id
        with (
            patch(
                "islands.streaming.containers.webstation.swap_out", return_value=report
            ),
            patch("islands.streaming.containers.webstation.swap_in", swap_in),
            patch(
                "islands.streaming.sessions.lifecycle.streaming_queue.enqueue"
            ) as enqueue,
        ):
            resp = client.post(
                f"/api/streaming/sessions/{first.platform_slug}/swap-game",
                json=swap_body,
                headers=headers,
            )
        after = _room(first.platform_slug)
    return _Swapped(resp, before, after, upload, enqueue)


def test_a_swap_in_boots_the_next_games_newest_lane_and_stamps_it(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A swapped-in game boots what a claim with no pick would, and its exit
    files there."""
    lane_a, _ = _first_on_default(admin_user, rom, b"a1")
    other = _rom_on_another_platform()
    _first_on_default(admin_user, other, b"b1")
    lane_b, held_b = _named_lane(admin_user, other, "Speedrun", b"b2")

    swapped = _swap(admin_user, rom, other)

    assert swapped.response.status_code == 200, swapped.response.text
    assert lanes.lane_ref_of(swapped.before["lane"]) == _on(lane_a)
    assert swapped.upload.call_args[0][2] == b"b2"
    assert swapped.after["rom_id"] == other.id
    assert lanes.lane_ref_of(swapped.after["lane"]) == _on(lane_b)
    assert swapped.after["restored_save_id"] == held_b.id


def test_an_exit_after_a_swap_files_under_the_swapped_in_game(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane_a, _ = _first_on_default(admin_user, rom, b"a1")
    a_current = lane_a.current_snapshot_id
    other = _rom_on_another_platform()
    lane_b, _ = _first_on_default(admin_user, other, b"b1")
    b1 = lane_b.current_snapshot_id
    swapped = _swap(admin_user, rom, other)
    assert swapped.response.status_code == 200, swapped.response.text

    assert _pull(
        admin_user,
        other,
        _webstation(other),
        _exit_zip(b"b2"),
        lanes.lane_ref_of(swapped.after["lane"]),
    )

    moved = _lane(lane_b.id).current_snapshot_id
    assert moved != b1
    assert _snapshot(moved).parent_snapshot_id == b1
    assert _lane(lane_a.id).current_snapshot_id == a_current


def test_the_outgoing_games_exit_files_on_the_lane_it_booted(
    rom: Rom, admin_user: User, game_file: RomFile
):
    lane_a, _ = _first_on_default(admin_user, rom, b"a1")
    a1 = lane_a.current_snapshot_id
    other = _rom_on_another_platform()
    _first_on_default(admin_user, other, b"b1")

    swapped = _swap(admin_user, rom, other)

    assert swapped.response.status_code == 200, swapped.response.text
    queued = swapped.enqueue.call_args.kwargs["kwargs"]
    assert queued["rom_id"] == rom.id
    assert queued["lane"] == swapped.before["lane"]
    assert _pull(
        admin_user,
        rom,
        _webstation(rom),
        _exit_zip(b"a2"),
        lanes.lane_ref_of(queued["lane"]),
    )
    moved = _lane(lane_a.id).current_snapshot_id
    assert moved != a1
    assert _snapshot(moved).parent_snapshot_id == a1


def test_the_room_between_games_has_no_lane_and_its_exit_moves_none(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """A swap-in that failed leaves the room between games, where there is no
    game whose exit could file."""
    lane_a, _ = _first_on_default(admin_user, rom, b"a1")
    a_current = lane_a.current_snapshot_id
    other = _rom_on_another_platform()
    _first_on_default(admin_user, other, b"b1")
    failing = MagicMock(
        side_effect=HTTPException(status_code=502, detail="the broker is down")
    )

    swapped = _swap(admin_user, rom, other, swap_in=failing)

    assert swapped.response.status_code == 502, swapped.response.text
    between = swapped.after
    assert between["swapping"] is True
    assert (between["rom_id"], between["game_id"], between["lane"]) == (
        None,
        None,
        None,
    )
    assert between["restored_save_id"] is None
    with _streaming(_station(rom, other)):
        [container] = containers_for_platform(rom.platform_slug)
    with patch(
        "islands.streaming.sessions.lifecycle.streaming_queue.enqueue"
    ) as enqueue:
        asyncio.run(
            lifecycle.start_exit_save_pull(
                container, cast(StreamingSession, between), settled=True
            )
        )
    enqueue.assert_not_called()
    assert _lane(lane_a.id).current_snapshot_id == a_current


def test_a_swap_in_whose_lane_save_did_not_hydrate_records_the_unfiled_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    _first_on_default(admin_user, rom, b"a1")
    other = _rom_on_another_platform()
    _first_on_default(admin_user, other, b"b1")
    # The claim's upload lands; the swap-in's does not.
    upload = MagicMock(side_effect=["/config/first.zip", None])

    swapped = _swap(admin_user, rom, other, upload=upload)

    assert swapped.response.status_code == 200, swapped.response.text
    assert swapped.after["rom_id"] == other.id
    _assert_exit_moves_no_lane(admin_user, other, swapped.after, _exit_zip(b"b2"))


@pytest.mark.parametrize(
    "fallback_upload, stamped",
    [
        pytest.param("/config/native.zip", True, id="archive restored"),
        pytest.param(None, False, id="archive upload failed"),
    ],
)
def test_a_refused_default_boots_the_newest_archive_and_files_where_it_came_from(
    rom: Rom,
    admin_user: User,
    game_file: RomFile,
    fallback_upload: str | None,
    stamped: bool,
):
    """The fallback decides the lane again: the newest archive's own lane, or
    none when the game boots blank."""
    lane, held = _first_on_default(admin_user, rom, b"s1")
    container = _webstation(rom)
    launching = MagicMock(side_effect=[ImportRefusedError([], 0), {"url": "/room/x"}])
    # What the refused import of the lane's current would have recorded.
    picked = launch.Restored("/config/import.zip", None, None, False, _on(lane))

    with patch(
        "islands.streaming.containers.webstation.upload_archive",
        return_value=fallback_upload,
    ):
        result, restored = asyncio.run(
            launch.launch_with_fallback(
                container, admin_user.id, rom, picked, True, launching
            )
        )

    assert result == {"url": "/room/x"}
    assert launching.call_args_list[-1].args == (fallback_upload,)
    if stamped:
        assert restored.lane == lanes.LaneRef(lane.id, None, lane.current_snapshot_id)
        assert restored.save_id == held.id
    else:
        assert restored.lane == lanes.UNFILED
        assert restored.save_id is None


def test_a_swap_in_whose_default_import_is_refused_files_where_the_archive_came_from(
    rom: Rom, admin_user: User, game_file: RomFile
):
    _first_on_default(admin_user, rom, b"a1")
    other = _rom_on_another_platform()
    # Older than the device's save, so the import is what boots first.
    _archive(other, admin_user, b"native")
    lane_b = _device_current(admin_user, other)
    refusing = MagicMock(
        side_effect=[ImportRefusedError([], 0), {"game_id": "r1-g1", "url": "/room/x"}]
    )
    upload = MagicMock(
        side_effect=["/config/first.zip", "/config/import.zip", "/config/native.zip"]
    )

    with _imports_srm():
        swapped = _swap(admin_user, rom, other, upload=upload, swap_in=refusing)

    assert swapped.response.status_code == 200, swapped.response.text
    assert refusing.call_count == 2
    assert lanes.lane_ref_of(swapped.after["lane"]) == lanes.LaneRef(
        lane_b.id, None, lane_b.current_snapshot_id
    )


def test_a_swap_in_on_an_archive_resume_picker_imports_state_over_restored_lane(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """Swapping to a game whose winning lane current is a restored older
    snapshot must import even the newest state into that archive."""
    _first_on_default(admin_user, rom, _exit_zip(b"a1"), emulator="rpcs3")
    other = _rom_on_another_platform()
    lane_b, b1_save = _first_on_default(
        admin_user, other, _exit_zip(b"b1"), emulator="rpcs3"
    )
    b1 = lane_b.current_snapshot_id
    assert b1 is not None
    assert _file(
        admin_user,
        other,
        _archive(other, admin_user, _exit_zip(b"b2"), emulator="rpcs3"),
        _on(lane_b),
        emulator="rpcs3",
    )
    _restore(admin_user, other, lane_b.id, b1, emulator="rpcs3")
    state_id = _rpcs3_state(admin_user, other)

    with _imports_states():
        swapped = _swap(admin_user, rom, other, emulator="rpcs3", state_id=state_id)

    assert swapped.response.status_code == 200, swapped.response.text
    assert swapped.response.json()["resume"] is True
    uploaded = _uploaded(swapped.upload)
    assert uploaded["data/save00"] == b"b1"
    assert any(name.startswith(".import/state/") for name in uploaded)
    assert lanes.lane_ref_of(swapped.after["lane"]) == _on(_lane(lane_b.id))
    assert swapped.after["restored_save_id"] == b1_save.id


def test_a_swap_in_on_an_archive_resume_picker_refreshes_resume_plan_after_save_pull(
    rom: Rom, admin_user: User, game_file: RomFile
):
    """When an in-flight pull for the swapped-in game files a newer unfiled
    archive while its winning lane stays on an older one, the post-barrier
    resume plan imports the newest state into the lane's archive."""
    _first_on_default(admin_user, rom, _exit_zip(b"a1"), emulator="rpcs3")
    other = _rom_on_another_platform()
    lane_b, b1_save = _first_on_default(
        admin_user, other, _exit_zip(b"b1"), emulator="rpcs3"
    )
    state_id = _rpcs3_state(admin_user, other)

    async def _finish_unfiled_pull(_user_id: int, rom_id: int) -> bool:
        if rom_id == other.id:
            _archive(
                other,
                admin_user,
                _exit_zip(b"b-newer-unfiled"),
                emulator="rpcs3",
                updated_at=b1_save.updated_at + timedelta(seconds=10),
            )
        return True

    with (
        _imports_states(),
        patch(
            "islands.streaming.sync.saves.wait_for_save_pull",
            side_effect=_finish_unfiled_pull,
        ),
    ):
        swapped = _swap(admin_user, rom, other, emulator="rpcs3", state_id=state_id)

    assert swapped.response.status_code == 200, swapped.response.text
    assert swapped.response.json()["resume"] is True
    uploaded = _uploaded(swapped.upload)
    assert uploaded["data/save00"] == b"b1"
    assert any(name.startswith(".import/state/") for name in uploaded)
    assert lanes.lane_ref_of(swapped.after["lane"]) == _on(_lane(lane_b.id))
