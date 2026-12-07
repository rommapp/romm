import binascii
import hashlib
from pathlib import Path
from typing import Any

from config import LIBRARY_BASE_PATH
from config.config_manager import Config
from config.config_manager import config_manager as cm
from exceptions.fs_exceptions import FirmwareNotFoundException
from utils.hashing import crc32_to_hex

from .base_handler import FSHandler


def resolve_firmware_dir(
    fs_slug: str, slug: str | None = None, cnfg: Config | None = None
) -> str:
    """The platform's firmware folder, relative to the library.

    A folder with no firmware folder of its own, such as one bound to a known
    slug in `system.platforms`, reads the firmware folder of its slug.
    """
    structure = (cnfg or cm.get_config()).firmware_structure
    own_dir = structure.firmware_dir(fs_slug)
    if not slug or slug == fs_slug:
        return own_dir
    slug_dir = structure.firmware_dir(slug)
    library = Path(LIBRARY_BASE_PATH)
    if not (library / own_dir).is_dir() and (library / slug_dir).is_dir():
        return slug_dir
    return own_dir


def platform_firmware_dir(
    fs_slug: str, cnfg: Config | None = None, slug: str | None = None
) -> Path | None:
    """The absolute path of a platform's firmware folder, or None if it points outside the library."""
    rel = Path(resolve_firmware_dir(fs_slug, slug, cnfg))
    if rel.is_absolute() or ".." in rel.parts:
        return None
    return Path(LIBRARY_BASE_PATH) / rel


class FSFirmwareHandler(FSHandler):
    def __init__(self) -> None:
        super().__init__(base_path=LIBRARY_BASE_PATH)

    def get_firmware_fs_structure(self, fs_slug: str, slug: str | None = None) -> str:
        return resolve_firmware_dir(fs_slug, slug)

    async def get_firmware(
        self, platform_fs_slug: str, platform_slug: str | None = None
    ) -> list[str]:
        """Gets all filesystem firmware for a platform

        Args:
            platform_fs_slug: the platform's folder name
            platform_slug: the platform's slug, whose firmware folder is read
                when the platform folder has none
        Returns:
            list with all the filesystem firmware for a platform
        """
        firmware_path = self.get_firmware_fs_structure(platform_fs_slug, platform_slug)
        try:
            fs_firmware_files = await self.list_files(path=firmware_path)
        except FileNotFoundError as e:
            raise FirmwareNotFoundException(platform_fs_slug) from e

        return [f for f in self.exclude_single_files(fs_firmware_files)]

    async def calculate_file_hashes(
        self, firmware_path: str, file_name: str
    ) -> dict[str, Any]:
        file_path = f"{firmware_path}/{file_name}"
        async with await self.stream_file(file_path=file_path) as f:
            crc_c = 0
            md5_h = hashlib.md5(usedforsecurity=False)
            sha1_h = hashlib.sha1(usedforsecurity=False)

            # Read in chunks to avoid memory issues
            while chunk := await f.read(8192):
                md5_h.update(chunk)
                sha1_h.update(chunk)
                crc_c = binascii.crc32(chunk, crc_c)

            return {
                "crc_hash": crc32_to_hex(crc_c),
                "md5_hash": md5_h.hexdigest(),
                "sha1_hash": sha1_h.hexdigest(),
            }
