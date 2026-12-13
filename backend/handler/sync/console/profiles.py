"""The consoles RomM syncs saves with over FTP, and the settings a console device holds."""

from __future__ import annotations

# Consoles serve their files over plain FTP only, and only on the LAN.
import ftplib  # nosec B402
import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError, ValidationInfo, model_validator

from handler.sync.console.ftp import (
    FTP_ERRORS,
    PROBE_TIMEOUT_SECONDS,
    AsyncConsoleFtp,
    FtpFileTooLarge,
    is_reachable,
)
from handler.sync.retroarch.psp import parse_sfo
from models.device import Device
from utils.platform_slugs import UniversalPlatformSlug as UPS
from utils.ssrf import is_lan_ip

TITLE_ID_PATTERN = re.compile(r"^[A-Z]{4}\d{5}")
_PARAM_SFO_MAX_BYTES = 64 * 1024
# The name the console shows for a profile, a few bytes of UTF-8.
_USER_NAME_MAX_BYTES = 256
# Real consoles hold a handful of profiles; the cap bounds a hostile server's listing.
_MAX_USERS = 32
_READ_ERRORS: tuple[type[Exception], ...] = (FtpFileTooLarge, ValueError, *FTP_ERRORS)

ConsoleClient = Literal["ps3", "ps4"]


@dataclass(frozen=True)
class ConsoleProfile:
    """Where a kind of console keeps its saves, and what one looks like."""

    client: ConsoleClient
    platform_slug: UPS
    title: str
    default_ftp_port: int
    home_root: str
    user_pattern: re.Pattern[str]
    # The file in a profile's folder holding the name the console shows for it.
    user_name_file: str
    save_folder_pattern: re.Pattern[str]
    folder_max_bytes: int
    # Whether the file names in a folder make up one whole save.
    is_save: Callable[[set[str]], bool]
    # The PARAM.SFO naming the game of a save folder, given its path and file names.
    title_sfo_path: Callable[[str, set[str]], str | None]

    def savedata_path(self, user_id: str) -> str:
        return f"{self.home_root}/{user_id}/savedata"

    async def save_title(
        self, ftp: AsyncConsoleFtp, folder_path: str, names: set[str]
    ) -> str | None:
        """The game title a save folder names, for saves under a title id no ROM has."""
        path = self.title_sfo_path(folder_path, names)
        if not path:
            return None
        try:
            value = parse_sfo(await ftp.read(path, _PARAM_SFO_MAX_BYTES)).get("TITLE")
        except _READ_ERRORS:
            return None
        return value if isinstance(value, str) else None

    async def users(self, ftp: AsyncConsoleFtp) -> list[ConsoleUser]:
        """The console's user profiles, each with the name it shows when readable."""
        try:
            homes = await ftp.list(self.home_root)
        except ftplib.error_perm:
            return []
        ids = sorted(
            e.name for e in homes if e.is_dir and self.user_pattern.fullmatch(e.name)
        )[:_MAX_USERS]
        return [ConsoleUser(id=i, name=await self._user_name(ftp, i)) for i in ids]

    async def _user_name(self, ftp: AsyncConsoleFtp, user_id: str) -> str | None:
        try:
            raw = await ftp.read(
                f"{self.home_root}/{user_id}/{self.user_name_file}",
                _USER_NAME_MAX_BYTES,
            )
        except _READ_ERRORS:
            return None
        return raw.decode("utf-8", errors="replace").strip("\x00 \r\n") or None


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


def title_id_of(name: str) -> str | None:
    """The title id a save folder name starts with."""
    match = TITLE_ID_PATTERN.match(name)
    return match.group(0) if match else None


def normalize_title_id(value: str) -> str:
    """A title id without the dash some sources write (``BLES-01138``)."""
    return re.sub(r"[^A-Z0-9]", "", value.upper())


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


def is_lan_address(address: str | None) -> bool:
    """Whether a console address is one the server may connect to."""
    try:
        return address is not None and is_lan_ip(ipaddress.ip_address(address))
    except ValueError:
        return False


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
    if not is_lan_address(ip_address):
        raise ValueError("The console's IP address must be on the local network")
    try:
        return ConsoleSyncConfig.of(profile, sync_config).model_dump()
    except ValidationError as exc:
        messages = "; ".join(
            ": ".join(
                part
                for part in (
                    ".".join(map(str, error["loc"])),
                    error["msg"].removeprefix("Value error, "),
                )
                if part
            )
            for error in exc.errors()
        )
        raise ValueError(f"Invalid {profile.title} settings ({messages})") from exc


async def probe_console(profile: ConsoleProfile, host: str, port: int) -> ConsoleProbe:
    """Whether a console's FTP server answers at the address, and its user profiles."""
    if not await is_reachable(host, port):
        return ConsoleProbe(reachable=False, is_ftp=False, users=[])
    try:
        ftp = await AsyncConsoleFtp.connect(host, port, PROBE_TIMEOUT_SECONDS)
    except FTP_ERRORS:
        return ConsoleProbe(reachable=True, is_ftp=False, users=[])
    try:
        users = await profile.users(ftp)
    except FTP_ERRORS:
        users = []
    finally:
        await ftp.close()
    return ConsoleProbe(reachable=True, is_ftp=True, users=users)
