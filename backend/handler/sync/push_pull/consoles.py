"""The consoles push-pull syncs over FTP, and the settings a console device holds."""

from __future__ import annotations

import asyncio

# Consoles serve their files over plain FTP only, and only on the LAN.
import ftplib  # nosec B402
import ipaddress
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from io import BytesIO
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import BaseModel, Field, ValidationError, ValidationInfo, model_validator

from config import SYNC_CONSOLE_HOSTS
from handler.database import db_save_handler
from handler.sync.push_pull.config import SaveUnit
from handler.sync.push_pull.ftp import (
    PROBE_DEADLINE_SECONDS,
    PROBE_TIMEOUT_SECONDS,
    FtpRemote,
    is_reachable,
)
from handler.sync.push_pull.locations import RomIndex, SaveLocation
from handler.sync.push_pull.remote import (
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteFs,
    RemoteNotFound,
    RemoteUnreachable,
)
from handler.sync.retroarch.psp import parse_sfo
from logger.logger import log
from models.device import Device
from models.rom import Rom
from utils.platform_slugs import UniversalPlatformSlug as UPS
from utils.ssrf import is_lan_ip

IPNetwork: TypeAlias = ipaddress.IPv4Network | ipaddress.IPv6Network

TITLE_ID_PATTERN = re.compile(r"^[A-Z]{4}\d{5}")
_PARAM_SFO_MAX_BYTES = 64 * 1024
_SFO_READ_ERRORS = (RemoteFileTooLarge, RemoteNotFound, ValueError, OSError, EOFError)
# A profile's display name is only a few bytes of UTF-8.
_USER_NAME_MAX_BYTES = 256
# Real consoles hold a handful of profiles; the cap bounds a hostile server's listing.
_MAX_USERS = 32
# What ftplib raises, including the TimeoutError a deadline raises (an OSError).
_FTP_ERRORS = (ftplib.Error, OSError, EOFError)
_USER_NAME_READ_ERRORS = (
    RemoteFileTooLarge,
    RemoteNotFound,
    RemoteUnreachable,
    *_FTP_ERRORS,
)

ConsoleClient = Literal["ps3", "ps4"]


def title_id_of(name: str) -> str | None:
    """The title id a save folder name starts with."""
    match = TITLE_ID_PATTERN.match(name)
    return match.group(0) if match else None


@dataclass(frozen=True)
class ConsoleProfile:
    """Where a kind of console keeps its saves, and what one looks like."""

    client: ConsoleClient
    platform_slug: UPS
    title: str
    default_ftp_port: int
    home_root: str
    user_pattern: re.Pattern[str]
    # The file in a profile's folder that holds the profile's display name.
    user_name_file: str
    save_folder_pattern: re.Pattern[str]
    folder_max_bytes: int
    # Whether the file names in a folder make up one whole save.
    is_save: Callable[[set[str]], bool]
    # The PARAM.SFO naming the game of a save folder, given its path and file names.
    title_sfo_path: Callable[[str, set[str]], str | None]

    def savedata_path(self, user_id: str) -> str:
        return f"{self.home_root}/{user_id}/savedata"

    async def users(self, remote: RemoteFs) -> list[ConsoleUser]:
        """List the console's user profiles, each with its display name if readable."""
        try:
            homes = await remote.list(self.home_root)
        except RemoteNotFound:
            return []
        ids = sorted(
            e.name for e in homes if e.is_dir and self.user_pattern.fullmatch(e.name)
        )[:_MAX_USERS]
        return [ConsoleUser(id=i, name=await self._user_name(remote, i)) for i in ids]

    async def _user_name(self, remote: RemoteFs, user_id: str) -> str | None:
        buffer = BytesIO()
        try:
            await remote.download(
                f"{self.home_root}/{user_id}/{self.user_name_file}",
                buffer.write,
                _USER_NAME_MAX_BYTES,
            )
        except _USER_NAME_READ_ERRORS:
            return None
        name = buffer.getvalue().decode("utf-8", errors="replace")
        return name.strip("\x00 \r\n") or None


@dataclass(frozen=True)
class ConsoleUser:
    id: str
    name: str | None


