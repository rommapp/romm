"""Interactive Fiction Database (ifdb.org), matched by the IFID in a story file."""

import asyncio
import io
import re
from collections.abc import Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import Final, NotRequired, TypedDict

from adapters.services.ifdb import IfdbService
from adapters.services.ifdb_types import IfdbGame
from config import IFDB_API_ENABLED
from logger.logger import log
from models.rom import IFDB_ID_MAX_LENGTH, RomFile
from utils.archives import (
    ArchiveReadError,
    detect_archive_format,
    list_archive_members,
    read_archive_member,
)
from utils.datetime import parse_utc_timestamp
from utils.filesystem import COMPRESSED_FILE_SUFFIXES
from utils.html_text import html_to_text
from utils.ifid import read_ifid
from utils.platform_slugs import UniversalPlatformSlug as UPS

from .base_handler import BaseRom, MetadataHandler
from .demozoo_handler import http_url

IFDB_PLATFORMS: Final = frozenset({UPS.Z_MACHINE, UPS.GLULX, UPS.HUGO, UPS.TADS})

# IFDB issues lowercase IDs of up to 16 characters.
IFDB_ID_REGEX: Final = re.compile(rf"^[a-z0-9]{{1,{IFDB_ID_MAX_LENGTH}}}$")
# Detects IFDB ID tags in filenames, such as (ifdb-0dbnusxunq7fw5ro).
IFDB_TAG_REGEX: Final = re.compile(r"\(ifdb-([a-z0-9]+)\)", re.IGNORECASE)

# Zork I, IFDB's own example of a listing.
IFDB_HEARTBEAT_ID: Final = "0dbnusxunq7fw5ro"

# How many games the manual match picker offers.
IFDB_SEARCH_RESULT_LIMIT: Final[int] = 15
# A folder can hold several releases of a game; each distinct IFID costs a request.
IFDB_MAX_IFID_LOOKUPS: Final[int] = 3
# Bounds the files read from a ROM, and the members read from each archive.
MAX_STORIES_READ: Final[int] = 10
# An archived Blorb is read whole, pictures and sounds included.
MAX_ARCHIVED_STORY_BYTES: Final[int] = 128 * 1024 * 1024

_STORY_EXTENSIONS: Final = re.compile(
    r"\.(?:z[1-8]|zlb|zblorb|ulx|glb|gblorb|blb|blorb)$", re.IGNORECASE
)
# Infocom's own releases name the story like ZORK1.DAT.
_GENERIC_STORY_SUFFIX: Final = ".dat"
_POSSIBLE_STORY_SUFFIXES: Final = (_GENERIC_STORY_SUFFIX, *COMPRESSED_FILE_SUFFIXES)
# IFDB lists genres as "Fantasy/Humor", and authors as "A, B, and C".
_GENRE_SEPARATOR: Final = re.compile(r"\s*[/,;]\s*")
_AUTHOR_SEPARATOR: Final = re.compile(r"\s*,\s*(?:and\s+)?|\s+and\s+")


class IfdbMetadata(TypedDict):
    # Shared keys keep the other providers' names and shapes.
    genres: NotRequired[list[str]]
    franchises: NotRequired[list[str]]
    companies: NotRequired[list[str]]
    developers: NotRequired[list[str]]
    first_release_date: NotRequired[int]
    # The members' average rating, 1-5 stars.
    average_rating: NotRequired[float]
    # The story format, such as "zcode" or "glulx".
    format: NotRequired[str]


class IfdbRom(BaseRom):
    ifdb_id: str | None
    ifdb_metadata: NotRequired[IfdbMetadata]


def ifdb_id_or_none(value: str | None) -> str | None:
    """The value as an IFDB ID, or None when it can't be one."""
    ifdb_id = (value or "").strip().lower()
    return ifdb_id if IFDB_ID_REGEX.match(ifdb_id) else None


def _split(separator: re.Pattern[str], value: str | None) -> list[str]:
    return list(
        dict.fromkeys(part for part in separator.split((value or "").strip()) if part)
    )


def extract_ifdb_metadata(game: IfdbGame) -> IfdbMetadata:
    metadata = IfdbMetadata()
    book = game.get("bibliographic") or {}

    if genres := _split(_GENRE_SEPARATOR, book.get("genre")):
        metadata["genres"] = genres
    if series := book.get("series"):
        metadata["franchises"] = [series]
    if authors := _split(_AUTHOR_SEPARATOR, book.get("author")):
        metadata["developers"] = authors
        metadata["companies"] = authors

    release_date = parse_utc_timestamp(
        book.get("firstpublished"), ("%Y-%m-%d", "%Y-%m", "%Y")
    )
    if release_date is not None:
        metadata["first_release_date"] = release_date

    if rating := (game.get("ifdb") or {}).get("averageRating"):
        metadata["average_rating"] = round(rating, 2)
    if story_format := (game.get("identification") or {}).get("format"):
        metadata["format"] = story_format
    return metadata


def build_ifdb_rom(game: IfdbGame) -> IfdbRom:
    listing = game.get("ifdb") or {}
    ifdb_id = ifdb_id_or_none(listing.get("tuid"))
    if not ifdb_id:
        return IfdbRom(ifdb_id=None)

    book = game.get("bibliographic") or {}
    rom = IfdbRom(ifdb_id=ifdb_id, ifdb_metadata=extract_ifdb_metadata(game))
    if title := book.get("title"):
        rom["name"] = title
    if summary := html_to_text(book.get("description")):
        rom["summary"] = summary
    if cover := http_url((listing.get("coverart") or {}).get("url")):
        rom["url_cover"] = cover
    return rom


