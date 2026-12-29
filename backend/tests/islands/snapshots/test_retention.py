from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import update
from tests.islands.snapshots.pushes import (
    SRAM,
    STATE_A,
    STATE_B,
    first_push,
    md5,
    part,
    push,
    push_save,
    save_entry,
    stored_files,
)

from handler.database import db_rom_handler, db_user_handler
from handler.database.base_handler import sync_session
from islands.snapshots import retention
from islands.snapshots.content.manifest import Manifest
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.write import (
    SAVE_PART,
    WriteResult,
    state_part,
    write_snapshot,
)
from models.assets import Save, State
from models.rom import Rom, RomFile
from models.snapshot import Snapshot, SnapshotKind
from models.user import User
from utils.datetime import to_utc

KEEP = 2


@pytest.fixture(autouse=True)
def _small_retention(monkeypatch):
    monkeypatch.setattr(retention, "SNAPSHOT_RETENTION", KEEP)


def alive(*results: WriteResult) -> list[bool]:
    return [
        db_snapshot_handler.get_snapshot(r.snapshot.id) is not None for r in results
    ]


async def five_pushes(user: User, rom: Rom, rom_file: RomFile) -> list[WriteResult]:
    results = [await first_push(user, rom, rom_file)]
    for n in range(4):
        results.append(
            await push_save(user, rom, rom_file, results[-1], f"save {n}".encode())
        )
    return results


async def test_a_push_keeps_the_channels_newest_snapshots(
    admin_user: User, rom: Rom, hashed_file: RomFile
):
    results = await five_pushes(admin_user, rom, hashed_file)

    assert alive(*results) == [False, False, False, True, True]


async def test_a_pinned_snapshot_stays_and_is_not_counted(
    admin_user: User, rom: Rom, hashed_file: RomFile
):
    first = await first_push(admin_user, rom, hashed_file)
    db_snapshot_handler.set_pin(first.snapshot.id, admin_user.id, True)
    results = [first]
    for n in range(4):
        results.append(
            await push_save(admin_user, rom, hashed_file, results[-1], f"s{n}".encode())
        )

    assert alive(*results) == [True, False, False, True, True]


async def test_another_users_pin_keeps_a_snapshot_too(
    admin_user: User, editor_user: User, rom: Rom, hashed_file: RomFile
):
    first = await first_push(admin_user, rom, hashed_file)
    db_snapshot_handler.set_pin(first.snapshot.id, editor_user.id, True)
    results = [first]
    for n in range(4):
        results.append(
            await push_save(admin_user, rom, hashed_file, results[-1], f"s{n}".encode())
        )

    assert alive(*results) == [True, False, False, True, True]


async def test_deleting_a_channel_archives_only_what_its_owner_pinned(
    admin_user: User, editor_user: User, rom: Rom, hashed_file: RomFile
):
    results = [await first_push(admin_user, rom, hashed_file)]
    db_snapshot_handler.set_pin(results[0].snapshot.id, admin_user.id, True)
    results.append(
        await push_save(admin_user, rom, hashed_file, results[-1], b"second")
    )
    db_snapshot_handler.set_pin(results[1].snapshot.id, editor_user.id, True)
    for n in range(3):
        results.append(
            await push_save(admin_user, rom, hashed_file, results[-1], f"s{n}".encode())
        )
    channel_id = results[0].snapshot.channel_id
    assert channel_id is not None
    assert alive(*results) == [True, True, False, True, True]

    await retention.discard_content(db_snapshot_handler.delete_channel(channel_id))

    assert alive(*results) == [True, False, False, False, True]


async def test_pruning_removes_the_files_only_pruned_snapshots_held(
    admin_user: User, rom: Rom, hashed_file: RomFile, _assets_dir: Path
):
    results = await five_pushes(admin_user, rom, hashed_file)

    # The three oldest saves went; the state rides along in every kept bank.
    kept = {r.snapshot.save_id for r in results[-KEEP:]}
    with sync_session() as session:
        assert {save.id for save in session.query(Save)} == kept
        assert session.query(State).count() == 1
    # Two saves and one state on disk.
    assert len(stored_files(_assets_dir)) == 3


async def test_a_row_a_private_channel_still_holds_turns_private_once_pruned(
    admin_user: User, rom: Rom, hashed_file: RomFile
):
    shared = await first_push(admin_user, rom, hashed_file)
    shared_id = shared.snapshot.channel_id
    assert shared_id is not None
    db_snapshot_handler.update_channel(shared_id, {"is_public": True})
    db_snapshot_handler.sync_content_visibility(
        *db_snapshot_handler.get_content_ids(shared_id)
    )
    await write_snapshot(
        push(
            admin_user,
            rom,
            hashed_file,
            Manifest(save=save_entry()),
            expected=None,
            label="Private run",
            parts={SAVE_PART: part(SRAM)},
        )
    )

    results = [shared]
    for n in range(KEEP + 1):
        results.append(
            await push_save(admin_user, rom, hashed_file, results[-1], f"s{n}".encode())
        )

    assert alive(shared) == [False]
    with sync_session() as session:
        assert session.get_one(Save, shared.snapshot.save_id).is_public is False