@dataclass(frozen=True)
class ConsoleProbe:
    """What a connection test found at a console's address."""

    reachable: bool
    is_ftp: bool
    users: list[ConsoleUser]


def _ps4_is_save(names: set[str]) -> bool:
    """Whether the files are encrypted save images, each with its sealed key."""
    images = {n.removeprefix("sdimg_") for n in names if n.startswith("sdimg_")}
    keys = {n.removesuffix(".bin") for n in names if n.endswith(".bin")}
    return bool(images) and images == keys and len(names) == 2 * len(images)


def _ps4_title_sfo_path(folder_path: str, names: set[str]) -> str | None:
    # Saves are encrypted, so the title comes from the installed game's metadata.
    title_id = title_id_of(folder_path.rsplit("/", 1)[-1])
    return f"/system_data/priv/appmeta/{title_id}/param.sfo" if title_id else None


PS3 = ConsoleProfile(
    client="ps3",
    platform_slug=UPS.PS3,
    title="PlayStation 3",
    default_ftp_port=21,
    home_root="/dev_hdd0/home",
    user_pattern=re.compile(r"^\d{8}$"),
    user_name_file="localusername",
    # A title id and at most 22 more characters (31 in all).
    save_folder_pattern=re.compile(r"^[A-Z]{4}\d{5}[A-Z0-9_\-]{0,22}$"),
    folder_max_bytes=256 * 1024 * 1024,
    is_save=lambda names: "PARAM.SFO" in names,
    title_sfo_path=lambda path, names: (
        f"{path}/PARAM.SFO" if "PARAM.SFO" in names else None
    ),
)

PS4 = ConsoleProfile(
    client="ps4",
    platform_slug=UPS.PS4,
    title="PlayStation 4",
    default_ftp_port=2121,
    home_root="/user/home",
    user_pattern=re.compile(r"^[0-9a-f]{8}$"),
    user_name_file="username.dat",
    # One folder holds all of a title's saves.
    save_folder_pattern=re.compile(r"^[A-Z]{4}\d{5}$"),
    folder_max_bytes=2 * 1024 * 1024 * 1024,
    is_save=_ps4_is_save,
    title_sfo_path=_ps4_title_sfo_path,
)

CONSOLE_PROFILES: dict[str, ConsoleProfile] = {p.client: p for p in (PS3, PS4)}


def profile_of_client(client: str | None) -> ConsoleProfile | None:
    return CONSOLE_PROFILES.get(client) if client else None


def profile_of(device: Device) -> ConsoleProfile | None:
    return profile_of_client(device.client)


@dataclass(kw_only=True)
class ConsoleLocation(SaveLocation):
    """A console user's ``savedata/``, whose signed saves only go back to the console that filed them."""

    profile: ConsoleProfile
    unit: SaveUnit = field(default="folder", init=False)
    portable: bool = field(default=False, init=False)
    emulator: str | None = field(default=None, init=False)
    max_bytes: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.emulator = self.profile.client
        self.max_bytes = self.profile.folder_max_bytes

    def holds(self, entry: RemoteEntry) -> bool:
        return super().holds(entry) and bool(
            self.profile.save_folder_pattern.match(entry.name)
        )

    def is_complete(self, names: set[str]) -> bool:
        return self.profile.is_save(names)

    async def match_rom(
        self, remote: RemoteFs, name: str, names: set[str], roms: RomIndex
    ) -> Rom | None:
        return roms.by_title_id(title_id_of(name)) or roms.by_title(
            await self.save_title(remote, self.unit_path(name), names)
        )

    async def save_title(
        self, remote: RemoteFs, folder_path: str, names: set[str]
    ) -> str | None:
        """The game title a save folder names, for saves under a title id no ROM has."""
        path = self.profile.title_sfo_path(folder_path, names)
        if not path:
            return None
        buffer = BytesIO()
        try:
            await remote.download(path, buffer.write, _PARAM_SFO_MAX_BYTES)
            value = parse_sfo(buffer.getvalue()).get("TITLE")
        except _SFO_READ_ERRORS:
            return None
        return value if isinstance(value, str) else None


