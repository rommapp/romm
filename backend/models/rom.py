from __future__ import annotations

import enum
import hashlib
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache, cached_property
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Final, NamedTuple, TypedDict

from sqlalchemy import (
    TIMESTAMP,
    BigInteger,
    Boolean,
    Enum,
    FetchedValue,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    and_,
    event,
    false,
    func,
    inspect,
    not_,
    or_,
    select,
)
from sqlalchemy.orm import (
    Mapped,
    column_property,
    declared_attr,
    mapped_column,
    relationship,
    validates,
)
from sqlalchemy.orm.attributes import InstrumentedAttribute, set_committed_value
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import ScalarSelect

from config import FRONTEND_RESOURCES_PATH
from config.config_manager import MEDIA_FOLDER_TYPES, MetadataMediaType
from models.base import (
    FILE_EXTENSION_MAX_LENGTH,
    FILE_NAME_MAX_LENGTH,
    FILE_PATH_MAX_LENGTH,
    BaseModel,
    compute_file_name_parts,
)
from models.limits import ROM_SHA1_MAX_LENGTH, TITLE_ID_MAX_LENGTH
from models.play_session import PlaySession
from utils import valid_youtube_id
from utils.age_ratings import MIN_AGE_SOURCE_COLUMNS, compute_min_age
from utils.database import CustomJSON, ExactText, is_non_blank
from utils.genre_sources import GENRE_SOURCE_COLUMNS, compute_genre_source
from utils.release_types import RELEASE_TYPE_SOURCE_COLUMNS, compute_release_types
from utils.title_folding import SEARCH_TITLE_SEPARATOR, alias_key, fold_search_title

# Max length of the precomputed natural-sort key column.
NAME_SORT_KEY_MAX_LENGTH = 500
ROM_NAME_MAX_LENGTH = 350
UPC_MAX_LENGTH = 64
# Length of the sha256 hex digest stored in `Rom.full_path_hash`.
FULL_PATH_HASH_LENGTH = 64

# Generated columns the range filters read. The indexes include them so a filter never
# reads the wide row. A new one needs a revision and a `ROM_SEARCH_INDEXES` entry.
ROM_RANGE_COLUMNS = (
    "generated_average_rating",
    "generated_first_release_date",
    "generated_hltb_main_story",
)

# Max length for free-text audio tag columns (title/artist/album).
AUDIO_TAG_MAX_LENGTH = 512
# Max length of an Arcade Database id, a MAME romset's short name.
ARCADEDB_ID_MAX_LENGTH = 32
# Max length of an IFDB id; the ones issued so far have at most 16 characters.
IFDB_ID_MAX_LENGTH = 32
GENRE_SOURCE_MAX_LENGTH = 32

# Every provider's metadata column; `manual_metadata` holds the user's own overrides.
PROVIDER_METADATA_COLUMNS: Final = (
    "igdb_metadata",
    "moby_metadata",
    "ss_metadata",
    "sgdb_metadata",
    "ra_metadata",
    "launchbox_metadata",
    "hasheous_metadata",
    "flashpoint_metadata",
    "hltb_metadata",
    "demozoo_metadata",
    "pouet_metadata",
    "csdb_metadata",
    "steam_metadata",
    "gog_metadata",
    "arcadedb_metadata",
    "ifdb_metadata",
    "gamelist_metadata",
)

# (metadata column, key) of each provider's alternative titles.
PROVIDER_ALTERNATIVE_NAME_SOURCES = (
    ("igdb_metadata", "alternative_names"),
    ("moby_metadata", "alternate_titles"),
    ("ss_metadata", "alternative_names"),
)
MANUAL_ALTERNATIVE_NAME_SOURCE = ("manual_metadata", "alternative_names")
ALTERNATIVE_NAME_SOURCES = (
    MANUAL_ALTERNATIVE_NAME_SOURCE,
    *PROVIDER_ALTERNATIVE_NAME_SOURCES,
)

# Limits on `RomUser.pinned_media`, a list of keys like `file:12` naming the
# media shown on the user's overview.
PINNED_MEDIA_MAX_ITEMS = 100
PINNED_MEDIA_KEY_MAX_LENGTH = 1024
PINNED_MEDIA_KEY_PATTERN = r"^(scraped|file|screenshot|artwork):\S"
# Articles LaunchBox moves to the end of a title ("Boot, Das"), across the
# languages No-Intro and LaunchBox name games in.
ARTICLES = (
    "the",
    "a",
    "an",
    "le",
    "la",
    "les",
    "el",
    "los",
    "las",
    "il",
    "lo",
    "gli",
    "der",
    "die",
    "das",
    "het",
)
DIGIT_RUN_RE = re.compile(r"\d+")


@cache
def _article_prefix_re(articles: tuple[str, ...]) -> re.Pattern[str] | None:
    if not articles:
        return None
    return re.compile(rf"^({'|'.join(map(re.escape, articles))})\s+")


def sort_articles() -> tuple[str, ...]:
    """The leading words a title sorts without, from `sorting.articles`."""
    # Imported here: the config manager imports this module.
    from config.config_manager import config_manager as cm

    return tuple(cm.config.SORT_ARTICLES)


def compute_name_sort_key(
    name: str | None, *, articles: Sequence[str] | None = None
) -> str:
    """Precompute the natural-sort key stored in `Rom.name_sort_key`.

    Args:
        articles: Leading words to drop, the configured ones by default. An
            empty sequence keeps the name as given, for a custom sort key.
    """
    value = (name or "").lower().strip()
    pattern = _article_prefix_re(
        sort_articles() if articles is None else tuple(articles)
    )
    if pattern is not None:
        value = pattern.sub("", value).strip()
    value = DIGIT_RUN_RE.sub(lambda m: m.group(0).zfill(12), value)
    return value[:NAME_SORT_KEY_MAX_LENGTH]


def compute_full_path_hash(fs_path: str | None, fs_name: str | None) -> str:
    """Precompute the digest stored in `Rom.full_path_hash`"""
    return hashlib.sha256(
        f"{fs_path or ''}/{fs_name or ''}".encode(), usedforsecurity=False
    ).hexdigest()


# In characters: a utf8mb4 TEXT holds 65535 bytes, and a longer value would
# fail the INSERT under strict mode.
SEARCH_TEXT_MAX_LENGTH = 16000


def source_titles(blob: Any, key: str) -> list[str]:
    """The string titles under `key`, ignoring a malformed blob or entry."""
    names = blob.get(key) if isinstance(blob, dict) else None
    if not isinstance(names, list):
        return []
    return [title for title in names if isinstance(title, str)]


def resolve_alternative_names(metadata: Mapping[str, Any]) -> list[str]:
    """The hand-set titles, or every provider's when none are set, each trimmed and
    kept once however it is cased or spaced.

    Args:
        metadata: Each `ALTERNATIVE_NAME_SOURCES` column's value, by column name.
    """
    manual_column, manual_key = MANUAL_ALTERNATIVE_NAME_SOURCE
    titles = source_titles(metadata.get(manual_column), manual_key) or [
        title
        for column, key in PROVIDER_ALTERNATIVE_NAME_SOURCES
        for title in source_titles(metadata.get(column), key)
    ]
    unique: dict[str, str] = {}
    for title in titles:
        unique.setdefault(alias_key(title), " ".join(title.split()))
    return [title for key, title in unique.items() if key]


def compute_search_titles(
    name: str | None, metadata: Mapping[str, Any], fs_name: str | None = None
) -> str:
    """Precompute `Rom.search_titles`: the folded name, filename, then each alias.

    The name comes first, which ranking relies on, and the filename second, so
    the length limit drops aliases before it. Each title is stored as a space,
    the title and `SEARCH_TITLE_SEPARATOR`.

    Args:
        metadata: Each `ALTERNATIVE_NAME_SOURCES` column's value, by column name.
    """
    sep = SEARCH_TITLE_SEPARATOR
    aliases = resolve_alternative_names(metadata)
    folded_name = fold_search_title(name or "")
    value = f"{sep} {folded_name}{sep}"
    seen = {folded_name}
    folded_fs_name = fold_search_title(fs_name or "")
    if folded_fs_name and folded_fs_name not in seen:
        value += f" {folded_fs_name}{sep}"
        seen.add(folded_fs_name)
    for alias in dict.fromkeys(fold_search_title(title) for title in aliases):
        if not alias or alias in seen:
            continue
        entry = f" {alias}{sep}"
        if len(value) + len(entry) > SEARCH_TEXT_MAX_LENGTH:
            continue
        value += entry
    return value


def _ra_achievement_sort_key(achievement: dict[str, Any]) -> tuple[int, int]:
    """Orders achievements by RetroAchievements' "Display Order", ties by id."""
    order = achievement.get("display_order")
    ra_id = achievement.get("ra_id")
    return (
        order if isinstance(order, int) else sys.maxsize,
        ra_id if isinstance(ra_id, int) else sys.maxsize,
    )


if TYPE_CHECKING:
    from models.assets import Save, Screenshot, State
    from models.collection import Collection
    from models.platform import Platform
    from models.recommendation import RomSimilarity
    from models.user import User


