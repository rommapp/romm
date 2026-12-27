"""What a push-pull device syncs: its save locations, and how to reach them."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import ValidationError

from handler.database import db_platform_handler
from handler.sync.push_pull.config import SshSyncConfig
from handler.sync.push_pull.consoles import (
    ConsoleLocation,
    ConsoleProfile,
    ConsoleSyncConfig,
    is_console_address,
    profile_of,
)
from handler.sync.push_pull.ftp import FtpRemote
from handler.sync.push_pull.locations import SaveLocation
from handler.sync.push_pull.remote import DEVICE_SYNC_SECONDS, RemoteFs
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


def _console_target(device: Device, profile: ConsoleProfile) -> SyncTarget:
    address = device.ip_address
    if not address or not is_console_address(address):
        raise TargetInvalid(
            "The console's address is not on the local network or not in"
            " SYNC_CONSOLE_HOSTS"
        )
    try:
        config = ConsoleSyncConfig.of(profile, device.sync_config)
    except ValidationError as exc:
        raise TargetInvalid(f"Invalid {profile.title} settings: {exc}") from exc
    platform = db_platform_handler.get_platform_by_slug(profile.platform_slug)
    if platform is None:
        raise TargetInvalid(f"The library has no {profile.title} platform")

    async def connect() -> RemoteFs:
        return await FtpRemote.connect(
            address,
            config.ftp_port,
            deadline=time.monotonic() + DEVICE_SYNC_SECONDS,
        )

    return SyncTarget(
        locations=[
            ConsoleLocation(
                platform=platform,
                path=profile.savedata_path(config.user_id),
                profile=profile,
            )
        ],
        connect=connect,
        lock_key=f"ftp:{address}:{config.ftp_port}:{config.user_id}",
    )


def resolve_target(device: Device) -> SyncTarget:
    """What `device` syncs: a console's saves over FTP, or SSH save directories.

    Raises:
        TargetInvalid: Its settings are missing or name nothing to sync.
    """
    if profile := profile_of(device):
        return _console_target(device, profile)
    return _ssh_target(device)
