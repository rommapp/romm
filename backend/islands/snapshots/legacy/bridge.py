"""Keeps legacy slot uploads and snapshot pushes on one line per channel."""

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_save_handler,
    db_screenshot_handler,
)
from handler.filesystem import fs_asset_handler
from handler.filesystem.assets_handler import save_shape_of
from islands.snapshots.content.hashing import identity_hash_of_file
from islands.snapshots.content.manifest import Manifest, SaveEntry
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.legacy.slots import may_load
from islands.snapshots.write import (
    ChannelTarget,
    SnapshotWrite,
    SnapshotWriteError,
    write_snapshot,
)
from logger.logger import log
from models.assets import Save, SaveFormat
from models.rom import Rom
from models.user import User


async def hold_legacy_upload(
    save: Save, user: User, rom: Rom, device_id: str | None
) -> None:
    """Make a legacy slot upload its channel's current, carrying the states forward.
    A hardcore channel, a neutral current, or one `may_load` rules out stays legacy."""
    content_hash = save.content_hash
    if save.channel_id is None or not content_hash:
        return
    channel = db_snapshot_handler.get_channel(save.channel_id)
    if channel is None or channel.current_snapshot_id is None or channel.is_hardcore:
        return
    current = db_snapshot_handler.get_snapshot(channel.current_snapshot_id)
    if current is None:
        return
    held = db_snapshot_handler.get_stored_content(current).save
    if held is not None and (
        held.format == SaveFormat.NEUTRAL
        or not may_load(held, [save.emulator], [save.core])
    ):
        return
    rom_file = None
    if not rom.never_has_file:
        rom_file = db_snapshot_handler.get_channel_file(channel)
        if rom_file is None:
            return

    path = fs_asset_handler.validate_path(save.full_path)
    save = db_save_handler.update_save(
        save.id,
        {
            "shape": save_shape_of(path),
            "format": SaveFormat.NATIVE,
            "identity_hash": await identity_hash_of_file(
                path,
                platform_slug=rom.platform_slug,
                features=rom_file.sigil_features if rom_file else None,
                physical=rom.never_has_file,
            ),
        },
        touch=False,
    )
    # Legacy uploads match their screenshot by file name; snapshots look it up by row.
    shot = save.screenshot
    if shot is not None and shot.save_id is None and shot.state_id is None:
        db_screenshot_handler.update_screenshot(shot.id, {"save_id": save.id})
    try:
        # route-errors: ignore, the write only reuses files already stored under valid names.
        await write_snapshot(
            SnapshotWrite(
                author=user,
                rom=rom,
                rom_file=rom_file,
                visibility=UNRESTRICTED,
                manifest=Manifest(
                    save=SaveEntry(
                        hash=content_hash,
                        shape=save.shape,
                        format=SaveFormat.NATIVE,
                    ),
                    emulator=save.emulator,
                ),
                channel=ChannelTarget(expected_current_id=current.id, id=channel.id),
                device_id=device_id,
                adopt_save=save,
            )
        )
    except SnapshotWriteError as exc:
        log.warning(f"Kept legacy save {save.id} out of channel {channel.id}: {exc}")
