import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Final
from xml.etree.ElementTree import (  # trunk-ignore(bandit/B405)
    Element,
    ParseError,
    SubElement,
    TreeBuilder,
    indent,
    tostring,
)

from defusedxml import ElementTree as ET
from fastapi import Request
from starlette.datastructures import URLPath

from config import FRONTEND_RESOURCES_PATH, YOUTUBE_BASE_URL
from config.config_manager import PLATFORM_MEDIA_DIRS
from config.config_manager import config_manager as cm
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_platform_handler,
    db_rom_handler,
    db_rom_media_override_handler,
)
from handler.filesystem import fs_platform_handler, fs_resource_handler, fs_rom_handler
from handler.media.artwork import box_front_file, resolved_media_files
from handler.media.overrides import sync_platform_overrides
from handler.metadata.gamelist_handler import gamelist_path_to_rel_path
from logger.logger import log
from models.rom import HAS_FILE_ON_DISK_FILTERS, Rom, media_overrides_from
from utils.datetime import format_utc
from utils.filesystem import (
    join_rel_path,
    path_within,
    place_export_asset,
    rel_platform_folder,
)
from utils.urls import rom_content_url, rom_id_from_content_url

# The artwork slots each asset copies, best first. A gamelist marquee is ES-DE's
# logo, so a logo fills it before a marquee does.
GAMELIST_ASSET_SLOTS: Final[dict[str, tuple[str, ...]]] = {
    "video": ("video",),
    "box3d": ("box3d",),
    "box2d_back": ("box2d_back",),
    "fanart": ("fanart",),
    "marquee": ("logo", "marquee"),
    "miximage": ("miximage",),
    "miximage_v2": ("miximage_v2",),
    "physical": ("physical",),
    "title_screen": ("title_screen",),
    "bezel": ("bezel",),
}

# The asset each artwork slot is exported as.
SLOT_ASSETS: Final[dict[str, str]] = {
    slot: asset_key
    for asset_key, slots in GAMELIST_ASSET_SLOTS.items()
    for slot in slots
}

# Each tag maps to the assets it can take, best first. RetroBat reads some of the
# same media under its own names (cartridge, titleshot, mix), hence the repeats.
ASSET_TAGS: Final[dict[str, tuple[str, ...]]] = {
    "box3d": ("box3d",),
    "boxback": ("box2d_back",),
    "fanart": ("fanart",),
    "marquee": ("marquee",),
    "miximage": ("miximage",),
    "miximage_v2": ("miximage_v2",),
    "mix": ("miximage", "miximage_v2"),
    "physicalmedia": ("physical",),
    "cartridge": ("physical",),
    "title_screen": ("title_screen",),
    "titleshot": ("title_screen",),
    "bezel": ("bezel",),
}


def get_media_options_for_export() -> tuple[str, str]:
    """Get media options for export from config"""
    config = cm.get_config()

    return config.GAMELIST_MEDIA_IMAGE, config.GAMELIST_MEDIA_THUMBNAIL


XML_DECLARATION_RE: Final = re.compile(r"^\s*<\?xml\b[^>]*\?>")


@dataclass
class ExistingGamelist:
    """What an on-disk gamelist.xml holds that RomM did not generate."""

    games: dict[str, Element] = field(default_factory=dict)
    games_by_rom_id: dict[int, Element] = field(default_factory=dict)
    others: list[Element] = field(default_factory=list)
    root_siblings: list[Element] = field(default_factory=list)