class LockableField(enum.StrEnum):
    """A rom column a user can lock, so scans and rematches leave it alone."""

    NAME = "name"
    SUMMARY = "summary"
    COVER = "url_cover"
    SCREENSHOTS = "url_screenshots"
    MANUAL = "url_manual"


class RomFileCategory(enum.StrEnum):
    GAME = "game"
    DLC = "dlc"
    HACK = "hack"
    MANUAL = "manual"
    WALKTHROUGH = "walkthrough"
    PATCH = "patch"
    UPDATE = "update"
    MOD = "mod"
    DEMO = "demo"
    TRANSLATION = "translation"
    PROTOTYPE = "prototype"
    CHEAT = "cheat"
    SOUNDTRACK = "soundtrack"
    SCREENSHOT = "screenshot"


# The `manual_metadata` key holding the rom's media folder overrides, by media type.
MEDIA_OVERRIDES_KEY: Final = "media"


@dataclass(frozen=True)
class RomMediaOverride:
    """A file in the platform's media folders that a rom shows ahead of any provider's."""

    rom_id: int
    media_type: MetadataMediaType
    # Relative to the library root, as `RomFile.full_path` is.
    file_path: str
    file_size_bytes: int
    # The file's mtime, so a scan can tell a replaced file from the recorded one.
    last_modified: float
    # True when the file was uploaded in RomM, false when a scan found it in the folder.
    uploaded: bool

    @property
    def url(self) -> str:
        """Where the file is served from, versioned so a replaced file is refetched."""
        version = int(self.last_modified * 1000)
        return f"/api/roms/{self.rom_id}/media/{self.media_type.value}?ts={version}"

    @classmethod
    def from_json(
        cls, rom_id: int, media_type: MetadataMediaType, entry: Mapping[str, Any]
    ) -> RomMediaOverride:
        return cls(
            rom_id=rom_id,
            media_type=media_type,
            file_path=entry["file_path"],
            file_size_bytes=entry["file_size_bytes"],
            last_modified=entry["last_modified"],
            # An entry without the key could be an upload, so it's treated as one.
            uploaded=entry.get("uploaded", True),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "file_path": self.file_path,
            "file_size_bytes": self.file_size_bytes,
            "last_modified": self.last_modified,
            "uploaded": self.uploaded,
        }


def media_overrides_from(
    rom_id: int, manual_metadata: Mapping[str, Any] | None
) -> dict[MetadataMediaType, RomMediaOverride]:
    """The media folder overrides a rom's `manual_metadata` records, by media type."""
    stored = (manual_metadata or {}).get(MEDIA_OVERRIDES_KEY) or {}
    return {
        media_type: RomMediaOverride.from_json(rom_id, media_type, entry)
        for media_type in MEDIA_FOLDER_TYPES
        if (entry := stored.get(media_type.value))
    }


class SaveTargetLayout(enum.StrEnum):
    FOLDER_EXACT = "folder-exact"
    FOLDER_PREFIX = "folder-prefix"
    FILE_EXACT = "file-exact"
    FILE_PREFIX = "file-prefix"
    FOLDER_SPLIT = "folder-split"


@dataclass(frozen=True)
class RomIdentity:
    """A ROM's platform-native identity, as read from its binary.

    One home for the triple that travels from the scan through to the `Rom`
    columns of the same names.
    """

    title_id: str | None = None
    save_target: str | None = None
    save_target_layout: SaveTargetLayout | None = None

    @classmethod
    def from_rom(cls, rom: "Rom") -> "RomIdentity":
        """The identity a ROM already carries."""
        return cls(
            title_id=rom.title_id,
            save_target=rom.save_target,
            save_target_layout=rom.save_target_layout,
        )

    def as_rom_attrs(self) -> dict[str, Any]:
        """The identity as `Rom` column values, for a scan's attribute merge."""
        return {
            "title_id": self.title_id,
            "save_target": self.save_target,
            "save_target_layout": self.save_target_layout,
        }


class QuickScanRom(NamedTuple):
    """The columns of a ROM that decide whether a quick scan has to refresh it."""

    id: int
    fs_path: str
    fs_name: str
    fs_size_bytes: int
    title_id: str | None
    save_target_layout: SaveTargetLayout | None

    @property
    def full_path(self) -> str:
        return f"{self.fs_path}/{self.fs_name}"


class QuickScanFile(NamedTuple):
    """The columns of a ROM's file that decide whether a quick scan has to refresh it."""

    rom_id: int
    file_path: str
    file_name: str
    file_size_bytes: int
    last_modified: float | None
    md5_hash: str | None
    category: RomFileCategory | None
    title_id: str | None
    converto_read_at: datetime | None
    n64_sha256: str | None
    sigil_features: int | None


# Document-category files (manuals, walkthroughs) share one substrate: a
# RomFile plus an optional RomFileDocMeta sidecar for provenance.
DOCUMENT_CATEGORIES = frozenset({RomFileCategory.MANUAL, RomFileCategory.WALKTHROUGH})


class DocSource(enum.StrEnum):
    """Where a document (manual/walkthrough) came from."""

    UPLOAD = "upload"  # User-uploaded file
    GAMEFAQS = "gamefaqs"  # Fetched from a GameFAQs guide URL
    SCRAPER = "scraper"  # Downloaded by a metadata provider


# Provider ids that name a game rather than a file, so two ROMs sharing any of
# them are one title (regions, revisions, storefront copies). `sibling_roms`,
# the `group_by_meta_id` gallery window and the recommendation surfaces all
# read the groups built from this list (`RomSiblingGroup`).
#
# A field's position is the `provider` code stored in `rom_identity_keys`, so
# the tuple is append-only, and a new provider needs a migration that backfills
# its rows.
IDENTITY_ID_FIELDS: Final[tuple[str, ...]] = (
    "igdb_id",
    "moby_id",
    "ss_id",
    "launchbox_id",
    "ra_id",
    "hasheous_id",
    "tgdb_id",
    "steam_id",
    "flashpoint_id",
    "gog_id",
    "demozoo_id",
    "pouet_id",
    "csdb_id",
)

# The `roms` columns whose change moves a ROM's identity keys.
IDENTITY_KEY_SOURCE_COLUMNS: Final = frozenset({"platform_id", *IDENTITY_ID_FIELDS})

# Wide enough for the longest of those columns (`flashpoint_id`), since
# `rom_identity_keys` holds every provider's id in one column.
IDENTITY_PROVIDER_ID_LENGTH: Final = 100

# The database file at the root of every RPG Maker 2000/2003 game folder.
EASYRPG_GAME_DATABASE: Final = "rpg_rt.ldb"

JSDOS_BUNDLE_EXTENSION: Final = ".jsdos"
# Matches the lowercase name of a Z-machine, Glulx, Hugo or TADS story file. The
# pattern means the same in Python and in every supported database.
IF_STORY_NAME_PATTERN: Final = (
    "[.](z[1-8]|zlb|zblorb|ulx|glb|gblorb|blb|blorb|hex|gam|t3)$"
)


