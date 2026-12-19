from tests.factories import make_save

from handler.database.base_handler import sync_session
from islands.snapshots.db import db_snapshot_handler
from models.channel import Channel
from models.rom import Rom
from models.snapshot import Snapshot, SnapshotKind
from models.user import User


def test_get_holding_channel_ids_names_only_the_channels_that_hold_the_saves(
    rom: Rom, admin_user: User
):
    held = make_save(rom, admin_user, "held.srm")
    archival = make_save(rom, admin_user, "archival.srm")
    unheld = make_save(rom, admin_user, "unheld.srm")
    channel = Channel(
        user_id=admin_user.id,
        rom_id=rom.id,
        platform_id=rom.platform_id,
        target_file_hash="e" * 40,
        target_file_name="game.sfc",
        target_file_size=1024,
        label="default",
    )
    with sync_session.begin() as session:
        session.add(channel)
        session.flush()
        channel_id = channel.id
        session.add_all(
            [
                Snapshot(
                    user_id=admin_user.id,
                    rom_id=rom.id,
                    channel_id=channel_id,
                    kind=SnapshotKind.CHANNEL,
                    digest="0" * 64,
                    save_id=held.id,
                ),
                Snapshot(
                    user_id=admin_user.id,
                    rom_id=rom.id,
                    kind=SnapshotKind.ARCHIVAL,
                    digest="1" * 64,
                    save_id=archival.id,
                ),
            ]
        )

    holding = db_snapshot_handler.get_holding_channel_ids

    assert holding([held.id, archival.id, unheld.id]) == {channel_id}
    assert holding([archival.id]) == set()
    assert holding([unheld.id]) == set()
    assert holding([]) == set()