def parse_existing_gamelist(content: str) -> ExistingGamelist:
    """Index a gamelist.xml by ROM path or content URL, keeping every other element.

    ES-DE writes <alternativeEmulator> beside <gameList>, so the document is
    parsed under a wrapper root to accept those siblings.

    Raises:
        ParseError: when the content is not well-formed XML.
    """
    existing = ExistingGamelist()
    if not content.strip():
        return existing

    body = XML_DECLARATION_RE.sub("", content, count=1)
    parser = ET.XMLParser(target=TreeBuilder(insert_comments=True, insert_pis=True))
    parser.feed(f"<romm>{body}</romm>")
    wrapper = parser.close()

    gamelist = wrapper.find("gameList")
    for elem in wrapper:
        if elem is not gamelist:
            elem.tail = None
            existing.root_siblings.append(elem)
    if gamelist is None:
        return existing

    for elem in gamelist:
        path_elem = elem.find("path") if elem.tag == "game" else None
        raw_path = path_elem.text if path_elem is not None else None
        rom_id = rom_id_from_content_url(raw_path) if raw_path else None
        rel_path = gamelist_path_to_rel_path(raw_path) if raw_path else None
        # A second entry with the same key is carried over, not dropped.
        if rom_id is not None and rom_id not in existing.games_by_rom_id:
            existing.games_by_rom_id[rom_id] = elem
        elif rom_id is None and rel_path and rel_path not in existing.games:
            existing.games[rel_path] = elem
        else:
            existing.others.append(elem)

    return existing


def merge_existing_game(game: Element, existing: Element) -> None:
    """Carry attributes and children RomM did not emit over from the old entry."""
    for name, value in existing.attrib.items():
        game.attrib.setdefault(name, value)

    emitted_tags = {child.tag for child in game}
    game.extend(child for child in existing if child.tag not in emitted_tags)