class RomIdentityKey(BaseModel):
    """One row per (ROM, provider it has a match id for), scoped to a platform.

    Two ROMs are the same game when they share a row's (provider, platform,
    provider id), so finding a ROM's versions is an indexed lookup over this
    table rather than an OR of one equality per `IDENTITY_ID_FIELDS` entry
    across the whole of `roms`. `RomSiblingGroup` is built from it.

    Maintained by database triggers on `roms` (migration 0127), so no write path
    has to update it; deletes ride the foreign key's cascade.
    """

    __tablename__ = "rom_identity_keys"

    __table_args__ = (Index("idx_rom_identity_keys_rom_id", "rom_id"),)

    provider: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    platform_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_id: Mapped[str] = mapped_column(
        String(length=IDENTITY_PROVIDER_ID_LENGTH), primary_key=True
    )
    rom_id: Mapped[int] = mapped_column(
        ForeignKey("roms.id", ondelete="CASCADE"), primary_key=True
    )

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class RomSiblingGroup(BaseModel):
    """A ROM's connected component over `rom_identity_keys`, keyed by its lowest id."""

    # Only ROMs with a sibling have a row. `db_rom_handler` maintains the table,
    # since no portable trigger can walk a graph.
    __tablename__ = "rom_sibling_groups"

    __table_args__ = (Index("idx_rom_sibling_groups_group_id", "group_id", "rom_id"),)

    rom_id: Mapped[int] = mapped_column(
        ForeignKey("roms.id", ondelete="CASCADE"), primary_key=True
    )
    group_id: Mapped[int] = mapped_column(Integer, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class SiblingRom(BaseModel):
    """Other files of the same game on the same platform.

    A database view, not a table, over `RomSiblingGroup` self-joined on its
    `group_id`, so it lists every other member of the ROM's group once.
    """

    __tablename__ = "sibling_roms"

    rom_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sibling_rom_id: Mapped[int] = mapped_column(Integer, primary_key=True)


class RomArchiveMember(TypedDict):
    name: str
    size: int
    crc_hash: str
    md5_hash: str
    sha1_hash: str


class LookupHashes(NamedTuple):
    """The hashes a ROM database should be queried with."""

    crc: str | None
    md5: str | None
    sha1: str | None


class RomFile(BaseModel):
    __tablename__ = "rom_files"

    __table_args__ = (
        Index("idx_rom_files_rom_id_category", "rom_id", "category"),
        # Searching the gallery by a hash digest
        Index("idx_rom_files_crc_hash", "crc_hash"),
        Index("idx_rom_files_md5_hash", "md5_hash"),
        Index("idx_rom_files_sha1_hash", "sha1_hash"),
        Index("idx_rom_files_ra_hash", "ra_hash"),
        Index("idx_rom_files_chd_sha1_hash", "chd_sha1_hash"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    rom_id: Mapped[int] = mapped_column(ForeignKey("roms.id", ondelete="CASCADE"))
    file_name: Mapped[str] = mapped_column(String(length=FILE_NAME_MAX_LENGTH))
    file_path: Mapped[str] = mapped_column(String(length=FILE_PATH_MAX_LENGTH))
    file_size_bytes: Mapped[int] = mapped_column(BigInteger(), default=0)
    last_modified: Mapped[float | None] = mapped_column(default=None)
    crc_hash: Mapped[str | None] = mapped_column(String(100))
    md5_hash: Mapped[str | None] = mapped_column(String(100))
    sha1_hash: Mapped[str | None] = mapped_column(String(ROM_SHA1_MAX_LENGTH))
    ra_hash: Mapped[str | None] = mapped_column(String(100))
    chd_sha1_hash: Mapped[str | None] = mapped_column(String(100))
    title_id: Mapped[str | None] = mapped_column(String(length=TITLE_ID_MAX_LENGTH))
    # BigInteger because Switch title versions exceed int32
    title_version: Mapped[int | None] = mapped_column(BigInteger, default=None)
    # When rom-converto last read the file, recognized or not; NULL queues it on the next scan.
    converto_read_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True), default=None
    )
    raw_serial: Mapped[str | None] = mapped_column(
        String(length=TITLE_ID_MAX_LENGTH),
        default=None,
        doc="The serial as the binary spells it (SLUS_201.52), which some emulators name saves after",
    )
    # NULL until sigil reads the file. BigInteger: a u32 bitmask.
    sigil_features: Mapped[int | None] = mapped_column(BigInteger, default=None)
    # Standalone N64 emulators name saves after these; reading them takes the whole ROM.
    n64_header: Mapped[str | None] = mapped_column(
        String(length=TITLE_ID_MAX_LENGTH), default=None
    )
    n64_md5: Mapped[str | None] = mapped_column(String(100), default=None)
    n64_md5_n64: Mapped[str | None] = mapped_column(String(100), default=None)
    n64_sha256: Mapped[str | None] = mapped_column(String(100), default=None)
    n64_gopher64_name: Mapped[str | None] = mapped_column(String(100), default=None)
    xbox_signature_key: Mapped[str | None] = mapped_column(
        String(100),
        default=None,
        doc="The key from the disc that an Xbox game signs its saves with, in hex",
    )
    header_title: Mapped[str | None] = mapped_column(
        String(128),
        default=None,
        doc="The game's name in a Sega disc header, which tells apart games sharing a title id",
    )
    # A Genesis cart's save RAM as its header gives it, which Pizza Boy's saves
    # depend on. The addresses are unsigned 32-bit, which Integer can't hold.
    genesis_ram_type: Mapped[int | None] = mapped_column(BigInteger, default=None)
    genesis_ram_start: Mapped[int | None] = mapped_column(BigInteger, default=None)
    genesis_ram_end: Mapped[int | None] = mapped_column(BigInteger, default=None)
    disc_number: Mapped[int | None] = mapped_column(
        default=None,
        doc="Which disc of its set the file is, from 1, as the disc's own header says",
    )
    disc_count: Mapped[int | None] = mapped_column(
        default=None,
        doc="How many discs the set has, as the disc's own header says",
    )
    playlist_title_ids: Mapped[list[str] | None] = mapped_column(
        CustomJSON(),
        default=None,
        nullable=True,
        doc="Each listed disc's title id, in playlist order, when the file is an .m3u",
    )
    archive_members: Mapped[list[RomArchiveMember] | None] = mapped_column(
        CustomJSON(), default=None, nullable=True
    )
    category: Mapped[RomFileCategory | None] = mapped_column(
        Enum(RomFileCategory), default=None
    )
    missing_from_fs: Mapped[bool] = mapped_column(default=False, nullable=False)

    rom: Mapped[Rom] = relationship(back_populates="files")
    track_meta: Mapped[TrackMeta | None] = relationship(
        back_populates="rom_file",
        uselist=False,
        cascade="all, delete-orphan",
    )
    doc_meta: Mapped[RomFileDocMeta | None] = relationship(
        back_populates="rom_file",
        uselist=False,
        cascade="all, delete-orphan",
    )
    user_states: Mapped[list[RomFileUser]] = relationship(
        back_populates="rom_file",
        cascade="all, delete-orphan",
        lazy="raise",
    )

    @cached_property
    def full_path(self) -> str:
        return f"{self.file_path}/{self.file_name}"

    @cached_property
    def file_name_no_tags(self) -> str:
        from handler.filesystem import fs_rom_handler

        return fs_rom_handler.get_file_name_with_no_tags(self.file_name)

    @cached_property
    def file_name_no_ext(self) -> str:
        from handler.filesystem import fs_rom_handler

        return fs_rom_handler.get_file_name_with_no_extension(self.file_name)

    @cached_property
    def file_extension(self) -> str:
        from handler.filesystem import fs_rom_handler

        return fs_rom_handler.parse_file_extension(self.file_name)

    @cached_property
    def lookup_hashes(self) -> LookupHashes:
        """The hashes to identify this file by against a ROM database.

        Often not the file's own digests: a CHD is indexed by the disc data
        embedded in its header, and a multi-file archive by its largest member
        (the ROM itself, next to readmes and the like). The file's own hashes
        cover the container, which no database holds.
        """
        if self.chd_sha1_hash:
            return LookupHashes(crc=None, md5=None, sha1=self.chd_sha1_hash)

        if self.archive_members:
            largest = max(self.archive_members, key=lambda m: m.get("size") or 0)
            return LookupHashes(
                crc=largest.get("crc_hash"),
                md5=largest.get("md5_hash"),
                sha1=largest.get("sha1_hash"),
            )

        return LookupHashes(crc=self.crc_hash, md5=self.md5_hash, sha1=self.sha1_hash)

    @property
    def listing_order(self) -> tuple[PurePosixPath, str, str]:
        """A folder's own files before its subfolders', each in natural name order."""
        name = self.file_name
        return PurePosixPath(self.file_path), compute_name_sort_key(name), name

    @cached_property
    def is_top_level(self) -> bool:
        # The rom's own file, or a file directly inside the rom's folder
        return self.rom.full_path in (self.full_path, self.file_path)

    def file_name_for_download(self, hidden_folder: bool = False) -> str:
        # This needs a trailing slash in the path to work!
        return self.full_path.replace(
            f"{self.rom.full_path}/", ".hidden/" if hidden_folder else ""
        )

    def __repr__(self) -> str:
        return f"{self.file_name} ({self.id} -> {self.rom_id})"


class TrackMeta(BaseModel):
    __tablename__ = "track_meta"

    __table_args__ = (
        Index("idx_track_meta_rom_id", "rom_id"),
        Index("idx_track_meta_duration", "duration_seconds"),
        Index("idx_track_meta_year", "year"),
        Index("idx_track_meta_artist", "artist"),
        Index("idx_track_meta_album", "album"),
    )

    rom_file_id: Mapped[int] = mapped_column(
        ForeignKey("rom_files.id", ondelete="CASCADE"), primary_key=True
    )
    rom_id: Mapped[int] = mapped_column(ForeignKey("roms.id", ondelete="CASCADE"))
    title: Mapped[str | None] = mapped_column(
        String(length=AUDIO_TAG_MAX_LENGTH), default=None
    )
    artist: Mapped[str | None] = mapped_column(
        String(length=AUDIO_TAG_MAX_LENGTH), default=None
    )
    album: Mapped[str | None] = mapped_column(
        String(length=AUDIO_TAG_MAX_LENGTH), default=None
    )
    genre: Mapped[str | None] = mapped_column(String(length=255), default=None)
    year: Mapped[int | None] = mapped_column(SmallInteger(), default=None)
    track: Mapped[int | None] = mapped_column(SmallInteger(), default=None)
    disc: Mapped[int | None] = mapped_column(SmallInteger(), default=None)
    duration_seconds: Mapped[float | None] = mapped_column(Float(), default=None)
    has_embedded_cover: Mapped[bool] = mapped_column(
        Boolean(), default=False, nullable=False
    )
    cover_path: Mapped[str | None] = mapped_column(String(length=1024), default=None)

    rom_file: Mapped[RomFile] = relationship(back_populates="track_meta")


# Max length for free-text document metadata (author / title).
DOC_META_MAX_LENGTH = 512


class RomFileDocMeta(BaseModel):
    """Provenance sidecar for document-category files (manuals, walkthroughs).

    Only doc-category RomFiles carry a row here, so these fields don't bloat
    every rom_files row. Format is intentionally not stored: it is derived from
    the file extension.
    """

    __tablename__ = "rom_file_doc_meta"

    rom_file_id: Mapped[int] = mapped_column(
        ForeignKey("rom_files.id", ondelete="CASCADE"), primary_key=True
    )
    source: Mapped[DocSource] = mapped_column(
        Enum(DocSource), default=DocSource.UPLOAD, nullable=False
    )
    source_url: Mapped[str | None] = mapped_column(Text, default=None)
    author: Mapped[str | None] = mapped_column(
        String(length=DOC_META_MAX_LENGTH), default=None
    )
    title: Mapped[str | None] = mapped_column(
        String(length=DOC_META_MAX_LENGTH), default=None
    )

    rom_file: Mapped[RomFile] = relationship(back_populates="doc_meta")


class RomFileUser(BaseModel):
    """Per-user reading state for a document-category file.

    Keyed on (rom_file_id, user_id) so one mechanism covers both manuals and
    walkthroughs. `progress` is a 0.0-1.0 scroll fraction; `last_page` tracks
    the page for paginated (PDF) documents.
    """

    __tablename__ = "rom_file_user"

    __table_args__ = (
        UniqueConstraint("rom_file_id", "user_id", name="unique_rom_file_user"),
        Index("idx_rom_file_user", "rom_file_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    rom_file_id: Mapped[int] = mapped_column(
        ForeignKey("rom_files.id", ondelete="CASCADE")
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    progress: Mapped[float] = mapped_column(Float(), default=0.0, nullable=False)
    last_page: Mapped[int | None] = mapped_column(Integer(), default=None)
    finished: Mapped[bool] = mapped_column(default=False, nullable=False)
    last_read_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    rom_file: Mapped[RomFile] = relationship(
        lazy="joined", back_populates="user_states"
    )
    user: Mapped[User] = relationship(lazy="joined")


class RomMetadata(BaseModel):
    __tablename__ = "roms_metadata"

    rom_id: Mapped[int] = mapped_column(
        ForeignKey("roms.id", ondelete="CASCADE"), primary_key=True
    )

    genres: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    franchises: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    collections: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    companies: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    publishers: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    developers: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    game_modes: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    age_ratings: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    # IGDB-only descriptors: community tags plus the curated theme and
    # viewpoint lists, more specific about how a game plays than genre.
    keywords: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    themes: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    player_perspectives: Mapped[list[str] | None] = mapped_column(
        CustomJSON(), default=[]
    )
    player_count: Mapped[str | None] = mapped_column(String(length=100))
    first_release_date: Mapped[int | None] = mapped_column(BigInteger(), default=None)
    average_rating: Mapped[float | None] = mapped_column(default=None)
    # Votes behind `average_rating`; zero where no provider reported one.
    rating_count: Mapped[int | None] = mapped_column(BigInteger(), default=0)

    rom: Mapped[Rom] = relationship(lazy="joined", back_populates="metadatum")

    @property
    def primary_developer(self) -> str | None:
        """Developer for exporters, falling back to the pre-split companies ordering."""
        companies = self.companies or []
        return next(iter(self.developers or companies[:1]), None)

    @property
    def primary_publisher(self) -> str | None:
        """Publisher for exporters, falling back to the pre-split companies ordering."""
        companies = self.companies or []
        return next(iter(self.publishers or companies[1:2]), None)


class RomFacets(BaseModel):
    """Narrow mirror of the per-ROM values that back the filter dropdowns.

    The same values live on `roms` (as STORED generated columns, plus the
    region/language/tag columns), but those rows also carry the raw provider
    metadata blobs, so aggregating them reads the whole multi-gigabyte table.
    This table holds a few MB of the same data and is kept in sync by triggers
    on `roms`, so no write path has to remember to update it.
    """

    __tablename__ = "roms_facets"

    __table_args__ = (Index("idx_roms_facets_platform_id", "platform_id"),)

    rom_id: Mapped[int] = mapped_column(
        ForeignKey("roms.id", ondelete="CASCADE"), primary_key=True
    )
    platform_id: Mapped[int] = mapped_column(Integer(), nullable=False)

    genres: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    franchises: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    collections: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    companies: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    publishers: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    developers: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    game_modes: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    age_ratings: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    keywords: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    themes: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    player_perspectives: Mapped[list[str] | None] = mapped_column(
        CustomJSON(), default=[]
    )
    player_count: Mapped[str | None] = mapped_column(String(length=100))
    regions: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    languages: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    tags: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    release_types: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])

    # Provider match ids, mirrored so the Server Stats coverage breakdown counts
    # them here instead of scanning `roms`. A populated column means a match.
    igdb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    ss_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    moby_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    launchbox_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    ra_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    hasheous_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    tgdb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    flashpoint_id: Mapped[str | None] = mapped_column(String(length=100), default=None)
    hltb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    demozoo_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    pouet_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    csdb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    steam_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    gog_id: Mapped[int | None] = mapped_column(BigInteger(), default=None)
    arcadedb_id: Mapped[str | None] = mapped_column(
        String(length=ARCADEDB_ID_MAX_LENGTH), default=None
    )
    ifdb_id: Mapped[str | None] = mapped_column(
        String(length=IFDB_ID_MAX_LENGTH), default=None
    )
    gamelist_id: Mapped[str | None] = mapped_column(String(length=100), default=None)
    libretro_id: Mapped[str | None] = mapped_column(String(length=64), default=None)
    min_age: Mapped[int | None] = mapped_column(Integer(), default=None)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class RomSearch(BaseModel):
    """`Rom.search_titles` for the gallery search, copied by triggers on `roms`."""

    __tablename__ = "roms_search"

    rom_id: Mapped[int] = mapped_column(
        ForeignKey("roms.id", ondelete="CASCADE"), primary_key=True
    )
    titles: Mapped[str] = mapped_column(ExactText(), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class RomVisibility(NamedTuple):
    """The columns a ROM's visibility check reads, without a full `Rom`."""

    id: int
    platform_id: int
    min_age: int | None


class RomVisibilityLabel(NamedTuple):
    """`RomVisibility` plus the name pair the file-delete routes log."""

    id: int
    platform_id: int
    min_age: int | None
    name: str | None
    fs_name: str


class RomInstallTarget(NamedTuple):
    """`RomVisibility` plus what a device install request is checked against."""

    id: int
    platform_id: int
    min_age: int | None
    platform_slug: str
    missing_from_fs: bool


class RomDeletionTarget(NamedTuple):
    """The columns the bulk-delete route reads off one rom, and no relations."""

    id: int
    platform_id: int
    min_age: int | None
    name: str | None
    fs_name: str
    fs_path: str
    platform_slug: str
    platform_name: str
    platform_custom_name: str | None

    @property
    def platform_display_name(self) -> str:
        return self.platform_custom_name or self.platform_name

    @property
    def fs_resources_path(self) -> str:
        return rom_fs_resources_path(self.platform_id, self.id)


def rom_fs_resources_path(platform_id: int, id: int) -> str:
    """Resources subfolder a rom's artwork and documents are written to."""
    return f"roms/{platform_id}/{id}"


# Steam names an icon by a content hash, or by a developer-chosen file name.
_STEAM_ICON_FILENAME = re.compile(r"[\w-]+\.(?:jpe?g|png|gif)", re.IGNORECASE)


def steam_achievement_icon_path(
    platform_id: int, rom_id: int, icon_file: object
) -> str | None:
    """Where a Steam achievement icon is stored, or None for an unusable name."""
    if not isinstance(icon_file, str) or not _STEAM_ICON_FILENAME.fullmatch(icon_file):
        return None
    return (
        f"{rom_fs_resources_path(platform_id, rom_id)}/steam/achievements/{icon_file}"
    )


class Rom(BaseModel):
    __tablename__ = "roms"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    igdb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    sgdb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    moby_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    ss_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    ra_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    launchbox_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    hasheous_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    tgdb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    flashpoint_id: Mapped[str | None] = mapped_column(String(length=100), default=None)
    hltb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    demozoo_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    pouet_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    csdb_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    steam_id: Mapped[int | None] = mapped_column(Integer(), default=None)
    gog_id: Mapped[int | None] = mapped_column(BigInteger(), default=None)
    arcadedb_id: Mapped[str | None] = mapped_column(
        String(length=ARCADEDB_ID_MAX_LENGTH), default=None
    )
    ifdb_id: Mapped[str | None] = mapped_column(
        String(length=IFDB_ID_MAX_LENGTH), default=None
    )
    gamelist_id: Mapped[str | None] = mapped_column(String(length=100), default=None)
    libretro_id: Mapped[str | None] = mapped_column(String(length=64), default=None)

    __table_args__ = (
        # A custom library structure can hold the same file name in two folders,
        # so the whole path is the identity. Indexed through its digest because
        # fs_path + fs_name is 5804 bytes, over InnoDB's 3072-byte key limit.
        Index(
            "idx_roms_platform_id_full_path_hash",
            "platform_id",
            "full_path_hash",
            unique=True,
        ),
        # The digest is opaque to a range scan, so the scan loop's
        # (platform_id, fs_name) batch lookup needs an index of its own.
        Index("idx_roms_platform_id_fs_name", "platform_id", "fs_name"),
        Index("idx_roms_fs_name_no_ext", "fs_name_no_ext"),
        # Covers the group_by_meta_id dedup window, which reads only these
        # columns, so the index has to carry every one of them: a single
        # missing column (flashpoint_id or fs_name_no_ext, the window's
        # partition tail and sort tiebreaker) drops the plan to a full scan of
        # the wide roms row, JSON metadata blobs included.
        Index(
            "idx_roms_sibling_cover",
            "platform_id",
            "igdb_id",
            "moby_id",
            "ss_id",
            "launchbox_id",
            "ra_id",
            "hasheous_id",
            "tgdb_id",
            "flashpoint_id",
            "steam_id",
            "fs_name_no_ext",
            "generated_primary_region",
            "id",
            *ROM_RANGE_COLUMNS,
        ),
        Index("idx_roms_platform_fs_size", "platform_id", "fs_size_bytes"),
        # Covers a platform's age-hidden totals; InnoDB appends `id` for direct hides.
        Index("idx_roms_platform_min_age", "platform_id", "min_age", "fs_size_bytes"),
        # The remaining gallery sorts, each paired with the `id` tiebreak the
        # gallery orders by; the key alone would not match its ORDER BY.
        Index("idx_roms_platform_id_sorted", "platform_id", "id"),
        Index("idx_roms_fs_size_bytes_sorted", "fs_size_bytes", "id"),
        Index("idx_roms_created_at_sorted", "created_at", "id"),
        Index("idx_roms_missing_from_fs", "missing_from_fs", "name_sort_key"),
        Index(
            "idx_roms_platform_name_sort_key",
            "platform_id",
            "name_sort_key",
            "id",
            *ROM_RANGE_COLUMNS,
        ),
        # The flag first and the name sort key next let `is_physical` read only the index.
        Index("idx_roms_is_physical", "is_physical", "name_sort_key", "id"),
        Index("idx_roms_name", "name"),
        # The platform and range columns let a filtered name sort read only the index.
        Index(
            "idx_roms_name_sort_key",
            "name_sort_key",
            "id",
            "platform_id",
            *ROM_RANGE_COLUMNS,
        ),
        # Gallery sorts from ROM_METADATA_ORDER_COLUMNS. The value index serves the range
        # filters, with `id` before the name sort key; `_sort` serves the ascending sort.
        Index(
            "idx_roms_generated_first_release_date",
            "generated_first_release_date",
            "id",
            "name_sort_key",
        ),
        Index(
            "idx_roms_generated_first_release_date_sort",
            "generated_first_release_date_unset",
            "generated_first_release_date",
            "id",
        ),
        Index(
            "idx_roms_generated_average_rating",
            "generated_average_rating",
            "id",
            "name_sort_key",
        ),
        Index(
            "idx_roms_generated_average_rating_sort",
            "generated_average_rating_unset",
            "generated_average_rating",
            "id",
        ),
        Index("idx_roms_generated_player_count", "generated_player_count"),
        Index("idx_roms_igdb_id", "igdb_id"),
        Index("idx_roms_moby_id", "moby_id"),
        Index("idx_roms_ss_id", "ss_id"),
        Index("idx_roms_ra_id", "ra_id", "id", "name_sort_key"),
        Index("idx_roms_sgdb_id", "sgdb_id"),
        Index("idx_roms_launchbox_id", "launchbox_id"),
        Index("idx_roms_hasheous_id", "hasheous_id"),
        Index("idx_roms_tgdb_id", "tgdb_id"),
        Index("idx_roms_flashpoint_id", "flashpoint_id"),
        Index("idx_roms_hltb_id", "hltb_id"),
        Index(
            "idx_roms_hltb_main_story",
            "generated_hltb_main_story",
            "id",
            "name_sort_key",
        ),
        Index(
            "idx_roms_generated_hltb_main_story_sort",
            "generated_hltb_main_story_unset",
            "generated_hltb_main_story",
            "id",
        ),
        Index("idx_roms_demozoo_id", "demozoo_id"),
        Index("idx_roms_pouet_id", "pouet_id"),
        Index("idx_roms_csdb_id", "csdb_id"),
        Index("idx_roms_steam_id", "steam_id"),
        Index("idx_roms_gog_id", "gog_id"),
        Index("idx_roms_arcadedb_id", "arcadedb_id"),
        Index("idx_roms_ifdb_id", "ifdb_id"),
        Index("idx_roms_gamelist_id", "gamelist_id"),
        Index("idx_roms_libretro_id", "libretro_id"),
        Index("idx_roms_title_id", "title_id"),
        # Searching the gallery by a hash digest
        Index("idx_roms_crc_hash", "crc_hash"),
        Index("idx_roms_md5_hash", "md5_hash"),
        Index("idx_roms_sha1_hash", "sha1_hash"),
        Index("idx_roms_ra_hash", "ra_hash"),
        Index("ix_roms_updated_at", "updated_at"),
    )

    fs_name: Mapped[str] = mapped_column(String(length=FILE_NAME_MAX_LENGTH))
    fs_name_no_tags: Mapped[str] = mapped_column(String(length=FILE_NAME_MAX_LENGTH))
    fs_name_no_ext: Mapped[str] = mapped_column(String(length=FILE_NAME_MAX_LENGTH))
    fs_extension: Mapped[str] = mapped_column(String(length=FILE_EXTENSION_MAX_LENGTH))
    fs_path: Mapped[str] = mapped_column(String(length=FILE_PATH_MAX_LENGTH))
    full_path_hash: Mapped[str] = mapped_column(String(length=FULL_PATH_HASH_LENGTH))
    fs_size_bytes: Mapped[int] = mapped_column(BigInteger(), default=0)

    name: Mapped[str | None] = mapped_column(String(length=ROM_NAME_MAX_LENGTH))
    name_sort_key: Mapped[str | None] = mapped_column(
        String(length=NAME_SORT_KEY_MAX_LENGTH), default=None
    )
    # Set by whoever writes a key on purpose; a derived key follows `name`.
    name_sort_key_custom: Mapped[bool] = mapped_column(
        default=False, server_default=false(), nullable=False
    )
    slug: Mapped[str | None] = mapped_column(String(length=400))
    summary: Mapped[str | None] = mapped_column(Text)
    igdb_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    moby_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    ss_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    sgdb_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    ra_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    launchbox_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    hasheous_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    flashpoint_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    hltb_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    demozoo_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    pouet_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    csdb_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    steam_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    gog_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    arcadedb_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    ifdb_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    gamelist_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )
    manual_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        CustomJSON(), default=dict
    )

    # Read-only slice of the stored generated columns from the `roms_metadata` view
    generated_first_release_date: Mapped[int | None] = mapped_column(
        BigInteger(),
        nullable=True,
        server_default=FetchedValue(),
        server_onupdate=FetchedValue(),
    )
    generated_average_rating: Mapped[float | None] = mapped_column(
        Float(),
        nullable=True,
        server_default=FetchedValue(),
        server_onupdate=FetchedValue(),
    )
    generated_player_count: Mapped[str | None] = mapped_column(
        String(length=100),
        nullable=True,
        server_default=FetchedValue(),
        server_onupdate=FetchedValue(),
    )
    # Seconds, as HowLongToBeat reports them.
    generated_hltb_main_story: Mapped[int | None] = mapped_column(
        BigInteger(),
        nullable=True,
        server_default=FetchedValue(),
        server_onupdate=FetchedValue(),
    )

    # The ascending gallery sort leads with these so unset metadata lands last
    # off an index. `nullable=True` matches the DDL, which MariaDB forces by
    # taking no NOT NULL on a generated column; `IS NULL` never yields NULL, so
    # the values themselves are always `bool`.
    generated_first_release_date_unset: Mapped[bool] = mapped_column(
        Boolean(),
        nullable=True,
        server_default=FetchedValue(),
        server_onupdate=FetchedValue(),
    )
    generated_average_rating_unset: Mapped[bool] = mapped_column(
        Boolean(),
        nullable=True,
        server_default=FetchedValue(),
        server_onupdate=FetchedValue(),
    )
    generated_hltb_main_story_unset: Mapped[bool] = mapped_column(
        Boolean(),
        nullable=True,
        server_default=FetchedValue(),
        server_onupdate=FetchedValue(),
    )

    # A plain Text would turn an explicit None into the default when inserted.
    path_cover_s: Mapped[str | None] = mapped_column(
        Text().evaluates_none(), default=""
    )
    path_cover_l: Mapped[str | None] = mapped_column(
        Text().evaluates_none(), default=""
    )
    url_cover: Mapped[str | None] = mapped_column(
        Text, default="", doc="URL to cover image stored in IGDB"
    )

    path_manual: Mapped[str | None] = mapped_column(Text().evaluates_none(), default="")
    url_manual: Mapped[str | None] = mapped_column(
        Text, default="", doc="URL to manual stored in ScreenScraper"
    )

    path_screenshots: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    url_screenshots: Mapped[list[str] | None] = mapped_column(
        CustomJSON(), default=[], doc="URLs to screenshots stored in IGDB"
    )

    locked_fields: Mapped[list[str] | None] = mapped_column(
        CustomJSON(),
        default=[],
        doc="The `LockableField`s a user owns, which scans and rematches leave alone",
    )

    revision: Mapped[str | None] = mapped_column(String(length=100))
    version: Mapped[str | None] = mapped_column(String(length=100))
    regions: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    languages: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    tags: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])
    # `ReleaseType` values, recomputed by `compute_release_types` on every write.
    release_types: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=[])

    # STORED generated column over regions[0], carried by idx_roms_sibling_cover
    # so the dedup window can rank regions without reading the JSON.
    generated_primary_region: Mapped[str | None] = mapped_column(
        String(length=50),
        nullable=True,
        server_default=FetchedValue(),
        server_onupdate=FetchedValue(),
    )
    # The folded name, filename and aliases, kept by `compute_search_titles` on
    # every write. `roms_search` copies it for the gallery search.
    search_titles: Mapped[str | None] = mapped_column(Text(), deferred=True)
    # The strictest age any of the ROM's ratings sets, kept by `compute_min_age`
    # on every write; NULL when unrated. Visibility rules compare against it.
    min_age: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    # The provider column whose genres `generated_genres` tries first after the
    # manual ones, kept by `compute_genre_source` on every write and scan.
    genre_source: Mapped[str | None] = mapped_column(
        String(length=GENRE_SOURCE_MAX_LENGTH), default=None
    )

    crc_hash: Mapped[str | None] = mapped_column(String(length=100))
    md5_hash: Mapped[str | None] = mapped_column(String(length=100))
    sha1_hash: Mapped[str | None] = mapped_column(String(length=100))
    ra_hash: Mapped[str | None] = mapped_column(String(length=100))
    title_id: Mapped[str | None] = mapped_column(
        String(length=TITLE_ID_MAX_LENGTH),
        doc="Platform-native identity read from the ROM binary, normalized (0100ABCD12340000, SLUS-20152)",
    )
    save_target: Mapped[str | None] = mapped_column(
        String(length=TITLE_ID_MAX_LENGTH),
        doc="On-disk name an emulator gives this game's saves; a file stem, a folder, or a nested path",
    )
    save_target_layout: Mapped[SaveTargetLayout | None] = mapped_column(
        Enum(SaveTargetLayout),
        default=None,
        doc="How to apply save_target: one folder, a folder prefix, a file prefix, or a nested path",
    )

    missing_from_fs: Mapped[bool] = mapped_column(default=False, nullable=False)

    # Physical games are manually-added rows with no file on disk; they carry the
    # same metadata as digital ROMs but must never be flagged missing or cleaned up.
    is_physical: Mapped[bool] = mapped_column(default=False, nullable=False)
    upc: Mapped[str | None] = mapped_column(String(length=UPC_MAX_LENGTH), default=None)
    # A game RomM only has metadata for: owned in a store library, or not owned yet.
    is_metadata_only: Mapped[bool] = mapped_column(default=False, nullable=False)

    platform_id: Mapped[int] = mapped_column(
        ForeignKey("platforms.id", ondelete="CASCADE")
    )

    platform: Mapped[Platform] = relationship(lazy="joined", back_populates="roms")
    sibling_roms: Mapped[list[Rom]] = relationship(
        secondary="sibling_roms",
        primaryjoin="Rom.id == SiblingRom.rom_id",
        secondaryjoin="Rom.id == SiblingRom.sibling_rom_id",
        lazy="raise",
    )
    files: Mapped[list[RomFile]] = relationship(lazy="raise", back_populates="rom")
    saves: Mapped[list[Save]] = relationship(lazy="raise", back_populates="rom")
    states: Mapped[list[State]] = relationship(lazy="raise", back_populates="rom")
    screenshots: Mapped[list[Screenshot]] = relationship(
        lazy="raise", back_populates="rom"
    )
    rom_users: Mapped[list[RomUser]] = relationship(lazy="raise", back_populates="rom")
    notes: Mapped[list[RomNote]] = relationship(lazy="raise", back_populates="rom")
    metadatum: Mapped[RomMetadata] = relationship(
        lazy="joined", back_populates="rom", uselist=False
    )
    collections: Mapped[list[Collection]] = relationship(
        "Collection",
        secondary="collections_roms",
        collection_class=set,
        lazy="raise",
        back_populates="roms",
    )
    similar_roms: Mapped[list[RomSimilarity]] = relationship(
        "RomSimilarity",
        foreign_keys="RomSimilarity.rom_id",
        lazy="raise",
        back_populates="rom",
        passive_deletes=True,
    )

    @property
    def media_overrides(self) -> list[RomMediaOverride]:
        """The media folder files the rom shows ahead of any provider's."""
        return list(media_overrides_from(self.id, self.manual_metadata).values())

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._is_identifying = False

    @validates("name", "name_sort_key")
    def _sync_name_sort_key(self, key: str, value: str | None) -> str | None:
        """Keep the indexed `name_sort_key` in sync with `name`"""
        if key == "name_sort_key":
            # A key that is set explicitly sorts as given, leading article included.
            if value:
                return compute_name_sort_key(value, articles=())
            return compute_name_sort_key(self.name)

        if not self.name_sort_key_custom:
            self.name_sort_key = compute_name_sort_key(value)

        return value

    @validates("fs_name", "fs_path")
    def _sync_fs_derived_columns(self, key: str, value: str) -> str:
        """Derive the stored `fs_name_no_tags` / `fs_name_no_ext` /
        `fs_extension` / `full_path_hash` columns from the file's name and path.

        Fires on attribute set (ORM construction and mutation) only. Bulk
        `update()` statements bypass the ORM and set these explicitly (see
        `update_rom`).
        """
        # `full_path` caches the two halves joined, so it cannot survive a set.
        self.__dict__.pop("full_path", None)

        # The hook runs before the value lands, so the digest reads the incoming
        # half rather than the stale one on the instance.
        if key == "fs_path":
            self.full_path_hash = compute_full_path_hash(value, self.fs_name)
            return value

        parts = compute_file_name_parts(value)
        self.fs_name_no_tags = parts.no_tags
        self.fs_name_no_ext = parts.no_ext
        self.fs_extension = parts.extension
        self.full_path_hash = compute_full_path_hash(self.fs_path, value)
        return value

    @property
    def platform_slug(self) -> str:
        return self.platform.slug

    @property
    def platform_fs_slug(self) -> str:
        return self.platform.fs_slug

    @property
    def platform_custom_name(self) -> str | None:
        return self.platform.custom_name

    @property
    def platform_display_name(self) -> str:
        return self.platform.custom_name or self.platform.name

    @cached_property
    def full_path(self) -> str:
        return f"{self.fs_path}/{self.fs_name}"

    @cached_property
    def has_manual(self) -> bool:
        return bool(self.path_manual)

    @declared_attr
    def has_soundtrack(cls) -> Mapped[bool]:
        return column_property(
            select(RomFile.id)
            .where(
                and_(
                    RomFile.rom_id == cls.id,
                    RomFile.category == RomFileCategory.SOUNDTRACK,
                )
            )
            .correlate_except(RomFile)
            .exists()
            .select()
            .scalar_subquery(),
            deferred=True,
        )

    @cached_property
    def merged_screenshots(self) -> list[str]:
        if self.path_screenshots:
            return [f"{FRONTEND_RESOURCES_PATH}/{s}" for s in self.path_screenshots]

        return []

    if TYPE_CHECKING:
        # Defined out-of-line at module scope via column_property
        multi_file: Mapped[bool]
        top_level_file_count: Mapped[int]
        is_easyrpg_game: Mapped[bool]
        has_jsdos_bundle: Mapped[bool]
        has_if_story: Mapped[bool]

    @property
    def has_simple_single_file(self) -> bool:
        return not self.multi_file and self.top_level_file_count == 1

    @property
    def has_nested_single_file(self) -> bool:
        return self.multi_file and self.top_level_file_count == 1

    @property
    def has_multiple_files(self) -> bool:
        return self.top_level_file_count > 1

    @property
    def fs_resources_path(self) -> str:
        return rom_fs_resources_path(self.platform_id, self.id)

    @property
    def path_cover_small(self) -> str:
        return (
            f"{FRONTEND_RESOURCES_PATH}/{self.path_cover_s}?ts={self.updated_at}"
            if self.path_cover_s
            else ""
        )

    @property
    def path_cover_large(self) -> str:
        return (
            f"{FRONTEND_RESOURCES_PATH}/{self.path_cover_l}?ts={self.updated_at}"
            if self.path_cover_l
            else ""
        )

    @property
    def path_video(self) -> str | None:
        return (
            (self.ss_metadata or {}).get("video_path")
            or (self.ss_metadata or {}).get("video_normalized_path")
            or (self.gamelist_metadata or {}).get("video_path")
            or (self.launchbox_metadata or {}).get("video_path")
        )

    def is_field_locked(self, field: str) -> bool:
        """Whether the user locked this field, so scans and rematches must leave it unchanged."""
        return field in (self.locked_fields or [])

    def locked_fields_with(self, field: str) -> list[str]:
        """This rom's locks plus ``field``, for handing to an update."""
        return sorted({*(self.locked_fields or []), field})

    def locked_fields_without(self, field: str) -> list[str]:
        """This rom's locks minus ``field``, for handing to an update."""
        return sorted({*(self.locked_fields or [])} - {field})

    @property
    def is_unidentified(self) -> bool:
        return not self.is_identified

    @property
    def is_identified(self) -> bool:
        return any(
            getattr(self, column.key) for column in METADATA_SOURCE_COLUMNS.values()
        )

    @property
    def never_has_file(self) -> bool:
        """Whether this row stands for a game with no file at all."""
        return self.is_physical or self.is_metadata_only

    @property
    def has_file_on_disk(self) -> bool:
        """Whether a readable file backs this rom.

        False for two different reasons that every file-dependent surface
        (download, playback, the ES-DE and Pegasus exporters, the device feeds)
        needs to treat alike: a physical or metadata-only game never had a file,
        and a missing one no longer does.
        """
        return not self.never_has_file and not self.missing_from_fs

    def has_m3u_file(self) -> bool:
        """Whether the base game's discs come with their own .m3u playlist."""
        # utils.m3u imports this module.
        from utils.m3u import has_playlist, playlist_set

        return has_playlist(playlist_set(self.files))

    # Metadata fields
    @property
    def youtube_video_id(self) -> str | None:
        """The blobs are client-writable, so validate on read, not on scan."""
        for blob in (
            self.igdb_metadata,
            self.launchbox_metadata,
            self.demozoo_metadata,
            self.pouet_metadata,
            self.gog_metadata,
        ):
            video_id = valid_youtube_id(blob.get("youtube_video_id")) if blob else None
            if video_id:
                return video_id
        return None

    @property
    def alternative_names(self) -> list[str]:
        """Every title `resolve_alternative_names` finds, but the displayed name."""
        name_key = alias_key(self.name or "")
        return [
            title
            for title in resolve_alternative_names(alternative_name_metadata(self))
            if alias_key(title) != name_key
        ]

    @cached_property
    def merged_ra_metadata(self) -> dict[str, Any] | None:
        if not self.ra_metadata or "achievements" not in self.ra_metadata:
            return self.ra_metadata
        # New dicts keep the stored badge paths relative for the filesystem.
        # The provider keys achievements by id, so the stored order is arbitrary.
        achievements = [
            {
                **achievement,
                "badge_path_lock": f"{FRONTEND_RESOURCES_PATH}/{achievement['badge_path_lock']}",
                "badge_path": f"{FRONTEND_RESOURCES_PATH}/{achievement['badge_path']}",
            }
            for achievement in sorted(
                self.ra_metadata["achievements"], key=_ra_achievement_sort_key
            )
        ]
        return {**self.ra_metadata, "achievements": achievements}

    @cached_property
    def merged_steam_metadata(self) -> dict[str, Any] | None:
        if not self.steam_metadata:
            return self.steam_metadata
        # `raw_steam_metadata` stores any JSON object, so the shape is not given.
        stored = self.steam_metadata.get("achievements")
        if not isinstance(stored, list):
            return self.steam_metadata

        def resource_url(icon_file: object) -> str | None:
            path = steam_achievement_icon_path(self.platform_id, self.id, icon_file)
            return f"{FRONTEND_RESOURCES_PATH}/{path}" if path else None

        achievements = [
            {
                **achievement,
                "icon_path": resource_url(achievement.get("icon_file")),
                "icon_gray_path": resource_url(achievement.get("icon_gray_file")),
            }
            for achievement in stored
            if isinstance(achievement, Mapping)
        ]
        return {**self.steam_metadata, "achievements": achievements}

    # Used only during scan process
    @property
    def is_identifying(self) -> bool:
        return self._is_identifying or False

    @is_identifying.setter
    def is_identifying(self, value: bool) -> None:
        self._is_identifying = value

    def __repr__(self) -> str:
        return f"{self.fs_name} ({self.id})"