def _networks(entries: list[str]) -> tuple[IPNetwork, ...]:
    networks = []
    for entry in entries:
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            log.warning(f"Ignoring {entry!r} in SYNC_CONSOLE_HOSTS: not an IP or CIDR")
    return tuple(networks)


# Device owners pick a console's address, so the admin's list is the allowlist.
CONSOLE_NETWORKS = _networks(SYNC_CONSOLE_HOSTS)


def is_console_address(address: str | None) -> bool:
    """Whether a console address is on the local network and in SYNC_CONSOLE_HOSTS."""
    try:
        ip = ipaddress.ip_address(address) if address else None
    except ValueError:
        return False
    return (
        ip is not None
        and is_lan_ip(ip)
        and any(ip.version == net.version and ip in net for net in CONSOLE_NETWORKS)
    )


class ConsoleSyncConfig(BaseModel):
    """What `Device.sync_config` holds for a console; its address is `Device.ip_address`."""

    ftp_port: Annotated[int, Field(ge=1, le=65535)]
    user_id: Annotated[str, Field(pattern=r"^[0-9A-Za-z]{1,16}$")]

    @classmethod
    def of(
        cls, profile: ConsoleProfile, sync_config: dict[str, Any] | None
    ) -> ConsoleSyncConfig:
        return cls.model_validate(
            {"ftp_port": profile.default_ftp_port, **(sync_config or {})},
            context={"profile": profile},
        )

    @model_validator(mode="after")
    def _user_of_the_console(self, info: ValidationInfo) -> ConsoleSyncConfig:
        profile = (info.context or {}).get("profile")
        if profile and not profile.user_pattern.fullmatch(self.user_id):
            raise ValueError(f"{self.user_id} is not a {profile.title} user profile")
        return self


def console_sync_config(
    profile: ConsoleProfile, ip_address: str | None, sync_config: dict[str, Any] | None
) -> dict[str, Any]:
    """A console's `sync_config` as stored, checked along with its address.

    Raises:
        ValueError: The address is not on the local network, or the settings
            are not valid for the console.
    """
    if not is_console_address(ip_address):
        raise ValueError(
            "The console's IP address must be on the local network and in the"
            " server's SYNC_CONSOLE_HOSTS"
        )
    try:
        return ConsoleSyncConfig.of(profile, sync_config).model_dump()
    except ValidationError as exc:
        messages = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or profile.client}: "
            f"{error['msg'].removeprefix('Value error, ')}"
            for error in exc.errors()
        )
        raise ValueError(f"Invalid {profile.title} settings ({messages})") from exc


def check_console_move(
    device: Device, client: str | None, sync_config: dict[str, Any] | None
) -> None:
    """Refuse to move a console that filed saves to a client or profile that can't load them.

    Raises:
        ValueError: The device is a console with synced saves, and the change
            gives it another client or user profile.
    """
    if not profile_of(device):
        return
    old_user = (device.sync_config or {}).get("user_id")
    new_user = (sync_config or {}).get("user_id")
    moved = client != device.client or new_user != old_user
    if moved and db_save_handler.device_has_saves(device.id):
        raise ValueError(
            "This console has synced saves for its user profile; add another"
            " device for a different console or profile"
        )


async def probe_console(profile: ConsoleProfile, host: str, port: int) -> ConsoleProbe:
    """Check that a console's FTP server answers, and list its user profiles."""
    if not await is_reachable(host, port):
        return ConsoleProbe(reachable=False, is_ftp=False, users=[])
    deadline = time.monotonic() + PROBE_DEADLINE_SECONDS
    try:
        remote = await asyncio.wait_for(
            FtpRemote.connect(host, port, PROBE_TIMEOUT_SECONDS, deadline),
            PROBE_DEADLINE_SECONDS,
        )
    except (RemoteUnreachable, TimeoutError):
        return ConsoleProbe(reachable=True, is_ftp=False, users=[])
    try:
        users = await asyncio.wait_for(
            profile.users(remote), max(deadline - time.monotonic(), 0)
        )
    except (RemoteFileTooLarge, RemoteUnreachable, *_FTP_ERRORS):
        users = []
    finally:
        await remote.close()
    return ConsoleProbe(reachable=True, is_ftp=True, users=users)
