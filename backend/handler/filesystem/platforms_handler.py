import fnmatch
import os

from config import LIBRARY_BASE_PATH
from config.config_manager import config_manager as cm
from exceptions.fs_exceptions import PlatformAlreadyExistsException
from logger.logger import log
from models.platform import PLATFORM_SLUG_MAX_LENGTH
from utils.filesystem import check_folder_name, spelled_on_disk

from .base_handler import FSHandler


class FSPlatformsHandler(FSHandler):
    def __init__(self) -> None:
        super().__init__(base_path=LIBRARY_BASE_PATH)

    def _exclude_platforms(self, platforms: list[str]) -> list[str]:
        cnfg = cm.get_config()
        return [
            platform
            for platform in platforms
            if not any(
                platform == excluded or fnmatch.fnmatch(platform, excluded)
                for excluded in cnfg.EXCLUDED_PLATFORMS
            )
        ]

    def create_library_structure(self) -> None:
        """Creates the folder the configured structure enumerates platforms in."""
        os.makedirs(
            os.path.join(LIBRARY_BASE_PATH, self.get_platforms_directory()),
            exist_ok=True,
        )

    def library_structure_exists(self) -> bool:
        """Whether the folder platforms are enumerated in exists."""
        return os.path.isdir(
            os.path.join(LIBRARY_BASE_PATH, self.get_platforms_directory())
        )

    def get_platforms_directory(self) -> str:
        return cm.get_config().platforms_dir

    def get_platform_fs_structure(self, fs_slug: str) -> str:
        return cm.get_config().default_structure.games_dir(fs_slug)

    async def resolve_folder(self, fs_slug: str) -> str:
        """The platform folder `fs_slug` names, as spelled on disk when it exists.

        Raises:
            ValueError: It isn't the name of one folder.
        """
        if len(fs_slug) > PLATFORM_SLUG_MAX_LENGTH:
            raise ValueError(
                f"Longer than the limit of {PLATFORM_SLUG_MAX_LENGTH} characters"
            )
        platforms_dir = self.get_platforms_directory()
        try:
            folders = await self.list_directories(path=platforms_dir)
        except FileNotFoundError:
            folders = []
        if fs_slug in folders:
            return fs_slug

        check_folder_name(fs_slug)
        # Network shares can read a backslash as a separator.
        if "\\" in fs_slug:
            raise ValueError("Not a folder name")
        parent = self.validate_path(platforms_dir)
        return spelled_on_disk(parent, fs_slug, folders) or fs_slug

    async def add_platform(self, fs_slug: str) -> None:
        """Adds platform to the filesystem

        Args:
            fs_slug: platform slug

        Raises:
            ValueError: `fs_slug` isn't the name of one folder.
        """
        fs_slug = await self.resolve_folder(fs_slug)
        platform_path = self.get_platform_fs_structure(fs_slug)

        try:
            await self.make_directory(platform_path)
        except FileNotFoundError as e:
            raise PlatformAlreadyExistsException(fs_slug) from e

    async def get_platforms(self) -> list[str]:
        try:
            platforms = await self.list_directories(path=self.get_platforms_directory())
        except FileNotFoundError:
            # Bootstrap the configured folder so the filesystem is in a valid
            # state and report an empty library, rather than failing.
            log.warning(
                "No library structure found; creating the configured platforms "
                "folder and starting with an empty library."
            )
            try:
                self.create_library_structure()
            except OSError:
                log.error("Failed to create default library structure", exc_info=True)
            return []

        # Exclude before touching the directories so unreadable system folders
        # (e.g. Synology's #recycle) are never stat'ed
        platforms = self._exclude_platforms(platforms)

        return platforms

    async def find_ambiguous_folders(self, fs_slug: str) -> list[str]:
        """The folders a single config mapping would cover, when it covers several.

        Folder names key the config case-insensitively, so siblings differing
        only by case (which only a case-sensitive filesystem allows) share one
        entry and cannot be mapped apart.

        Args:
            fs_slug: The folder name a mapping is being written for.

        Returns:
            The matching folders, sorted, or empty when the name is unambiguous.
        """
        folded = fs_slug.lower()
        matches = sorted(
            folder for folder in await self.get_platforms() if folder.lower() == folded
        )
        return matches if len(matches) > 1 else []