# Correlated scalar subqueries against rom_files, deferred and opt-in via `undefer`
# Revisit (real columns, JOIN/aggregate, or added indexes) if gallery latency regresses
_rom_full_path = func.concat(Rom.fs_path, "/", Rom.fs_name)

# `RomFile.is_top_level` in SQL.
TOP_LEVEL_FILE_CLAUSE = or_(
    func.concat(RomFile.file_path, "/", RomFile.file_name) == _rom_full_path,
    RomFile.file_path == _rom_full_path,
)


def _rom_has_present_file(*criteria: ColumnElement[bool]) -> ScalarSelect[bool]:
    """Whether the rom has a file on disk matching every one of `criteria`."""
    return (
        select(RomFile.id)
        .where(RomFile.rom_id == Rom.id, RomFile.missing_from_fs.is_(False), *criteria)
        .correlate_except(RomFile)
        .exists()
        .select()
        .scalar_subquery()
    )


Rom.multi_file = column_property(
    select(RomFile.id)
    .where(
        and_(
            RomFile.rom_id == Rom.id,
            RomFile.file_path != Rom.fs_path,
        )
    )
    .correlate_except(RomFile)
    .exists()
    .select()
    .scalar_subquery(),
    deferred=True,
)

Rom.top_level_file_count = column_property(
    select(func.count(RomFile.id))
    .where(and_(RomFile.rom_id == Rom.id, TOP_LEVEL_FILE_CLAUSE))
    .correlate_except(RomFile)
    .scalar_subquery(),
    deferred=True,
)

