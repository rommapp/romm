import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.factories import make_rom, make_rom_file
from tests.islands.snapshots.pushes import SRAM, first_push, part, push, save_entry

from handler.database import db_rom_handler
from handler.database.base_handler import sync_session
from handler.database.roms_handler import ScannedRom
from islands.snapshots.content.file_key import FileKey
from islands.snapshots.content.manifest import Manifest
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.queries import link_channels_to_keys, link_channels_to_new_roms
from islands.snapshots.write import SAVE_PART, write_snapshot
from models.assets import Save, State
from models.channel import Channel
from models.platform import Platform
from models.rom import Rom, RomFile
from models.snapshot import Snapshot
from models.user import User


def scanned(rom_file: RomFile, sha1: str | None) -> RomFile:
    return RomFile(
        file_name=rom_file.file_name,
        file_path=rom_file.file_path,
        file_size_bytes=rom_file.file_size_bytes,
        sha1_hash=sha1,
    )


async def test_a_rescanned_file_reattaches_its_detached_channel(
    admin_user: User, rom: Rom, hashed_file: RomFile, platform: Platform
):
    result = await first_push(admin_user, rom, hashed_file)
    channel_id = result.snapshot.channel_id
    assert channel_id is not None
    db_rom_handler.delete_rom(rom.id)
    returned = make_rom(platform, "test_rom_again", slug="test_rom_again")

    db_rom_handler.sync_rom_files(
        returned.id, [scanned(hashed_file, hashed_file.sha1_hash)]
    )

    channel = db_snapshot_handler.get_channel(channel_id)
    snapshot = db_snapshot_handler.get_snapshot(result.snapshot.id)
    with sync_session() as session:
        save = session.get_one(Save, result.snapshot.save_id)
    assert channel is not None and channel.rom_id == returned.id
    assert snapshot is not None and snapshot.rom_id == returned.id
    assert save.rom_id == returned.id


async def test_a_reattached_channel_brings_back_a_save_it_shares_with_a_deleted_one(
    admin_user: User, rom: Rom, hashed_file: RomFile, platform: Platform
):
    first = await first_push(admin_user, rom, hashed_file)
    sharing = await write_snapshot(
        push(
            admin_user,
            rom,
            hashed_file,
            Manifest(save=save_entry()),
            expected=None,
            label="Second run",
            parts={SAVE_PART: part(SRAM)},
        )
    )
    assert sharing.snapshot.save_id == first.snapshot.save_id
    assert first.snapshot.channel_id is not None
    db_rom_handler.delete_rom(rom.id)
    db_snapshot_handler.delete_channel(first.snapshot.channel_id)
    returned = make_rom(platform, "test_rom_again", slug="test_rom_again")

    db_rom_handler.sync_rom_files(
        returned.id, [scanned(hashed_file, hashed_file.sha1_hash)]
    )

    with sync_session() as session:
        save = session.get_one(Save, sharing.snapshot.save_id)
    assert save.channel_id is None
    assert save.rom_id == returned.id


async def test_a_rescanned_file_brings_back_an_archived_save_whose_game_was_removed(
    admin_user: User, rom: Rom, hashed_file: RomFile, platform: Platform
):
    result = await first_push(admin_user, rom, hashed_file)
    channel_id = result.snapshot.channel_id
    assert channel_id is not None
    db_snapshot_handler.delete_channel(channel_id)
    db_rom_handler.delete_rom(rom.id)
    returned = make_rom(platform, "test_rom_again", slug="test_rom_again")

    db_rom_handler.sync_rom_files(
        returned.id, [scanned(hashed_file, hashed_file.sha1_hash)]
    )

    snapshot = db_snapshot_handler.get_snapshot(result.snapshot.id)
    with sync_session() as session:
        save = session.get_one(Save, result.snapshot.save_id)
    assert snapshot is not None and snapshot.rom_id == returned.id
    assert snapshot.channel_id is None
    assert save.rom_id == returned.id


async def test_a_file_on_another_platform_leaves_the_channel_detached(
    admin_user: User,
    rom: Rom,
    hashed_file: RomFile,
    other_platform: Platform,
):
    result = await first_push(admin_user, rom, hashed_file)
    channel_id = result.snapshot.channel_id
    assert channel_id is not None
    db_rom_handler.delete_rom(rom.id)
    elsewhere = make_rom(other_platform, "same_bytes", slug="same_bytes")

    db_rom_handler.sync_rom_files(
        elsewhere.id, [scanned(hashed_file, hashed_file.sha1_hash)]
    )

    channel = db_snapshot_handler.get_channel(channel_id)
    assert channel is not None and channel.rom_id is None