def _story_files(files: Sequence[RomFile]) -> list[RomFile]:
    """The files that may hold a story, those named as one first, then the shallowest."""
    if len(files) == 1:
        # Old releases use extensions such as .dat, so the content decides.
        return list(files)
    ranked = [
        (not named, len(PurePosixPath(f.file_path).parts), f.file_name, f)
        for f in files
        if (named := bool(_STORY_EXTENSIONS.search(f.file_name)))
        or f.file_name.lower().endswith(_POSSIBLE_STORY_SUFFIXES)
    ]
    return [entry[-1] for entry in sorted(ranked, key=lambda entry: entry[:-1])]


def _ifids_at(path: Path) -> Iterator[str]:
    """The IFID of the story at `path`, or of each story in an archive."""
    with open(path, "rb") as story:
        if ifid := read_ifid(story):
            yield ifid
            return
    if detect_archive_format(path) is None:
        return
    stories = [
        member
        for member in list_archive_members(path)
        if _STORY_EXTENSIONS.search(member)
        or member.lower().endswith(_GENERIC_STORY_SUFFIX)
    ]
    for member in stories[:MAX_STORIES_READ]:
        try:
            data = read_archive_member(path, member, MAX_ARCHIVED_STORY_BYTES)
        except ArchiveReadError as exc:
            log.debug("Could not read an IFID from %s: %s", member, exc)
            continue
        if ifid := read_ifid(io.BytesIO(data)):
            yield ifid


def find_ifids(files: Sequence[RomFile]) -> list[str]:
    """The distinct IFIDs of a ROM's story files, up to the lookup limit."""
    from handler.filesystem import fs_rom_handler

    found: dict[str, None] = {}
    for rom_file in _story_files(files)[:MAX_STORIES_READ]:
        try:
            for ifid in _ifids_at(fs_rom_handler.validate_path(rom_file.full_path)):
                found[ifid] = None
                if len(found) == IFDB_MAX_IFID_LOOKUPS:
                    return list(found)
        except (OSError, ValueError, ArchiveReadError) as exc:
            log.debug("Could not read an IFID from %s: %s", rom_file.file_name, exc)
    return list(found)


class IfdbHandler(MetadataHandler):
    """Handler for IFDB, which covers text adventures."""

    def __init__(self) -> None:
        self.service = IfdbService()

    @classmethod
    def is_enabled(cls) -> bool:
        return IFDB_API_ENABLED

    async def heartbeat(self) -> bool:
        async def probe() -> bool:
            return await self.service.get_game(IFDB_HEARTBEAT_ID) is not None

        return await self._heartbeat("IFDB API", probe)

    async def get_rom(
        self, fs_name: str, platform_slug: str, files: Sequence[RomFile]
    ) -> IfdbRom:
        """Match a ROM by its filename tag, its story files' IFIDs or its exact title."""
        from handler.filesystem import fs_rom_handler

        if not self.is_enabled() or platform_slug not in IFDB_PLATFORMS:
            return IfdbRom(ifdb_id=None)

        if tag := IFDB_TAG_REGEX.search(fs_name):
            return await self.get_rom_by_id(tag[1])

        for ifid in await asyncio.to_thread(find_ifids, files):
            game = await self.service.get_game_by_ifid(ifid)
            if game:
                log.debug("Found IFDB match for '%s' by IFID %s", fs_name, ifid)
                return build_ifdb_rom(game)

        titles = dict.fromkeys(
            fs_rom_handler.get_file_name_with_no_tags(name)
            for name in (fs_name, *fs_rom_handler.get_title_file_names(fs_name))
        )
        for title in titles:
            ifdb_id = await self._find_by_title(title)
            if ifdb_id:
                return await self.get_rom_by_id(ifdb_id)

        log.debug("No IFDB match found for '%s'", fs_name)
        return IfdbRom(ifdb_id=None)

    async def _find_by_title(self, title: str) -> str | None:
        """The only game with exactly this title, since many games share one."""
        title_key = self.normalize_search_term(title)
        if not title_key:
            return None
        matches = [
            game
            for game in await self.service.search_games(title)
            if self.normalize_search_term(game.get("title") or "") == title_key
        ]
        return matches[0].get("tuid") if len(matches) == 1 else None

    async def get_rom_by_id(self, ifdb_id: str) -> IfdbRom:
        """Build a ROM from a known IFDB ID."""
        valid_id = ifdb_id_or_none(ifdb_id)
        if not self.is_enabled() or not valid_id:
            return IfdbRom(ifdb_id=None)
        game = await self.service.get_game(valid_id)
        return build_ifdb_rom(game) if game else IfdbRom(ifdb_id=None)

    async def get_matched_roms_by_name(
        self, search_term: str, platform_slug: str
    ) -> list[IfdbRom]:
        """Manual match candidates, refetched by ID once one is picked."""
        if (
            not self.is_enabled()
            or platform_slug not in IFDB_PLATFORMS
            or not search_term.strip()
        ):
            return []
        games = await self.service.search_games(search_term)
        return [
            IfdbRom(
                ifdb_id=ifdb_id,
                name=game["title"],
                url_cover=http_url(game.get("coverArtLink")) or "",
            )
            for game in games
            if (ifdb_id := ifdb_id_or_none(game.get("tuid"))) and game.get("title")
        ][:IFDB_SEARCH_RESULT_LIMIT]