Rom.is_easyrpg_game = column_property(
    _rom_has_present_file(
        RomFile.file_path == _rom_full_path,
        func.lower(RomFile.file_name) == EASYRPG_GAME_DATABASE,
    ),
    deferred=True,
)

Rom.has_jsdos_bundle = column_property(
    _rom_has_present_file(
        TOP_LEVEL_FILE_CLAUSE,
        func.lower(RomFile.file_name).like(f"%{JSDOS_BUNDLE_EXTENSION}"),
    ),
    deferred=True,
)

Rom.has_if_story = column_property(
    _rom_has_present_file(
        TOP_LEVEL_FILE_CLAUSE,
        func.lower(RomFile.file_name).regexp_match(IF_STORY_NAME_PATTERN),
    ),
    deferred=True,
)


def rom_without_file() -> ColumnElement[bool]:
    """Matches rows that never had a file: physical games and metadata-only ones."""
    return or_(Rom.is_physical.is_(True), Rom.is_metadata_only.is_(True))


def rom_has_file_on_disk() -> ColumnElement[bool]:
    """Matches rows a readable file backs, as `Rom.has_file_on_disk` does in Python."""
    return and_(not_(rom_without_file()), Rom.missing_from_fs.is_(False))


def apply_file_stats(rom: Rom, files: Sequence[RomFile]) -> None:
    """Fill the deferred file-stat columns from an already-loaded file list."""
    top_level = [f for f in files if rom.full_path in (f.full_path, f.file_path)]
    set_committed_value(
        rom, "multi_file", any(f.file_path != rom.fs_path for f in files)
    )
    set_committed_value(rom, "top_level_file_count", len(top_level))
    set_committed_value(
        rom,
        "has_soundtrack",
        any(f.category == RomFileCategory.SOUNDTRACK for f in files),
    )
    set_committed_value(
        rom,
        "is_easyrpg_game",
        any(
            f.file_path == rom.full_path
            and f.file_name.lower() == EASYRPG_GAME_DATABASE
            and not f.missing_from_fs
            for f in files
        ),
    )
    set_committed_value(
        rom,
        "has_jsdos_bundle",
        any(
            f.file_name.lower().endswith(JSDOS_BUNDLE_EXTENSION)
            and not f.missing_from_fs
            for f in top_level
        ),
    )
    set_committed_value(
        rom,
        "has_if_story",
        any(
            re.search(IF_STORY_NAME_PATTERN, f.file_name.lower())
            and not f.missing_from_fs
            for f in top_level
        ),
    )