async def test_hashing_a_file_rekeys_its_channels(
    admin_user: User, rom: Rom, rom_file: RomFile
):
    result = await first_push(admin_user, rom, rom_file)
    channel_id = result.snapshot.channel_id
    assert channel_id is not None
    before = db_snapshot_handler.get_channel(channel_id)
    assert before is not None and before.target_file_hash is None

    db_rom_handler.sync_rom_files(rom.id, [scanned(rom_file, "c" * 40)])

    after = db_snapshot_handler.get_channel(channel_id)
    assert after is not None and after.target_file_hash == "c" * 40


SHA1_A, SHA1_B = "a" * 40, "b" * 40


def linked_rows(session: Session) -> dict[str, list[tuple[object, ...]]]:
    """What linking can change, read inside the caller's transaction."""
    session.flush()
    session.expire_all()
    return {
        model.__tablename__: [
            tuple(row) for row in session.execute(select(*columns).order_by(model.id))
        ]
        for model, *columns in (
            (Channel, Channel.id, Channel.rom_id, Channel.target_file_hash),
            (Snapshot, Snapshot.id, Snapshot.rom_id, Snapshot.channel_id),
            (Save, Save.id, Save.rom_id, Save.channel_id),
            (State, State.id, State.rom_id, State.channel_id),
        )
    }


@pytest.mark.parametrize("detached", ["channel", "archival", "nothing"])
@pytest.mark.parametrize("pushed_hash", [SHA1_A, None], ids=["hashed", "unhashed"])
@pytest.mark.parametrize("same_platform", [True, False], ids=["here", "elsewhere"])
@pytest.mark.parametrize(
    "keys",
    [
        [FileKey(SHA1_A, "game.sfc", 1024)],
        [FileKey(None, "game.sfc", 1024)],
        [FileKey(SHA1_A, "renamed.sfc", 1024)],
        [FileKey(SHA1_B, "game.sfc", 1024)],
        [FileKey(SHA1_B, "GAME.sfc", 1024)],
        [FileKey(SHA1_B, "other.sfc", 1), FileKey(SHA1_A, "game.sfc", 1024)],
        [],
    ],
    ids=["same", "name", "hash", "other-hash", "other-case", "second", "no-files"],
)
async def test_new_roms_link_the_channels_a_file_sync_links(
    admin_user: User,
    platform: Platform,
    other_platform: Platform,
    detached: str,
    pushed_hash: str | None,
    same_platform: bool,
    keys: list[FileKey],
):
    if detached != "nothing":
        gone = make_rom(platform, "Gone")
        file = make_rom_file(
            gone,
            "game.sfc",
            file_path=gone.fs_path,
            file_size_bytes=1024,
            sha1_hash=pushed_hash,
        )
        result = await first_push(admin_user, gone, file)
        if detached == "archival":
            assert result.snapshot.channel_id is not None
            db_snapshot_handler.delete_channel(result.snapshot.channel_id)
        db_rom_handler.delete_rom(gone.id)
    target = platform if same_platform else other_platform
    first, second = make_rom(target, "First"), make_rom(target, "Second")
    unrelated = [FileKey("d" * 40, "unrelated.sfc", 7)]

    with sync_session() as session:
        before = linked_rows(session)
        link_channels_to_keys(session, first.id, target.id, unrelated)
        link_channels_to_keys(session, second.id, target.id, keys)
        one_by_one = linked_rows(session)
        session.rollback()
        assert linked_rows(session) == before

        link_channels_to_new_roms(
            session, target.id, {first.id: unrelated, second.id: keys}
        )
        assert linked_rows(session) == one_by_one
        session.rollback()

    if detached == "channel" and same_platform and pushed_hash and keys:
        reattached = any(
            FileKey(pushed_hash, "game.sfc", 1024).matches(k) for k in keys
        )
        assert (one_by_one != before) is reattached


async def test_a_new_rom_stored_by_a_scan_reattaches_its_channel(
    admin_user: User, rom: Rom, hashed_file: RomFile, platform: Platform
):
    result = await first_push(admin_user, rom, hashed_file)
    channel_id = result.snapshot.channel_id
    assert channel_id is not None
    db_rom_handler.delete_rom(rom.id)

    _, returned = db_rom_handler.add_scanned_roms(
        [
            ScannedRom(
                {"platform_id": platform.id, "fs_name": name, "fs_path": "roms"}, files
            )
            for name, files in (
                ("other.sfc", []),
                ("game.sfc", [scanned(hashed_file, hashed_file.sha1_hash)]),
            )
        ]
    )

    channel = db_snapshot_handler.get_channel(channel_id)
    assert channel is not None and channel.rom_id == returned.rom.id