async def test_pruning_keeps_the_dates_of_rows_a_kept_snapshot_holds(
    admin_user: User, rom: Rom, hashed_file: RomFile
):
    first = await first_push(admin_user, rom, hashed_file)
    held = await write_snapshot(
        push(
            admin_user,
            rom,
            hashed_file,
            Manifest(states={"snes9x": {"auto": md5(STATE_A), "1": md5(STATE_B)}}),
            expected=first.snapshot.id,
            channel_id=first.snapshot.channel_id,
            parts={state_part("snes9x", "1"): part(STATE_B, "game.state1")},
        )
    )
    save_id = first.snapshot.save_id
    state_id = first.snapshot.states[0].state_id
    stamp = datetime(2020, 1, 1, tzinfo=timezone.utc)
    with sync_session.begin() as session:
        session.execute(update(Save).where(Save.id == save_id).values(updated_at=stamp))
        session.execute(
            update(State).where(State.id == state_id).values(updated_at=stamp)
        )

    later = await push_save(admin_user, rom, hashed_file, held, b"later")

    assert alive(first, held, later) == [False, True, True]
    assert held.snapshot.save_id == save_id
    with sync_session() as session:
        assert to_utc(session.get_one(Save, save_id).updated_at) == stamp
        assert to_utc(session.get_one(State, state_id).updated_at) == stamp


async def test_a_legacy_save_in_the_channel_survives_pruning(
    admin_user: User, rom: Rom, hashed_file: RomFile, save: Save
):
    results = await five_pushes(admin_user, rom, hashed_file)
    with sync_session.begin() as session:
        session.get_one(Save, save.id).channel_id = results[0].snapshot.channel_id

    await push_save(admin_user, rom, hashed_file, results[-1], b"one more")

    with sync_session() as session:
        assert session.get(Save, save.id) is not None


async def test_pruning_an_adopted_slot_upload_records_the_slots_loss(
    admin_user: User, rom: Rom, hashed_file: RomFile
):
    from handler.database import db_deleted_asset_handler

    first = await first_push(admin_user, rom, hashed_file)
    with sync_session.begin() as session:
        adopted = session.get_one(Save, first.snapshot.save_id)
        adopted.slot = "autosave"
        adopted_hash = adopted.content_hash
    results = [first]
    for n in range(3):
        results.append(
            await push_save(admin_user, rom, hashed_file, results[-1], f"a{n}".encode())
        )

    lost = db_deleted_asset_handler.removal_times(admin_user.id, rom.id, "autosave")

    assert alive(first) == [False]
    assert adopted_hash in lost


async def test_a_detached_channel_keeps_everything(
    admin_user: User, rom: Rom, hashed_file: RomFile
):
    first = await first_push(admin_user, rom, hashed_file)
    channel_id = first.snapshot.channel_id
    assert channel_id is not None
    results = [first]
    for n in range(3):
        results.append(
            await push_save(admin_user, rom, hashed_file, results[-1], f"d{n}".encode())
        )
    survivors = [r for r, ok in zip(results, alive(*results), strict=True) if ok]
    db_rom_handler.delete_rom(rom.id)

    released = db_snapshot_handler.prune_channel(
        channel_id, keep=1, author_id=admin_user.id
    )

    assert released.saves == [] and released.states == []
    assert all(alive(*survivors))


async def test_only_expired_branches_are_pruned(
    admin_user: User, rom: Rom, hashed_file: RomFile
):
    first = await first_push(admin_user, rom, hashed_file)
    await push_save(admin_user, rom, hashed_file, first, b"current")
    old_branch = await push_save(admin_user, rom, hashed_file, first, b"stale")
    assert old_branch.snapshot.kind == SnapshotKind.BRANCH
    with sync_session.begin() as session:
        session.execute(
            update(Snapshot)
            .where(Snapshot.id == old_branch.snapshot.id)
            .values(
                created_at=datetime.now(timezone.utc)
                - retention.BRANCH_LIFETIME
                - timedelta(days=1)
            )
        )
    new_branch = await push_save(admin_user, rom, hashed_file, first, b"fresh")

    removed = await retention.prune_branches()

    assert removed == 1
    assert alive(old_branch, new_branch) == [False, True]