SEARCH_TITLE_COLUMNS = (
    "name",
    "fs_name",
    *(column for column, _ in ALTERNATIVE_NAME_SOURCES),
)

# What `RomVisibility` holds and the loaders feeding a visibility check select.
ROM_VISIBILITY_COLUMNS = (Rom.id, Rom.platform_id, Rom.min_age)


def alternative_name_metadata(rom: Rom) -> dict[str, Any]:
    """Each `ALTERNATIVE_NAME_SOURCES` column's current value, by column name."""
    return {column: getattr(rom, column) for column, _ in ALTERNATIVE_NAME_SOURCES}


def rom_search_titles(rom: Rom) -> str:
    """`compute_search_titles` over the ROM's current name, filename and metadata."""
    return compute_search_titles(
        rom.name, alternative_name_metadata(rom), fs_name=rom.fs_name
    )


# (column, the columns it is computed from, how) for the columns the mapper events
# keep in sync, which a bulk UPDATE has to recompute itself.
DERIVED_ROM_COLUMNS: tuple[
    tuple[str, tuple[str, ...], Callable[[Mapping[str, Any]], Any]], ...
] = (
    ("min_age", MIN_AGE_SOURCE_COLUMNS, compute_min_age),
    ("release_types", RELEASE_TYPE_SOURCE_COLUMNS, compute_release_types),
    ("genre_source", GENRE_SOURCE_COLUMNS, compute_genre_source),
)