class GamelistExporter:
    """Export RomM collections to ES-DE gamelist.xml format"""

    def __init__(self, local_export: bool = False):
        self.local_export = local_export

    def _format_release_date(self, timestamp: int) -> str:
        """Format release date to YYYYMMDDTHHMMSS format"""
        return format_utc(timestamp, "%Y%m%dT%H%M%S")

    def _collect_assets(self, rom: Rom, *, overwrite: bool = False) -> dict[str, Path]:
        """Collect available media assets for a ROM.

        Args:
            rom: The rom whose media is collected.
            overwrite: Whether RomM's own file is used instead of one a scan found
                in the media folders. Artwork uploaded in RomM always comes first.
        Returns:
            The absolute source file path of each gamelist asset key.
        """
        assets: dict[str, Path] = {}
        box_front = box_front_file(rom)
        resolved = resolved_media_files(rom)

        if overwrite:
            uploads = [o for o in rom.media_overrides if o.uploaded]
            held_front = box_front_file(rom, uploads)
            if held_front and held_front.is_file():
                box_front = held_front
            for slot, held in resolved_media_files(rom, uploads).items():
                if held.is_file():
                    resolved[slot] = held

        if box_front:
            assets["box2d"] = box_front

        if rom.path_screenshots:
            assets["screenshot"] = fs_resource_handler.validate_path(
                rom.path_screenshots[0]
            )

        if rom.path_manual:
            assets["manual"] = fs_resource_handler.validate_path(rom.path_manual)

        for asset_key, slots in GAMELIST_ASSET_SLOTS.items():
            if source := next((resolved[s] for s in slots if s in resolved), None):
                assets[asset_key] = source

        return assets

    def _superseded_files(
        self, rom: Rom, asset_refs: dict[str, str], platform_dir: Path
    ) -> set[Path]:
        """The folder files a scan would still pick over the artwork exported for them."""
        superseded: set[Path] = set()
        for override in rom.media_overrides:
            slot = override.media_type.value
            asset_key = SLOT_ASSETS.get(slot, slot)
            ref = asset_refs.get(asset_key)
            if override.uploaded or ref is None:
                continue
            old = fs_platform_handler.base_path / override.file_path
            exported = platform_dir / ref
            # A file referenced from another kind's folder replaced nothing here.
            if not exported.is_relative_to(
                platform_dir / PLATFORM_MEDIA_DIRS[asset_key]
            ):
                continue
            if old.stem != exported.stem or not old.exists():
                continue
            # A case-insensitive disk can hold both names as one file.
            if not old.samefile(exported):
                superseded.add(old)
        return superseded

    def _build_asset_refs(
        self,
        rom: Rom,
        request: Request | None,
        assets: dict[str, Path],
        platform_dir: Path | None = None,
        rel_folder: str = "",
        claimed_files: dict[Path, Path] | None = None,
    ) -> dict[str, str]:
        """Build the asset references that will appear in gamelist.xml.

        Args:
            rom: The rom the assets belong to.
            request: The request whose base URL a non-local export's URLs start with.
            assets: The source file of each asset key.
            platform_dir: Where a local export copies the files, or None to copy nothing.
            rel_folder: The rom's folder below its platform, mirrored in the media folders.
            claimed_files: The file that owns each media path without its extension.
                Other files are replaced, and each placed file is added. When None,
                files already in place are kept.
        Returns:
            A relative path (local export) or an absolute URL for each asset key.
        """
        refs: dict[str, str] = {}

        if self.local_export:
            for asset_key, source_path in assets.items():
                # A media folder file is referenced where it is: a copy would
                # land in another kind's folder and scan back as that kind.
                if platform_dir is not None and (
                    in_place := path_within(source_path, platform_dir)
                ):
                    refs[asset_key] = f"./{in_place}"
                    continue

                subdir = PLATFORM_MEDIA_DIRS[asset_key]
                dest_name = f"{rom.fs_name_no_ext}{source_path.suffix}"
                rel_path = f"./{join_rel_path(subdir, rel_folder, dest_name)}"

                if platform_dir is not None:
                    dest_path = platform_dir / rel_path
                    # Roms sharing a name share one file, whatever its format, since
                    # a scan picks a single file per name.
                    claim = dest_path.parent / rom.fs_name_no_ext
                    if claimed_files and (claimed := claimed_files.get(claim)):
                        refs[asset_key] = (
                            f"./{claimed.relative_to(platform_dir).as_posix()}"
                        )
                        continue
                    if not place_export_asset(
                        source_path, dest_path, overwrite=claimed_files is not None
                    ):
                        continue
                    if claimed_files is not None:
                        claimed_files[claim] = dest_path

                refs[asset_key] = rel_path
            return refs

        if request is None:
            raise ValueError("Request object must be provided for non-local exports")

        # A media folder override is served by the API, the rest as resources.
        override_urls = {
            fs_rom_handler.validate_path(o.file_path): o.url
            for o in rom.media_overrides
        }
        resources_base = Path(fs_resource_handler.base_path).resolve()
        for asset_key, source_path in assets.items():
            url_path = override_urls.get(source_path)
            if url_path is None:
                resource_part = source_path.relative_to(resources_base)
                url_path = f"{FRONTEND_RESOURCES_PATH}/{resource_part.as_posix()}"
            refs[asset_key] = str(URLPath(url_path).make_absolute_url(request.base_url))

        return refs

    def _create_game_element(
        self,
        rom: Rom,
        request: Request | None,
        asset_refs: dict[str, str],
        media_image: str,
        media_thumbnail: str,
        rel_folder: str = "",
    ) -> Element:
        """Create a <game> element for a ROM"""
        game = Element("game")

        # Basic game info
        if self.local_export:
            SubElement(game, "path").text = (
                f"./{join_rel_path(rel_folder, rom.fs_name)}"
            )
        else:
            if request is None:
                raise ValueError(
                    "Request object must be provided for non-local exports"
                )
            SubElement(game, "path").text = rom_content_url(request, rom)

        SubElement(game, "name").text = rom.name or rom.fs_name

        if rom.summary:
            SubElement(game, "desc").text = rom.summary

        # Thumbnail: prefer media_thumbnail option, fall back to box2d (cover)
        thumbnail = asset_refs.get(media_thumbnail) or asset_refs.get("box2d")
        if thumbnail:
            SubElement(game, "thumbnail").text = thumbnail

        if "video" in asset_refs:
            SubElement(game, "video").text = asset_refs["video"]
        elif rom.youtube_video_id:
            SubElement(game, "video").text = (
                f"{YOUTUBE_BASE_URL}/embed/{rom.youtube_video_id}"
            )

        if "screenshot" in asset_refs:
            SubElement(game, "screenshot").text = asset_refs["screenshot"]

        # Image: prefer media_image option, fall back to screenshot
        image = asset_refs.get(media_image) or asset_refs.get("screenshot")
        if image:
            SubElement(game, "image").text = image

        if "manual" in asset_refs:
            SubElement(game, "manual").text = asset_refs["manual"]

        developer = rom.metadatum.primary_developer
        publisher = rom.metadatum.primary_publisher
        if developer:
            SubElement(game, "developer").text = developer
        if publisher:
            SubElement(game, "publisher").text = publisher

        if rom.metadatum.genres and len(rom.metadatum.genres) > 0:
            SubElement(game, "genre").text = rom.metadatum.genres[0]

        if rom.metadatum.franchises and len(rom.metadatum.franchises) > 0:
            SubElement(game, "family").text = rom.metadatum.franchises[0]

        if rom.metadatum.player_count:
            SubElement(game, "players").text = rom.metadatum.player_count

        if rom.languages and len(rom.languages) > 0:
            SubElement(game, "lang").text = rom.languages[0]

        if rom.regions and len(rom.regions) > 0:
            SubElement(game, "region").text = rom.regions[0]

        if rom.metadatum.first_release_date is not None:
            SubElement(game, "releasedate").text = self._format_release_date(
                rom.metadatum.first_release_date
            )

        if rom.metadatum.average_rating is not None:
            # average_rating is on a 0-100 scale (DB view averages all scrapers on that scale)
            # gamelist.xml expects a 0-1 scale
            gamelist_rating = rom.metadatum.average_rating / 100
            SubElement(game, "rating").text = f"{gamelist_rating:.2f}"

        if rom.gamelist_id:
            SubElement(game, "id").text = str(rom.gamelist_id)

        for tag, asset_keys in ASSET_TAGS.items():
            ref = next(
                (asset_refs[key] for key in asset_keys if key in asset_refs), None
            )
            if ref:
                SubElement(game, tag).text = ref

        # Add scraping info
        scrap = SubElement(game, "scrap")
        scrap.set("name", "RomM")
        scrap.set("date", datetime.now().strftime("%Y%m%dT%H%M%S"))

        return game

    def _build_gamelist_xml(
        self,
        platform_id: int,
        request: Request | None,
        platform_dir: Path | None,
        existing: ExistingGamelist | None = None,
    ) -> tuple[str, int]:
        """Build gamelist XML, optionally copying media into ``platform_dir``.

        Entries in ``existing`` keep whatever RomM does not emit itself, and
        entries with no ROM in the database are carried over untouched.
        """
        platform = db_platform_handler.get_platform(platform_id)
        if not platform:
            raise ValueError(f"Platform with ID {platform_id} not found")

        roms = db_rom_handler.get_roms_scalar(
            platform_ids=[platform_id],
            visibility=UNRESTRICTED,
            **HAS_FILE_ON_DISK_FILTERS,
        )

        existing = existing or ExistingGamelist()
        unmatched_games = dict(existing.games)
        unmatched_by_rom_id = dict(existing.games_by_rom_id)

        root = Element("gameList")
        root.extend(existing.others)
        media_image, media_thumbnail = get_media_options_for_export()
        platform_fs_path = fs_platform_handler.get_platform_fs_structure(
            platform.fs_slug
        )

        overwrite = (
            platform_dir is not None and cm.get_config().GAMELIST_MEDIA_OVERWRITE
        )
        # Uploads of missing roms are listed too, since another rom can share the name.
        claimed_files = (
            {
                path.with_suffix(""): path
                for row in db_rom_media_override_handler.get_rom_names(platform.id)
                for o in media_overrides_from(row.id, row.manual_metadata).values()
                if o.uploaded
                and (path := fs_platform_handler.base_path / o.file_path).is_file()
            }
            if overwrite
            else None
        )
        referenced_files: set[Path] = set()
        superseded_files: set[Path] = set()

        count = 0
        for rom in roms:
            if rom.fs_name == "gamelist.xml":
                continue

            rel_folder = rel_platform_folder(rom.fs_path, platform_fs_path)
            assets = self._collect_assets(rom, overwrite=overwrite)
            asset_refs = self._build_asset_refs(
                rom,
                request=request,
                assets=assets,
                platform_dir=platform_dir,
                rel_folder=rel_folder,
                claimed_files=claimed_files,
            )
            if overwrite and platform_dir is not None:
                referenced_files |= {platform_dir / ref for ref in asset_refs.values()}
                superseded_files |= self._superseded_files(
                    rom, asset_refs, platform_dir
                )

            game_element = self._create_game_element(
                rom,
                request=request,
                asset_refs=asset_refs,
                media_image=media_image,
                media_thumbnail=media_thumbnail,
                rel_folder=rel_folder,
            )
            existing_game = unmatched_by_rom_id.pop(rom.id, None)
            if existing_game is None:
                existing_game = unmatched_games.pop(
                    join_rel_path(rel_folder, rom.fs_name), None
                )
            if existing_game is not None:
                merge_existing_game(game_element, existing_game)
            root.append(game_element)
            count += 1

        root.extend(unmatched_games.values())
        root.extend(unmatched_by_rom_id.values())

        if superseded_files and platform_dir is not None:
            # Entries carried over from the old file can point at media too.
            referenced_files |= {
                Path(os.path.normpath(platform_dir / elem.text.strip()))
                for elem in root.iter()
                if elem.text
            }
            referenced_files |= set((claimed_files or {}).values())

        for path in superseded_files - referenced_files:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                log.warning(f"Failed to remove old export {path}: {e}")

        # A replaced file is a copy of RomM's own art, so its override is cleared.
        if overwrite:
            found_in_folders = [
                rom.id
                for rom in roms
                if any(not o.uploaded for o in rom.media_overrides)
            ]
            if found_in_folders:
                sync_platform_overrides(platform, found_in_folders)

        indent(root, space="  ", level=0)
        xml_str = tostring(root, encoding="unicode", xml_declaration=True)
        if existing.root_siblings:
            declaration, body = xml_str.split("\n", 1)
            siblings = [
                tostring(elem, encoding="unicode") for elem in existing.root_siblings
            ]
            xml_str = "\n".join([declaration, *siblings, body])

        log.info(f"Exported {count} ROMs for platform {platform.name}")
        return xml_str, count

    async def _read_existing_gamelist(self, gamelist_path: str) -> ExistingGamelist:
        """Load the gamelist.xml at ``gamelist_path``, or an empty one if absent."""
        if not await fs_platform_handler.file_exists(gamelist_path):
            return ExistingGamelist()

        content = await fs_platform_handler.read_file(gamelist_path)
        return parse_existing_gamelist(content.decode("utf-8-sig"))

    def export_platform_to_xml(self, platform_id: int, request: Request | None) -> str:
        """Export a platform's ROMs to gamelist.xml format (no asset files copied)."""
        xml_str, _ = self._build_gamelist_xml(
            platform_id, request=request, platform_dir=None
        )
        return xml_str

    async def export_platform_to_file(
        self,
        platform_id: int,
        request: Request | None,
    ) -> bool:
        """Merge platform ROMs into the gamelist.xml in the platform's directory,
        copying media into ES-DE's per-type folders when local_export=True.

        Returns:
            True if successful, False otherwise
        """
        try:
            platform = db_platform_handler.get_platform(platform_id)
            if not platform:
                log.error(f"Platform with ID {platform_id} not found")
                return False

            platform_fs_structure = fs_platform_handler.get_platform_fs_structure(
                platform.fs_slug
            )
            platform_dir = (
                fs_platform_handler.base_path / platform_fs_structure
                if self.local_export
                else None
            )
            gamelist_path = f"{platform_fs_structure}/gamelist.xml"

            # A file we cannot read is left alone rather than replaced.
            try:
                existing = await self._read_existing_gamelist(gamelist_path)
            except (ParseError, UnicodeDecodeError) as e:
                log.error(f"Not overwriting unreadable {gamelist_path}: {e}")
                return False

            xml_content, _ = self._build_gamelist_xml(
                platform_id,
                request=request,
                platform_dir=platform_dir,
                existing=existing,
            )
            await fs_platform_handler.write_file(
                xml_content.encode("utf-8"), platform_fs_structure, "gamelist.xml"
            )

            log.info(f"Exported gamelist.xml to {gamelist_path}")
            return True
        except Exception as e:
            log.error(f"Failed to export gamelist.xml for platform {platform_id}: {e}")
            return False
