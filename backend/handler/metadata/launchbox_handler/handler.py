import re
from typing import Any

from config import LAUNCHBOX_API_ENABLED
from handler.filesystem import fs_rom_handler
from logger.logger import log
from utils import safe_int
from utils.arcade_platforms import MAME_SHORTNAME_PLATFORMS
from utils.platform_slugs import UniversalPlatformSlug as UPS

from ..base_handler import (
    MetadataHandler,
    tag_id_from_filename,
)
from .local_source import LocalSource
from .media import build_rom, local_media_req, remote_media_req
from .platforms import get_platform
from .remote_source import RemoteSource
from .types import (
    DASH_COLON_REGEX,
    LAUNCHBOX_METADATA_STORE,
    LAUNCHBOX_PLATFORMS_DIR,
    LAUNCHBOX_TAG_REGEX,
    LaunchboxPlatform,
    LaunchboxRom,
)


class LaunchboxHandler(MetadataHandler):
    def __init__(self) -> None:
        self._local = LocalSource()
        self._remote = RemoteSource()

    @classmethod
    def is_cloud_enabled(cls) -> bool:
        return LAUNCHBOX_API_ENABLED

    @classmethod
    def is_local_enabled(cls) -> bool:
        return LAUNCHBOX_PLATFORMS_DIR.exists()

    @classmethod
    def is_enabled(cls) -> bool:
        return cls.is_cloud_enabled() or cls.is_local_enabled()

    @staticmethod
    async def is_remote_store_populated() -> bool:
        return LAUNCHBOX_METADATA_STORE.exists()

    async def heartbeat(self) -> bool:
        if self.is_local_enabled():
            return True

        if not self.is_cloud_enabled():
            return False

        # Until the metadata update task has built the store, every cloud lookup
        # returns nothing.
        return await self.is_remote_store_populated()

    def get_platform(self, slug: str) -> LaunchboxPlatform:
        return get_platform(slug)

    async def _get_remote_for_local(
        self, local: dict[str, str], platform_slug: str
    ) -> dict[str, Any] | None:
        """Find the cloud entry for a local one by its database id, or else by its title."""
        remote: dict[str, Any] | None = None
        if database_id := safe_int(local.get("DatabaseID")):
            remote = await self._remote.get_by_id(database_id)

        if remote is None:
            local_title = (local.get("Title") or "").strip()
            if local_title:
                remote = await self._remote.get_rom(local_title, platform_slug)

        return remote

    async def _build_local_rom(
        self,
        local: dict[str, str],
        remote: dict[str, Any] | None,
        fs_name: str,
        platform_slug: str,
        *,
        remote_enabled: bool,
    ) -> LaunchboxRom:
        remote_images = await self._remote.fetch_images(
            remote=remote, remote_enabled=remote_enabled
        )
        media_req = local_media_req(
            platform_name=get_platform(platform_slug).get("name"),
            fs_name=fs_name,
            local=local,
            remote=remote,
            remote_images=remote_images,
            remote_enabled=remote_enabled,
        )
        return build_rom(
            local=local,
            remote=remote,
            launchbox_id=safe_int(local.get("DatabaseID"))
            or (remote.get("DatabaseID") if remote else None),
            media_req=media_req,
        )

    async def get_rom(
        self,
        fs_name: str,
        platform_slug: str,
        keep_tags: bool = False,
        *,
        remote_enabled: bool = True,
    ) -> LaunchboxRom:
        fallback_rom = LaunchboxRom(launchbox_id=None)

        if not self.is_enabled():
            return fallback_rom

        local = await self._local.get_rom(fs_name, platform_slug, loose=False)

        remote_available = remote_enabled and await self.is_remote_store_populated()

        if local is not None:
            remote = (
                await self._get_remote_for_local(local, platform_slug)
                if remote_available
                else None
            )
            return await self._build_local_rom(
                local, remote, fs_name, platform_slug, remote_enabled=remote_available
            )

        launchbox_id_from_tag = tag_id_from_filename(LAUNCHBOX_TAG_REGEX, fs_name)

        if launchbox_id_from_tag is not None:
            log.debug(f"Found LaunchBox ID tag in filename: {launchbox_id_from_tag}")
            rom_by_id = await self.get_rom_by_id(
                launchbox_id_from_tag, remote_enabled=remote_enabled
            )
            if rom_by_id["launchbox_id"]:
                log.debug(
                    f"Successfully matched ROM by LaunchBox ID tag: {fs_name} -> {launchbox_id_from_tag}"
                )
                return rom_by_id
            else:
                log.warning(
                    f"LaunchBox ID {launchbox_id_from_tag} from filename tag not found in LaunchBox"
                )

        loose_local = await self._local.get_rom(fs_name, platform_slug)

        if not remote_available:
            if loose_local is None:
                return fallback_rom
            return await self._build_local_rom(
                loose_local, None, fs_name, platform_slug, remote_enabled=False
            )

        # LaunchBox indexes the filenames its own dumps use, so try that before
        # rewriting the name into something the title index might accept.
        index_entry = await self._remote.get_rom_by_file_name(fs_name, platform_slug)

        if index_entry is None:
            # `keep_tags` prevents stripping content that is considered a tag, e.g., anything between `()` or `[]`.
            # By default, tags are still stripped to keep scan behavior consistent with previous versions.
            # If `keep_tags` is True, the full `fs_name` is used for searching.
            if not keep_tags:
                search_term = fs_rom_handler.get_file_name_with_no_tags(fs_name)
            else:
                search_term = fs_name

            # The rewrites below are anchored on spaces, so a dump that separates
            # words with underscores reaches none of them.
            search_term = search_term.replace("_", " ")

            # Resolve MAME arcade filename (e.g. wrlok_l3.zip) to its full title
            # via LaunchBox's Mame.xml before name-based lookup.
            if platform_slug in MAME_SHORTNAME_PLATFORMS:
                mame_entry = await self._remote.get_mame_entry(fs_name)
                if mame_entry:
                    name = (mame_entry.get("Name") or "").strip()
                    if name:
                        search_term = name
                        fallback_rom = LaunchboxRom(launchbox_id=None, name=name)

            # We replace " - "/"- " with ": " to match Launchbox's naming convention
            search_term = re.sub(DASH_COLON_REGEX, ": ", search_term).lower()

            # Check if game is scummvm shortname
            if platform_slug == UPS.SCUMMVM:
                search_term = await self._scummvm_format(search_term)
                fallback_rom = LaunchboxRom(launchbox_id=None, name=search_term)

            index_entry = await self._remote.get_rom(search_term, platform_slug)

        # A loose local match can be a similarly named game ("Sorcery+" for
        # "Sorcery"), so a cloud match on a different game wins.
        if loose_local is not None:
            remote = await self._get_remote_for_local(loose_local, platform_slug)
            if index_entry is None or (
                remote and remote["DatabaseID"] == index_entry["DatabaseID"]
            ):
                return await self._build_local_rom(
                    loose_local, remote, fs_name, platform_slug, remote_enabled=True
                )

        if not index_entry:
            return fallback_rom

        remote_images = await self._remote.fetch_images(
            remote=index_entry, remote_enabled=remote_available
        )
        media_req = remote_media_req(
            remote=index_entry,
            remote_images=remote_images,
            remote_enabled=remote_available,
            platform_name=get_platform(platform_slug).get("name"),
            fs_name=fs_name,
        )

        return build_rom(
            local=None,
            remote=index_entry,
            launchbox_id=index_entry["DatabaseID"],
            media_req=media_req,
        )

    async def get_rom_by_id(
        self,
        database_id: int,
        *,
        remote_enabled: bool = True,
        fs_name: str | None = None,
        platform_slug: str | None = None,
    ) -> LaunchboxRom:
        if not self.is_enabled():
            return LaunchboxRom(launchbox_id=None)

        if not remote_enabled:
            return LaunchboxRom(launchbox_id=None)

        remote = await self._remote.get_by_id(database_id)
        if not remote:
            return LaunchboxRom(launchbox_id=None)

        # Merge local-only fields when a local LaunchBox install has the same game
        local: dict[str, str] | None = None
        if fs_name and platform_slug:
            candidate = await self._local.get_rom(fs_name, platform_slug)
            if (
                candidate is not None
                and safe_int(candidate.get("DatabaseID")) == database_id
            ):
                local = candidate

        platform_name = (
            get_platform(platform_slug).get("name") if platform_slug else None
        )
        remote_images = await self._remote.fetch_images(
            remote=remote, remote_enabled=remote_enabled
        )
        if local is not None:
            media_req = local_media_req(
                platform_name=platform_name,
                fs_name=fs_name or "",
                local=local,
                remote=remote,
                remote_images=remote_images,
                remote_enabled=remote_enabled,
            )
        else:
            media_req = remote_media_req(
                remote=remote,
                remote_images=remote_images,
                remote_enabled=remote_enabled,
                platform_name=platform_name,
                fs_name=fs_name or "",
            )

        return build_rom(
            local=local,
            remote=remote,
            launchbox_id=database_id,
            media_req=media_req,
        )

    async def get_matched_roms_by_name(
        self, search_term: str, platform_slug: str
    ) -> list[LaunchboxRom]:
        if not self.is_enabled():
            return []

        if self.is_cloud_enabled() and not await self.is_remote_store_populated():
            log.warning(
                "LaunchBox metadata store is empty, so no cloud results can be "
                "returned. Set ENABLE_SCHEDULED_UPDATE_LAUNCHBOX_METADATA=true and "
                "run the LaunchBox metadata update task to populate it."
            )

        rom = await self.get_rom(search_term, platform_slug, keep_tags=True)
        return [rom]

    async def get_matched_rom_by_id(self, database_id: int) -> LaunchboxRom | None:
        if not self.is_enabled():
            return None

        rom = await self.get_rom_by_id(database_id)
        return rom if rom.get("launchbox_id") else None