DERIVED_SOURCE_COLUMNS = (
    *SEARCH_TITLE_COLUMNS,
    *(column for _, sources, _ in DERIVED_ROM_COLUMNS for column in sources),
)


def compute_derived_columns(values: Mapping[str, Any]) -> dict[str, Any]:
    """The columns a ROM insert derives from its own values.

    Args:
        values: Each `DERIVED_SOURCE_COLUMNS` column's value, by column name.
    """
    return {
        "search_titles": compute_search_titles(
            values.get("name"), values, fs_name=values.get("fs_name")
        ),
        **{target: compute(values) for target, _, compute in DERIVED_ROM_COLUMNS},
    }


@event.listens_for(Rom, "before_insert")
def _set_derived_columns(_mapper: Any, _connection: Any, rom: Rom) -> None:
    values = {column: getattr(rom, column) for column in DERIVED_SOURCE_COLUMNS}
    for column, value in compute_derived_columns(values).items():
        setattr(rom, column, value)


@event.listens_for(Rom, "before_update")
def _refresh_search_titles(_mapper: Any, _connection: Any, rom: Rom) -> None:
    state = inspect(rom)
    if any(
        state.attrs[column].history.has_changes() for column in SEARCH_TITLE_COLUMNS
    ):
        rom.search_titles = rom_search_titles(rom)