async def test_the_branch_lifetime_setting_moves_the_cutoff(
    admin_user: User, rom: Rom, hashed_file: RomFile, monkeypatch
):
    first = await first_push(admin_user, rom, hashed_file)
    await push_save(admin_user, rom, hashed_file, first, b"current")
    branch = await push_save(admin_user, rom, hashed_file, first, b"stale")
    with sync_session.begin() as session:
        session.execute(
            update(Snapshot)
            .where(Snapshot.id == branch.snapshot.id)
            .values(created_at=datetime.now(timezone.utc) - timedelta(days=3))
        )

    monkeypatch.setattr(retention, "BRANCH_LIFETIME", timedelta(days=7))
    await retention.prune_branches()
    kept = alive(branch)
    monkeypatch.setattr(retention, "BRANCH_LIFETIME", timedelta(days=2))
    await retention.prune_branches()

    assert kept == [True]
    assert alive(branch) == [False]


def _unhashed_file(rom: Rom) -> RomFile:
    return db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="game.sfc",
            file_path=rom.fs_path,
            file_size_bytes=1024,
        )
    )


@pytest.mark.parametrize("hashed", [True, False])
async def test_deleting_a_detached_channel_keeps_nothing(
    admin_user: User, rom: Rom, hashed_file: RomFile, _assets_dir: Path, hashed: bool
):
    rom_file = hashed_file if hashed else _unhashed_file(rom)
    results = await five_pushes(admin_user, rom, rom_file)
    channel_id = results[0].snapshot.channel_id
    assert channel_id is not None
    db_snapshot_handler.set_pin(results[-2].snapshot.id, admin_user.id, True)
    db_rom_handler.delete_rom(rom.id)

    await retention.discard_content(db_snapshot_handler.delete_channel(channel_id))

    with sync_session() as session:
        assert session.query(Snapshot).count() == 0
        assert session.query(Save).count() == 0
    assert stored_files(_assets_dir) == []


@pytest.mark.parametrize("hashed", [True, False])
async def test_pruning_drops_only_archival_saves_no_scan_can_find(
    admin_user: User, rom: Rom, hashed_file: RomFile, hashed: bool
):
    rom_file = hashed_file if hashed else _unhashed_file(rom)
    result = await first_push(admin_user, rom, rom_file)
    channel_id = result.snapshot.channel_id
    assert channel_id is not None
    await retention.discard_content(db_snapshot_handler.delete_channel(channel_id))
    db_rom_handler.delete_rom(rom.id)

    await retention.prune_unreachable()

    assert alive(result) == [hashed]


async def test_deleting_a_channel_keeps_its_current_and_frees_its_legacy_saves(
    admin_user: User, rom: Rom, hashed_file: RomFile, save: Save
):
    results = await five_pushes(admin_user, rom, hashed_file)
    channel_id = results[0].snapshot.channel_id
    assert channel_id is not None
    with sync_session.begin() as session:
        session.get_one(Save, save.id).channel_id = channel_id

    await retention.discard_content(db_snapshot_handler.delete_channel(channel_id))

    current = db_snapshot_handler.get_snapshot(results[-1].snapshot.id)
    assert current is not None and current.kind == SnapshotKind.ARCHIVAL
    with sync_session() as session:
        remaining = {row.id: row.channel_id for row in session.query(Save)}
    assert remaining == {results[-1].snapshot.save_id: None, save.id: None}


async def test_a_push_prunes_only_its_authors_own_snapshots(
    admin_user: User, editor_user: User, rom: Rom, hashed_file: RomFile
):
    owners = [await first_push(admin_user, rom, hashed_file)]
    owners.append(await push_save(admin_user, rom, hashed_file, owners[0], b"owner"))
    channel_id = owners[0].snapshot.channel_id
    assert channel_id is not None
    db_snapshot_handler.update_channel(channel_id, {"is_public": True})

    guests = [await push_save(editor_user, rom, hashed_file, owners[-1], b"guest")]
    for n in range(4):
        guests.append(
            await push_save(
                editor_user, rom, hashed_file, guests[-1], f"guest {n}".encode()
            )
        )

    assert alive(*owners) == [True, True]
    assert alive(*guests) == [False, False, False, True, True]

    newest = await push_save(admin_user, rom, hashed_file, guests[-1], b"owner again")

    assert alive(*owners, newest) == [False, True, True]
    assert alive(*guests[-2:]) == [True, True]


async def test_an_owners_push_prunes_a_deleted_users_snapshots_apart_from_its_own(
    admin_user: User, editor_user: User, rom: Rom, hashed_file: RomFile
):
    first = await first_push(admin_user, rom, hashed_file)
    channel_id = first.snapshot.channel_id
    assert channel_id is not None
    db_snapshot_handler.update_channel(channel_id, {"is_public": True})
    guests = [first]
    for n in range(2):
        guests.append(
            await push_save(
                editor_user, rom, hashed_file, guests[-1], f"guest {n}".encode()
            )
        )
    db_user_handler.delete_user(editor_user.id)

    await push_save(admin_user, rom, hashed_file, guests[-1], b"owner")

    assert alive(*guests) == [True, True, True]
