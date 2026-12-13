"""What a push-pull device syncs: its save locations, and how to reach them."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import ValidationError

from handler.database import db_platform_handler
from handler.sync.push_pull.config import SshSyncConfig
from handler.sync.push_pull.locations import SaveLocation
from handler.sync.push_pull.remote import RemoteFs
from handler.sync.push_pull.sftp import SftpRemote
from handler.sync.ssh_handler import get_ssh_sync_handler
from logger.formatter import highlight as hl
from logger.logger import log
from models.device import Device


class TargetInvalid(Exception):
    """The device's settings name nothing push-pull can sync."""


@dataclass
class SyncTarget:
    locations: list[SaveLocation]
    connect: Callable[[], Awaitable[RemoteFs]]
    # One per set of saves, so two devices pointing at it never sync it at once.
    lock_key: str


def _ssh_target(device: Device) -> SyncTarget:
    try:
        config = SshSyncConfig.model_validate(device.sync_config or {})
    except ValidationError as exc:
        raise TargetInvalid(f"Invalid push-pull settings: {exc}") from exc

    locations = []
    for directory in config.save_directories:
        platform = db_platform_handler.get_platform_by_fs_slug(directory.platform_slug)
        if platform is None:
            log.warning(
                f"Push-pull: device {device.id} names unknown platform "
                f"{hl(directory.platform_slug)}, skipping {directory.path}"
            )
            continue
        locations.append(
            SaveLocation(
                platform=platform,
                path=directory.path,
                unit=directory.unit,
                extension=directory.extension,
                emulator=directory.emulator,
            )
        )
    if not locations:
        raise TargetInvalid("No save directory names a platform in the library")

    async def connect() -> RemoteFs:
        conn = await get_ssh_sync_handler().connect(
            device.sync_config or {}, device_id=device.id
        )
        return await SftpRemote.open(conn)

    return SyncTarget(
        locations=locations,
        connect=connect,
        lock_key=f"ssh:{config.ssh_host}:{config.ssh_port}:{config.ssh_username}",
    )


def resolve_target(device: Device) -> SyncTarget:
    """What `device` syncs.

    Raises:
        TargetInvalid: Its settings are missing or name nothing to sync.
    """
    return _ssh_target(device)