@event.listens_for(Rom, "before_update")
def _refresh_derived_columns(_mapper: Any, _connection: Any, rom: Rom) -> None:
    state = inspect(rom)
    for target, sources, compute in DERIVED_ROM_COLUMNS:
        if any(state.attrs[column].history.has_changes() for column in sources):
            setattr(rom, target, compute({c: getattr(rom, c) for c in sources}))


class HasFileOnDiskFilters(TypedDict):
    physical: bool
    metadata_only: bool
    missing: bool


# Query-side twin of `Rom.has_file_on_disk`, for callers that enumerate roms and
# want the file-less ones dropped by the database rather than after loading.
HAS_FILE_ON_DISK_FILTERS: Final[HasFileOnDiskFilters] = {
    "physical": False,
    "metadata_only": False,
    "missing": False,
}


# Maps a metadata-source slug (matching the MetadataSource enum) to the Rom
# column holding that source's match id. A populated column means the ROM
# matched that source, and a ROM that matched any of them is identified.
# Sources without a per-ROM match id (e.g. sgdb covers, playmatch) are
# intentionally absent.
METADATA_SOURCE_COLUMNS: dict[str, InstrumentedAttribute[Any]] = {
    "igdb": Rom.igdb_id,
    "ss": Rom.ss_id,
    "moby": Rom.moby_id,
    "launchbox": Rom.launchbox_id,
    "ra": Rom.ra_id,
    "hasheous": Rom.hasheous_id,
    "tgdb": Rom.tgdb_id,
    "flashpoint": Rom.flashpoint_id,
    "hltb": Rom.hltb_id,
    "demozoo": Rom.demozoo_id,
    "pouet": Rom.pouet_id,
    "csdb": Rom.csdb_id,
    "steam": Rom.steam_id,
    "gog": Rom.gog_id,
    "arcadedb": Rom.arcadedb_id,
    "ifdb": Rom.ifdb_id,
    "gamelist": Rom.gamelist_id,
    "libretro": Rom.libretro_id,
}


# Query-side twin of `Rom.is_identified`, for the gallery "matched" filter. A
# garbled manual edit can store a 0 or "" id, which counts as no match.
ROM_IS_IDENTIFIED: Final[ColumnElement[bool]] = or_(
    *(is_non_blank(column) for column in METADATA_SOURCE_COLUMNS.values())
)

# Same slugs mapped to the `roms_facets` mirror columns. The stats coverage
# breakdown counts these off the narrow mirror instead of scanning `roms`.
METADATA_SOURCE_FACET_COLUMNS: dict[str, InstrumentedAttribute[Any]] = {
    "igdb": RomFacets.igdb_id,
    "ss": RomFacets.ss_id,
    "moby": RomFacets.moby_id,
    "launchbox": RomFacets.launchbox_id,
    "ra": RomFacets.ra_id,
    "hasheous": RomFacets.hasheous_id,
    "tgdb": RomFacets.tgdb_id,
    "flashpoint": RomFacets.flashpoint_id,
    "hltb": RomFacets.hltb_id,
    "demozoo": RomFacets.demozoo_id,
    "pouet": RomFacets.pouet_id,
    "csdb": RomFacets.csdb_id,
    "steam": RomFacets.steam_id,
    "gog": RomFacets.gog_id,
    "arcadedb": RomFacets.arcadedb_id,
    "ifdb": RomFacets.ifdb_id,
    "gamelist": RomFacets.gamelist_id,
    "libretro": RomFacets.libretro_id,
}


class RomUserStatus(enum.StrEnum):
    INCOMPLETE = "incomplete"  # Started but not finished
    FINISHED = "finished"  # Reached the end of the game
    COMPLETED_100 = "completed_100"  # Completed 100%
    RETIRED = "retired"  # Won't play again
    NEVER_PLAYING = "never_playing"  # Will never play


ROM_NOTE_TITLE_MAX_LENGTH = 400


class RomNote(BaseModel):
    __tablename__ = "rom_notes"
    __table_args__ = (
        UniqueConstraint(
            "rom_id", "user_id", "title", name="unique_rom_user_note_title"
        ),
        Index("idx_rom_notes_public", "is_public"),
        Index("idx_rom_notes_title", "title"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # Core note fields
    title: Mapped[str] = mapped_column(String(ROM_NOTE_TITLE_MAX_LENGTH))
    content: Mapped[str] = mapped_column(Text)
    is_public: Mapped[bool] = mapped_column(default=False)

    # Future extensibility fields
    tags: Mapped[list[str] | None] = mapped_column(CustomJSON(), default=list)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Foreign keys
    rom_id: Mapped[int] = mapped_column(ForeignKey("roms.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    # Relationships
    rom: Mapped[Rom] = relationship(lazy="joined", back_populates="notes")
    user: Mapped[User] = relationship(lazy="joined", back_populates="notes")


class RomUser(BaseModel):
    __tablename__ = "rom_user"
    __table_args__ = (
        UniqueConstraint("rom_id", "user_id", name="unique_rom_user_props"),
        # `unique_rom_user_props` leads with `rom_id` and so only covers the
        # gallery's outer join; these cover starting from this table instead.
        Index("ix_rom_user_user_rom", "user_id", "rom_id"),
        Index("ix_rom_user_user_last_played", "user_id", "last_played"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    is_main_sibling: Mapped[bool] = mapped_column(default=False)
    last_played: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    backlogged: Mapped[bool] = mapped_column(default=False)
    now_playing: Mapped[bool] = mapped_column(default=False)
    hidden: Mapped[bool] = mapped_column(default=False)
    # `zero_is_unset`: 0 renders as unset in the UI, exactly like having no
    # `rom_user` row at all; sorts fold it into the NULL bucket.
    rating: Mapped[int] = mapped_column(default=0, info={"zero_is_unset": True})
    difficulty: Mapped[int] = mapped_column(default=0, info={"zero_is_unset": True})
    completion: Mapped[int] = mapped_column(default=0, info={"zero_is_unset": True})
    status: Mapped[RomUserStatus | None] = mapped_column(
        Enum(RomUserStatus), default=None
    )
    # NULL means the default selection; an empty list pins nothing.
    pinned_media: Mapped[list[str] | None] = mapped_column(
        CustomJSON(none_as_null=True), default=None, nullable=True
    )

    rom_id: Mapped[int] = mapped_column(ForeignKey("roms.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    # Deferred because most loads never read it. A query that needs it uses `undefer`.
    play_time_ms: Mapped[int] = column_property(
        select(func.coalesce(func.sum(PlaySession.duration_ms), 0))
        .where(PlaySession.user_id == user_id, PlaySession.rom_id == rom_id)
        .correlate_except(PlaySession)
        .scalar_subquery(),
        deferred=True,
    )

    rom: Mapped[Rom] = relationship(lazy="joined", back_populates="rom_users")
    user: Mapped[User] = relationship(lazy="joined", back_populates="rom_users")
