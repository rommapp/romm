import asyncio
import binascii
import copy
import fnmatch
import hashlib
import json
import os
import re
import stat
import struct
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, NamedTuple, NotRequired, Self, TypedDict

from adapters.services.rom_converto import (
    CONVERTO_PLATFORM_SLUGS,
    rom_converto_service,
)
from adapters.services.sigil import (
    SIGIL_EXTRACT_PLATFORM_SLUGS,
    SWITCH_PLATFORM_SLUGS,
    UNREADABLE_ARCHIVE_SUFFIXES,
    SigilExtractionResult,
    SigilService,
)
from config import LIBRARY_BASE_PATH
from config.config_manager import (
    DEFAULT_EXCLUDED_EXTENSIONS,
    DEFAULT_EXCLUDED_FILES,
    Config,
    StructureTemplate,
)
from config.config_manager import config_manager as cm
from exceptions.fs_exceptions import (
    RomAlreadyExistsException,
    RomsNotFoundException,
)
from handler.redis_handler import redis_lock
from logger.logger import log
from models.base import (
    FILE_NAME_MAX_LENGTH,
    PICO8_CARTRIDGE_EXTENSION,
    compute_file_extension,
    compute_file_name_no_ext,
)
from models.platform import Platform
from models.rom import (
    DOCUMENT_CATEGORIES,
    QuickScanFile,
    QuickScanRom,
    Rom,
    RomArchiveMember,
    RomFile,
    RomFileCategory,
    RomIdentity,
    SaveTargetLayout,
    TrackMeta,
    compute_name_sort_key,
)
from utils import switch
from utils.archives import (
    ArchiveReadError,
    detect_mime_type,
    extract_chd_hash,
    hash_largest_member,
    is_chd_file,
    read_7z_archive_files,
    read_basic_file,
    read_rar_archive_files,
    read_tar_archive_files,
    read_zip_archive_files,
)
from utils.disc_sets import disc_one_title_id
from utils.filesystem import (
    ARCHIVE_FORMAT_BY_SUFFIX,
    COMPRESSED_FILE_SUFFIXES,
    iter_files,
)
from utils.hashing import crc32_to_hex
from utils.m3u import BASE_GAME_CATEGORIES, is_playlist
from utils.platform_slugs import UniversalPlatformSlug as UPS
from utils.psn import CONTENT_ID_REGEX, read_pkg_content_id, read_rap_key
from utils.release_types import TRANSLATION_TAG
from utils.rom_patcher import is_patch_file_name

from .base_handler import (
    LANGUAGES_BY_SHORTCODE,
    REGIONS_BY_SHORTCODE,
    FSHandler,
    normalize_language,
    normalize_region,
    translation_language,
)
from .firmware_handler import platform_firmware_dir

NON_HASHABLE_PLATFORMS = frozenset(
    (
        UPS.AMAZON_ALEXA,
        UPS.AMAZON_FIRE_TV,
        UPS.ANDROID,
        UPS.GEAR_VR,
        UPS.IOS,
        UPS.IPAD,
        UPS.LINUX,
        UPS.MAC,
        UPS.META_QUEST_2,
        UPS.META_QUEST_3,
        UPS.OCULUS_GO,
        UPS.OCULUS_QUEST,
        UPS.OCULUS_RIFT,
        UPS.PS3,
        UPS.PS4,
        UPS.PS5,
        UPS.PSVR,
        UPS.PSVR2,
        UPS.SERIES_X_S,
        UPS.SWITCH,
        UPS.SWITCH_2,
        UPS.WIIU,
        UPS.WIN,
        UPS.XBOX360,
        UPS.XBOXONE,
        UPS.SERIES_X_S,
    )
)


class FSRom(TypedDict):
    fs_name: str
    fs_path: str
    flat: bool
    files: list[RomFile]
    crc_hash: str
    md5_hash: str
    sha1_hash: str
    ra_hash: str
    identity: NotRequired[RomIdentity]


def fs_rom_full_path(fs_rom: FSRom) -> str:
    """The ROM's path in the library, in the same form as `Rom.full_path`."""
    return f"{fs_rom['fs_path']}/{fs_rom['fs_name']}"


def build_empty_fs_rom(fs_name: str, fs_path: str, *, flat: bool) -> FSRom:
    """An `FSRom` carrying only its location: no files listed, no hashes read."""
    return FSRom(
        fs_name=fs_name,
        fs_path=fs_path,
        flat=flat,
        files=[],
        crc_hash="",
        md5_hash="",
        sha1_hash="",
        ra_hash="",
    )


class FileHash(TypedDict):
    crc_hash: str
    md5_hash: str
    sha1_hash: str
    chd_sha1_hash: str


def category_matches(category: str, path_parts: list[str]) -> bool:
    return any(
        form in path_parts for form in (category, f"{category}s", f"{category}es")
    )


def category_for_path_parts(path_parts_lower: list[str]) -> RomFileCategory | None:
    """The file category of a folder, from its lowercased parts below the ROM root."""
    # Only the top folder counts, so a dump's inner `content/game` never matches.
    if not path_parts_lower:
        return None
    return next(
        (
            category
            for category in RomFileCategory
            if category_matches(category.value, path_parts_lower[:1])
        ),
        None,
    )


DEFAULT_CRC_C = 0
DEFAULT_MD5_H_DIGEST = hashlib.md5(usedforsecurity=False).digest()
DEFAULT_SHA1_H_DIGEST = hashlib.sha1(usedforsecurity=False).digest()

_MULTI_MEMBER_READERS: Final = {
    "zip": read_zip_archive_files,
    "tar": read_tar_archive_files,
    "7z": read_7z_archive_files,
    "rar": read_rar_archive_files,
}

ARCHIVE_READERS = {
    suffix: _MULTI_MEMBER_READERS[archive_format]
    for suffix, archive_format in ARCHIVE_FORMAT_BY_SUFFIX
    if archive_format in _MULTI_MEMBER_READERS
}


class _FileHashers:
    """One file's hashers, plus the ROM-level accumulators its bytes also feed."""

    def __init__(self, rom_crc_c: int, rom_md5_h: Any, rom_sha1_h: Any) -> None:
        self.crc_c = 0
        self.md5_h: Any = hashlib.md5(usedforsecurity=False)
        self.sha1_h: Any = hashlib.sha1(usedforsecurity=False)
        self.accumulate = rom_md5_h is not None and rom_sha1_h is not None
        self.rom_crc_c = rom_crc_c
        self.rom_md5_h = rom_md5_h
        self.rom_sha1_h = rom_sha1_h

    def update(self, chunk: bytes | bytearray, /) -> None:
        self.md5_h.update(chunk)
        self.sha1_h.update(chunk)
        self.crc_c = binascii.crc32(chunk, self.crc_c)
        if self.accumulate:
            self.rom_md5_h.update(chunk)
            self.rom_sha1_h.update(chunk)
            self.rom_crc_c = binascii.crc32(chunk, self.rom_crc_c)

    def copy(self) -> Self:
        other = copy.copy(self)
        other.md5_h = self.md5_h.copy()
        other.sha1_h = self.sha1_h.copy()
        if self.accumulate:
            other.rom_md5_h = self.rom_md5_h.copy()
            other.rom_sha1_h = self.rom_sha1_h.copy()
        return other


def _make_file_hash(
    crc_c: int, md5_h: Any, sha1_h: Any, chd_sha1_hash: str = ""
) -> FileHash:
    """Build a FileHash, blanking each field whose hasher state is still the default."""
    return FileHash(
        crc_hash=crc32_to_hex(crc_c) if crc_c != DEFAULT_CRC_C else "",
        md5_hash=md5_h.hexdigest() if md5_h.digest() != DEFAULT_MD5_H_DIGEST else "",
        sha1_hash=(
            sha1_h.hexdigest() if sha1_h.digest() != DEFAULT_SHA1_H_DIGEST else ""
        ),
        chd_sha1_hash=chd_sha1_hash,
    )


GENERIC_TAG_REGEX = re.compile(r"\(([^)]+)\)|\[([^]]+)\]")
VERSION_TAG_REGEX = re.compile(r"^(?:version|ver|v)(?:[\s._-](.*)|([.\d].*))", re.I)
REGION_TAG_REGEX = re.compile(r"^reg[\s|-](.*)$", re.I)
# GoodTools writes a revision with no separator, as "(REV01)".
REVISION_TAG_REGEX = re.compile(r"^rev(?:[\s|-](.*)|(\d.*))$", re.I)

# A fan translation, as GoodTools ("[T+Eng1.1_RPGe]"), TOSEC ("[tr fr]") and
# plainer sets ("(Translation)") write it. Anchored, so "Trainer" is not one.
TRANSLATION_TAG_REGEX = re.compile(
    r"^(?:t(?:(?P<superseded>-)|\+)(?P<goodtools>[a-z]{2,3})(?P<patch>.*)"
    r"|t[\s_-]+(?P<spaced>[a-z]{2,3}).*"
    r"|tr(?:[\s_-]+(?P<tosec>[a-z]{2,3}))?"
    r"|translat(?:ed|ion))$",
    re.I,
)

# The regional variant that opens a GoodTools patch ("-BR" in "T+Pt-BR1.1_Grp").
TRANSLATION_VARIANT_REGEX = re.compile(r"^-([a-z]{2})(?![a-z])", re.I)

# TOSEC joins two-letter country or language codes with hyphens ("(EU-US)",
# "(en-fr)"). Single letters stay out: "(SW-R)" is a TOSEC copyright status.
TOSEC_COMPOUND_TAG_REGEX = re.compile(r"^[a-z]{2}(?:-[a-z]{2})+$", re.I)


def _resolve_every(
    parts: Sequence[str], resolve: Callable[[str], str | None]
) -> list[str]:
    """Resolve every part, or return nothing if any part is unrecognized."""
    resolved = [name for part in parts if (name := resolve(part))]
    return resolved if len(resolved) == len(parts) else []


@dataclass(frozen=True)
class ParsedTags:
    version: str
    revision: str
    regions: list[str]
    languages: list[str]
    other_tags: list[str]


@dataclass(frozen=True)
class TitleIdEmbedCandidate:
    """A parsed file whose name can carry the Switch title id read from it."""

    rom_file: RomFile
    extraction: SigilExtractionResult
    # Renaming this file renames the rom, so the caller reconciles `fs_name`.
    is_rom_level: bool


@dataclass(frozen=True)
class ParsedRomFiles:
    rom_files: list[RomFile]
    crc_hash: str
    md5_hash: str
    sha1_hash: str
    ra_hash: str
    # False when an incremental listing found the top-level files untouched, in
    # which case the hashes above are the stored ones rather than recomputed.
    top_level_changed: bool = True
    identity: RomIdentity = field(default_factory=RomIdentity)
    # Files whose name can carry their Switch title id. Renaming is a separate
    # step (`embed_switch_title_ids`) so parsing stays a read.
    embed_candidates: list[TitleIdEmbedCandidate] = field(default_factory=list)


RomFileKey = tuple[str, str]


class FileStat(NamedTuple):
    """The stat fields a directory listing keeps, using far less memory than an `os.stat_result`."""

    st_size: int
    st_mtime: float


DirEntry = tuple[Path, str, FileStat]


def rom_file_key(rom_file: RomFile | QuickScanFile) -> RomFileKey:
    return (rom_file.file_path, rom_file.file_name)


def mtime_matches(stored: float | None, actual: float) -> bool:
    """Compare a stored mtime with the one on disk, also accepting rows written
    through the former single-precision column."""
    if stored is None:
        return False
    return stored == actual or stored == struct.unpack("f", struct.pack("f", actual))[0]


def rom_file_unchanged(
    row: RomFile | QuickScanFile, *, size: int, mtime: float, hashable: bool
) -> bool:
    """Whether a stored row still describes the file on disk, so its hashes can
    be reused instead of re-reading the bytes."""
    return (
        row.file_size_bytes == size
        and mtime_matches(row.last_modified, mtime)
        # _make_file_hash blanks the empty-input digest, so a 0-byte row has none.
        and (not hashable or size == 0 or bool(row.md5_hash))
    )


async def _flat_file_unchanged(row: RomFile, file_path: Path, hashable: bool) -> bool:
    try:
        st = await asyncio.to_thread(os.stat, file_path)
    except OSError:
        return False
    return rom_file_unchanged(
        row, size=st.st_size, mtime=st.st_mtime, hashable=hashable
    )


def _top_level_changed(
    entries: list[DirEntry],
    rom_dir: Path,
    rel_rom_dir: str,
    existing_by_key: Mapping[RomFileKey, RomFile],
    hashable: bool,
) -> bool:
    """Whether a top-level file was added, changed or removed since the rows
    were written, which forces re-reading that whole level for the ROM hash."""
    seen: set[RomFileKey] = set()
    for f_path, file_name, st in entries:
        if f_path != rom_dir:
            continue
        key = (rel_rom_dir, file_name)
        seen.add(key)
        row = existing_by_key.get(key)
        if row is None or not rom_file_unchanged(
            row, size=st.st_size, mtime=st.st_mtime, hashable=hashable
        ):
            return True
    return any(key[0] == rel_rom_dir and key not in seen for key in existing_by_key)


def _arcade_set_archive(
    entries: Sequence[DirEntry], rom_dir: Path, set_name: str
) -> Path | None:
    """Return the top-level archive named after the set, or the largest archive if no name matches.

    The name comes first because a BIOS or parent set kept beside it can be larger.
    """
    archives = [
        (st.st_size, Path(f_path, file_name))
        for f_path, file_name, st in entries
        if f_path == rom_dir and file_name.lower().endswith(COMPRESSED_FILE_SUFFIXES)
    ]
    named = [a for a in archives if a[1].stem.lower() == set_name.lower()]
    picked = max(named or archives, key=lambda a: a[0], default=None)
    return picked[1] if picked else None


# File categories that never hold a ROM binary, so sigil has nothing to read.
NON_BINARY_FILE_CATEGORIES: Final = DOCUMENT_CATEGORIES | {
    RomFileCategory.SOUNDTRACK,
    RomFileCategory.SCREENSHOT,
    RomFileCategory.CHEAT,
}


# Disc sheets, subchannel data and text beside a ROM binary hold no title id,
# and sigil fails short ones with the IO error it raises for real failures.
SIDECAR_FILE_SUFFIXES: Final = (
    ".ccd",
    ".cue",
    ".gdi",
    ".md5",
    ".nfo",
    ".sbi",
    ".sfv",
    ".sha1",
    ".sub",
    ".txt",
)


def _may_hold_title_id(path: Path, category: RomFileCategory | None) -> bool:
    """Whether sigil can read a title id from this file."""
    name = path.name.lower()
    return (
        not name.endswith(UNREADABLE_ARCHIVE_SUFFIXES)
        and not name.endswith(SIDECAR_FILE_SUFFIXES)
        and category not in NON_BINARY_FILE_CATEGORIES
    )


def _may_hold_ps4_id(path: Path, category: RomFileCategory | None) -> bool:
    """Whether sigil can read a PS4 game's id from this file.

    An update or DLC has a param.sfo of its own, which can lack the game's save folder.
    """
    return category in BASE_GAME_CATEGORIES and (
        path.name.lower() == "param.sfo" or path.suffix.lower() == ".zar"
    )


def _converto_may_read(
    path: Path,
    category: RomFileCategory | None,
    archive_members: list[RomArchiveMember] | None,
) -> bool:
    """Whether rom-converto can read a title id from this file."""
    return (
        category not in NON_BINARY_FILE_CATEGORIES
        and rom_converto_service.can_inspect(path, archive_members)
    )


@dataclass(frozen=True)
class FileReadRules:
    """What a scan reads out of one platform's files."""

    cnfg: Config
    platform_slug: str
    hashes: bool
    title_ids: bool
    sigil: bool
    converto: bool
    is_switch: bool

    def _is_read_without_id(self, row: RomFile | QuickScanFile) -> bool:
        """Whether sigil has already read this cart, so a missing title id is no reason to retry."""
        return bool(row.n64_sha256) or (
            self.platform_slug == UPS.GENESIS and row.sigil_features is not None
        )

    def is_sigil_source(
        self,
        row: RomFile | QuickScanFile,
        category: RomFileCategory | None,
        path: Path,
        rom_dir: Path,
    ) -> bool:
        """Whether sigil can read a title id from the file `row` describes."""
        return (
            self.sigil
            and _may_hold_title_id(path, category)
            and (self.platform_slug != UPS.PS4 or _may_hold_ps4_id(path, category))
            and not self._is_read_without_id(row)
            and not (
                self.is_switch
                and switch.is_extracted_content(path.relative_to(rom_dir))
            )
        )

    def keeps_identity(
        self,
        rom: Rom | QuickScanRom,
        sigil_sources: Iterable[RomFile | QuickScanFile],
    ) -> bool:
        """Whether a ROM with unchanged files keeps its stored identity without a new parse."""
        # Only sigil writes a save target layout, so one marks a completed read.
        # A Switch file sigil left without an id has no category settled yet.
        return (
            bool(rom.title_id)
            and (rom.save_target_layout is not None or not self.sigil)
            and (not self.is_switch or all(row.title_id for row in sigil_sources))
        )


@dataclass(frozen=True)
class _TitleIdSource:
    path: Path
    rom_file: RomFile

    def order(self) -> tuple[Path, str, str]:
        """A folder's own files before its subfolders', each in natural name order.

        The exact name settles two names differing only in case.
        """
        return self.path.parent, compute_name_sort_key(self.path.name), self.path.name

    def is_disc_of_set(self, first_disc: "_TitleIdSource") -> bool:
        """Whether this file sits beside the set's first disc in the same format."""
        return (
            self.path.parent == first_disc.path.parent
            and self.path.suffix.lower() == first_disc.path.suffix.lower()
        )


# Exclusion patterns holding one of these need fnmatch; the rest match literally.
_GLOB_CHARS_RE: Final = re.compile(r"[*?\[]")


def _parse_save_target_layout(usage: str) -> SaveTargetLayout | None:
    try:
        return SaveTargetLayout(usage)
    except ValueError:
        log.warning(f"Unrecognized sigil save target layout {usage!r}")
        return None


def _rom_level_identity(
    platform_slug: str,
    extractions: list[SigilExtractionResult],
    rom_files: list[RomFile],
    stored: RomIdentity,
    disc_one_id: str | None = None,
) -> RomIdentity:
    """The rom's identity: sigil's extraction (holding rom-converto's id where it read one), else rom-converto's file ids.

    Args:
        disc_one_id: the title id of a set's disc 1, which names the game and its saves.
    """
    is_switch = platform_slug in SWITCH_PLATFORM_SLUGS
    if extractions:
        chosen = next(
            (
                e
                for e in extractions
                if (is_switch and switch.is_base_title_id(e.title_id))
                or (disc_one_id and e.title_id == disc_one_id)
            ),
            extractions[0],
        )
        return switch.normalize_identity(
            is_switch,
            RomIdentity(
                title_id=chosen.title_id,
                save_target=chosen.save_target,
                save_target_layout=_parse_save_target_layout(chosen.usage),
            ),
        )

    title_ids = [
        f.title_id
        for f in sorted(rom_files, key=lambda f: f.listing_order)
        if f.title_id
    ]
    title_id = next(
        (t for t in title_ids if is_switch and switch.is_base_title_id(t)),
        title_ids[0] if title_ids else None,
    )
    identity = switch.normalize_identity(is_switch, RomIdentity(title_id=title_id))
    # rom-converto reads no save target, so the one sigil stored for the same id stands.
    if (
        identity.title_id
        and identity.title_id == stored.title_id
        and (stored.save_target or not identity.save_target)
    ):
        return stored
    return identity


RENAME_LOCK_TIMEOUT_SECONDS: Final = 30


def rename_lock_key(new_path: str) -> str:
    return f"rom_rename:{new_path}"


class FSRomsHandler(FSHandler):
    def __init__(self) -> None:
        super().__init__(base_path=LIBRARY_BASE_PATH)

    def get_roms_fs_structure(self, fs_slug: str) -> str:
        return cm.get_config().default_structure.games_dir(fs_slug)

    def get_roms_upload_path(self, fs_slug: str) -> str:
        """Where a newly uploaded rom file has to land to be discovered again.

        Raises:
            ValueError: when the platform's structure leaves the folder to the
                user, so no destination can be derived.
        """
        for structure in cm.get_config().platform_structure(fs_slug):
            if structure.has_wildcard_levels:
                continue
            return structure.games_dir(fs_slug)

        raise ValueError(
            f"The custom library structure configured for {fs_slug} has no folder "
            "an upload can be placed in. Add the file to the library from the "
            "filesystem and rescan the platform."
        )

    def parse_tags(self, fs_name: str) -> ParsedTags:
        # Each unclosed bracket rereads the rest of the name.
        fs_name = fs_name[:FILE_NAME_MAX_LENGTH]
        tags = [
            chunk.strip()
            for tag in (m[0] or m[1] for m in GENERIC_TAG_REGEX.findall(fs_name))
            for chunk in tag.split(",")
        ]

        regions, languages, other_tags = [], [], []
        version = revision = ""

        for raw_tag in tags:
            # Region by exact code, before any language check: some language
            # shortcodes differ from a region code only by case (Nl/NL, No/NO).
            if raw_tag in REGIONS_BY_SHORTCODE.keys():
                regions.append(REGIONS_BY_SHORTCODE[raw_tag])
                continue

            # Language by exact code, for the same reason
            if raw_tag in LANGUAGES_BY_SHORTCODE.keys():
                languages.append(LANGUAGES_BY_SHORTCODE[raw_tag])
                continue

            # Read before the language pass: a translated game is playable in
            # the language its tag names.
            translation_match = TRANSLATION_TAG_REGEX.match(raw_tag)
            if translation_match:
                spaced = translation_match["spaced"]
                code = spaced or translation_match["goodtools"]
                code = code or translation_match["tosec"]
                patch = translation_match["patch"] or ""
                variant = TRANSLATION_VARIANT_REGEX.match(patch)
                language = None
                if code:
                    language = (
                        variant and translation_language(f"{code}-{variant[1]}")
                    ) or translation_language(code)
                # "T Rex" and a suffixless "T-Rex" collide with ordinary words,
                # so those two spellings only count when the code is a language.
                bare_superseded = (
                    translation_match["superseded"] and not translation_match["patch"]
                )
                if language or not (spaced or bare_superseded):
                    if TRANSLATION_TAG not in other_tags:
                        other_tags.append(TRANSLATION_TAG)
                    if language and language not in languages:
                        languages.append(language)
                    continue

            # Region by name, alternate spelling, or differently-cased code.
            # Ahead of the equivalent language pass so a lowercased code that
            # both tables claim ("nl", "no") keeps reading as a region.
            region = normalize_region(raw_tag)
            if region:
                regions.append(region)
                continue

            language = normalize_language(raw_tag)
            if language:
                languages.append(language)
                continue

            # Version
            version_match = VERSION_TAG_REGEX.match(raw_tag)
            if version_match:
                version = (version_match[1] or version_match[2] or "").strip()
                continue

            # Region prefix. An explicit "Reg-" means the user called it a
            # region, so an unrecognized code is kept rather than dropped.
            region_match = REGION_TAG_REGEX.match(raw_tag)
            if region_match:
                # Stripped because the separator class doesn't swallow a space
                # after "Reg-", which would make " PAL" its own facet value.
                raw_region = region_match[1].strip()
                if raw_region:
                    regions.append(normalize_region(raw_region) or raw_region)
                    continue

            # Revision prefix
            revision_match = REVISION_TAG_REGEX.match(raw_tag)
            if revision_match:
                revision = revision_match[1] or revision_match[2] or ""
                continue

            # Same precedence as a single tag, so "Nl-No" reads as languages.
            # Unknown compounds stay intact rather than yielding a partial match.
            if TOSEC_COMPOUND_TAG_REGEX.match(raw_tag):
                parts = raw_tag.split("-")
                for resolve, target in (
                    (REGIONS_BY_SHORTCODE.get, regions),
                    (LANGUAGES_BY_SHORTCODE.get, languages),
                    (normalize_region, regions),
                    (normalize_language, languages),
                ):
                    if resolved := _resolve_every(parts, resolve):
                        target.extend(resolved)
                        break
                else:
                    other_tags.append(raw_tag)
                continue

            # Anything else
            other_tags.append(raw_tag)

        return ParsedTags(
            version=version,
            regions=regions,
            languages=languages,
            revision=revision,
            other_tags=other_tags,
        )

    def exclude_multi_roms(self, roms: list[str]) -> list[str]:
        """Drop the folders that are never a multi-file rom: the excluded names and
        the hidden (dot-prefixed) ones."""
        excluded_names = cm.get_config().EXCLUDED_MULTI_FILES
        normalized_patterns = {
            excluded_name.lower().strip() for excluded_name in excluded_names
        }
        glob_patterns = [
            pattern for pattern in normalized_patterns if _GLOB_CHARS_RE.search(pattern)
        ]

        kept_roms: list[str] = []
        for rom in roms:
            if rom.startswith("."):
                continue

            normalized_rom_name = rom.strip().lower()
            if normalized_rom_name in normalized_patterns:
                continue

            if any(
                fnmatch.fnmatch(normalized_rom_name, pattern)
                for pattern in glob_patterns
            ):
                continue

            kept_roms.append(rom)

        return kept_roms

    @staticmethod
    def _folder_category(
        rom: Rom | QuickScanRom, rom_path: Path
    ) -> RomFileCategory | None:
        """The category a file's folder gives it, relative to the ROM's own root."""
        rom_root = Path(rom.full_path)
        rom_relative_parts = (
            rom_path.relative_to(rom_root).parts
            if rom_path.is_relative_to(rom_root)
            else ()
        )
        return category_for_path_parts(list(map(str.lower, rom_relative_parts)))

    @classmethod
    def _file_category(
        cls, rom: Rom | QuickScanRom, rom_path: Path, file_name: str
    ) -> RomFileCategory | None:
        """A patch format is a patch in any folder; anything else takes its folder's category."""
        if is_patch_file_name(file_name):
            return RomFileCategory.PATCH
        return cls._folder_category(rom, rom_path)

    async def _build_rom_file(
        self,
        rom: Rom,
        rom_path: Path,
        file_name: str,
        file_hash: FileHash,
        file_size_bytes: int | None = None,
        last_modified: float | None = None,
        archive_members: list[dict[str, Any]] | None = None,
    ) -> RomFile:
        abs_file_path = Path(self.base_path, rom_path, file_name)
        matching_category = self._file_category(rom, rom_path, file_name)

        track_meta = None
        if matching_category == RomFileCategory.SOUNDTRACK:
            from utils.audio_tags import (
                extract_audio_meta,
                is_allowed_audio_file,
                is_chiptune_file,
                track_meta_columns,
            )

            if is_allowed_audio_file(file_name):
                meta = await asyncio.to_thread(extract_audio_meta, str(abs_file_path))
                if meta:
                    track_meta = TrackMeta(rom_id=rom.id, **track_meta_columns(meta))
            elif is_chiptune_file(file_name):
                # Untagged, but the row lists the file in the music catalog.
                track_meta = TrackMeta(rom_id=rom.id)

        if file_size_bytes is None or last_modified is None:
            stat = await asyncio.to_thread(os.stat, abs_file_path)
            if file_size_bytes is None:
                file_size_bytes = stat.st_size
            if last_modified is None:
                last_modified = stat.st_mtime

        return RomFile(
            rom=rom,
            rom_id=rom.id,
            file_name=file_name,
            file_path=str(rom_path),
            file_size_bytes=file_size_bytes,
            last_modified=last_modified,
            category=matching_category,
            track_meta=track_meta,
            crc_hash=file_hash["crc_hash"],
            md5_hash=file_hash["md5_hash"],
            sha1_hash=file_hash["sha1_hash"],
            chd_sha1_hash=file_hash["chd_sha1_hash"],
            archive_members=archive_members,
        )

    def is_excluded_multi_part(
        self, file_name: str, cnfg: Config | None = None
    ) -> bool:
        """Whether the scanner ignores a file with this name inside a ROM folder."""
        cnfg = cnfg or cm.get_config()
        file_name_lower = file_name.lower()
        if any(
            file_name_lower.endswith(f".{ext}") for ext in cnfg.EXCLUDED_MULTI_PARTS_EXT
        ):
            return True
        return any(
            file_name == exc_name or fnmatch.fnmatch(file_name, exc_name)
            for exc_name in cnfg.EXCLUDED_MULTI_PARTS_FILES
        )

    def _list_rom_dir(self, rom_dir: Path, cnfg: Config) -> list[DirEntry]:
        """Every file under a ROM folder, at any depth, with its stat."""
        entries: list[DirEntry] = []
        for f_path, file_name in iter_files(str(rom_dir), recursive=True):
            if self.is_excluded_multi_part(file_name, cnfg):
                continue
            try:
                st = os.stat(Path(f_path, file_name))
                entries.append((f_path, file_name, FileStat(st.st_size, st.st_mtime)))
            except OSError as exc:
                log.warning(f"Skipping unreadable file {f_path / file_name}: {exc}")
        # Listing order is filesystem-specific; the ROM-level hash must not be.
        entries.sort(key=lambda e: Path(e[0], e[1]).as_posix())
        return entries

    async def converto_active(
        self, platform_slug: str, cnfg: Config | None = None
    ) -> bool:
        """Whether rom-converto should inspect a platform's files during scan."""
        return (
            platform_slug in CONVERTO_PLATFORM_SLUGS
            and (cnfg or cm.get_config()).CONVERTO.scan_metadata
            and await rom_converto_service.is_enabled()
        )

    async def file_read_rules(
        self,
        platform_slug: str,
        cnfg: Config,
        *,
        calculate_hashes: bool,
        extract_title_ids: bool,
    ) -> FileReadRules:
        """What to read out of a platform's files under this config."""
        return FileReadRules(
            cnfg=cnfg,
            platform_slug=platform_slug,
            # Some platforms have no hash database to match against.
            hashes=calculate_hashes and platform_slug not in NON_HASHABLE_PLATFORMS,
            title_ids=extract_title_ids,
            # Title id extraction is independent of hashing support: it covers
            # non-hashable platforms like Switch.
            sigil=extract_title_ids and platform_slug in SIGIL_EXTRACT_PLATFORM_SLUGS,
            # rom-converto reads new or changed files' title ids even when sigil
            # extraction is skipped; sigil owns save targets.
            converto=await self.converto_active(platform_slug, cnfg),
            is_switch=platform_slug in SWITCH_PLATFORM_SLUGS,
        )

    def is_unchanged(
        self,
        rom: QuickScanRom,
        files: Sequence[QuickScanFile],
        rules: FileReadRules,
        validate_path: Callable[[str], Path],
    ) -> bool:
        """Whether refreshing this ROM would write nothing, judged by names, sizes and mtimes.

        Args:
            files: Every row stored for the ROM.

        Returns:
            False when unsure, which leaves the decision to the refresh.
        """
        # Must stay at least as strict as `get_rom_files`.
        rows = {rom_file_key(f): f for f in files}
        if not rows or len(rows) != len(files):
            return False

        try:
            rom_dir = validate_path(rom.full_path)
            rom_stat = os.stat(rom_dir)
            is_folder = stat.S_ISDIR(rom_stat.st_mode)
            entries = (
                self._list_rom_dir(rom_dir, rules.cnfg)
                if is_folder
                else [
                    (
                        rom_dir.parent,
                        rom.fs_name,
                        FileStat(rom_stat.st_size, rom_stat.st_mtime),
                    )
                ]
            )
        except OSError, ValueError:
            return False
        if (
            len(entries) != len(rows)
            or sum(st.st_size for _, _, st in entries) != rom.fs_size_bytes
        ):
            return False

        sigil_sources: list[QuickScanFile] = []
        for f_path, file_name, st in entries:
            rel_dir = f_path.relative_to(self.base_path) if is_folder else rom.fs_path
            row = rows.get((str(rel_dir), file_name))
            if row is None or not rom_file_unchanged(
                row, size=st.st_size, mtime=st.st_mtime, hashable=rules.hashes
            ):
                return False
            category = row.category
            if is_folder:
                category = self._file_category(rom, Path(rel_dir), file_name)
                # A Switch file keeps the category its content gave it.
                if category != row.category and not rules.is_switch:
                    return False
            path = Path(f_path, file_name)
            if (
                rules.converto
                and row.converto_read_at is None
                and _converto_may_read(path, category, None)
            ):
                return False
            if rules.is_sigil_source(row, category, path, rom_dir):
                sigil_sources.append(row)

        if rules.keeps_identity(rom, sigil_sources):
            return True
        # Sigil retries a file it read no id from, and rom-converto's stored ids
        # can still identify the ROM.
        return not (sigil_sources and SigilService.is_enabled()) and not (
            rules.converto and rules.title_ids
        )

    async def _read_converto_infos(
        self, sources: list[tuple[Path, RomFile]], firmware_dir: Path | None = None
    ) -> bool:
        """Write title ids onto recognized files and mark stored rows it couldn't read.

        Returns:
            Whether any file was recognized.
        """
        if not sources:
            return False
        infos = await rom_converto_service.read_infos(
            [p for p, _ in sources], firmware_dir=firmware_dir
        )
        read_at = datetime.now(timezone.utc)
        recognized = False
        for path, rom_file in sources:
            if path not in infos:
                continue
            info = infos[path]
            if info is None:
                # A stored row already carries its ids, so the mark can't blank one.
                if rom_file.id is not None:
                    rom_file.converto_read_at = read_at
                continue
            rom_file.title_id = info.title_id
            rom_file.title_version = info.title_version
            rom_file.converto_read_at = read_at
            recognized = True
        return recognized

    async def get_rom_files(
        self,
        rom: Rom,
        calculate_hashes: bool = True,
        extract_title_ids: bool = True,
        *,
        existing_files: Sequence[RomFile] | None = None,
        reuse_title_ids: bool = False,
        rom_hashes: bool = True,
        cnfg: Config | None = None,
    ) -> ParsedRomFiles:
        """Build the ROM's file rows from disk.

        Args:
            existing_files: The rows currently stored for the ROM. When given,
                files whose size and mtime still match are returned as those
                very rows with their hashes untouched, and the ROM-level hashes
                are only recomputed when a top-level file changed.
            reuse_title_ids: Keep the stored identity, without a parse, when no
                file changed and sigil already read the ROM.
            rom_hashes: False keeps a folder ROM's stored ROM-level hashes even
                when its top level changed, so unchanged files are not reread.
            cnfg: The config to read, so a scan can load it once.
        """
        from adapters.services.rahasher import ARCADE_RA_ID, RAHasherService
        from handler.metadata import meta_ra_handler

        # The rom's stored directory is the source of truth for its location, so
        # roms inside a nested folder (custom library structure) resolve to their
        # real path rather than the platform roms root.
        rel_roms_path = rom.fs_path  # Relative path to the rom's directory
        abs_fs_path = self.validate_path(rel_roms_path)  # Absolute path to that dir
        rom_files: list[RomFile] = []

        cnfg = cnfg or cm.get_config()
        rules = await self.file_read_rules(
            rom.platform_slug,
            cnfg,
            calculate_hashes=calculate_hashes,
            extract_title_ids=extract_title_ids,
        )
        hashable_platform = rules.hashes
        is_switch = rules.is_switch
        is_multi_part = await self.directory_exists(rom.full_path)
        sigil_extractions: list[SigilExtractionResult] = []
        settled_categories: set[int] = set()
        embed_candidates: list[TitleIdEmbedCandidate] = []
        title_id_sources: list[_TitleIdSource] = []
        sigil_service = SigilService()

        def _record_title_id_source(path: Path, rom_file: RomFile) -> None:
            """Queue a file for extraction when sigil can read a title id from it."""
            if rules.is_sigil_source(rom_file, rom_file.category, path, rom_dir):
                title_id_sources.append(_TitleIdSource(path, rom_file))

        async def _extract_title_id(source: _TitleIdSource) -> bool:
            """Read the source's title id, recording it and any category it settles."""
            extraction = await sigil_service.extract_title_id(
                rom.platform_slug, str(source.path)
            )
            if extraction is None:
                return False
            for column, value in extraction.file_columns().items():
                setattr(source.rom_file, column, value)
            if source.rom_file.title_id and source.rom_file.converto_read_at:
                # rom-converto's id wins; sigil keeps its save target and content type.
                extraction = replace(
                    extraction,
                    title_id=source.rom_file.title_id,
                    version=(
                        source.rom_file.title_version
                        if source.rom_file.title_version is not None
                        else extraction.version
                    ),
                )
            else:
                source.rom_file.title_id = extraction.title_id or None
                source.rom_file.title_version = extraction.version
            if extraction.content_type is not None:
                category = switch.CONTENT_TYPE_CATEGORIES.get(extraction.content_type)
                if category is not None:
                    source.rom_file.category = category
                    settled_categories.add(id(source.rom_file))
            sigil_extractions.append(extraction)

            # Embedding is Switch-only even though sigil covers more platforms.
            if is_switch and extraction.title_id:
                embed_candidates.append(
                    TitleIdEmbedCandidate(
                        rom_file=source.rom_file,
                        extraction=extraction,
                        is_rom_level=not is_multi_part,
                    )
                )
            return True

        existing_by_key: Mapping[RomFileKey, RomFile] | None = (
            {rom_file_key(f): f for f in existing_files}
            if existing_files is not None
            else None
        )

        stored_categories: dict[int, RomFileCategory | None] = {}
        flat_reused = False

        rom_crc_c = 0
        rom_md5_h = hashlib.md5(usedforsecurity=False) if calculate_hashes else None
        rom_sha1_h = hashlib.sha1(usedforsecurity=False) if calculate_hashes else None
        rom_ra_h = ""
        top_level_changed = True

        rom_dir = Path(abs_fs_path, rom.fs_name)
        rom_ext = f".{rom.fs_extension.lower()}" if rom.fs_extension else ""

        if is_multi_part:
            rel_rom_dir = str(rom_dir.relative_to(self.base_path))
            entries = await asyncio.to_thread(self._list_rom_dir, rom_dir, cnfg)
            if existing_by_key is not None:
                top_level_changed = _top_level_changed(
                    entries, rom_dir, rel_rom_dir, existing_by_key, hashable_platform
                )
            if not rom_hashes:
                top_level_changed = False
                rom_md5_h = rom_sha1_h = None

            # Calculate the RA hash if the platform has a slug that matches a known RA slug
            if calculate_hashes and top_level_changed:
                ra_platform = meta_ra_handler.get_platform(rom.platform_slug)
                if ra_platform and ra_platform["ra_id"]:
                    # Arcade is hashed by the set's name, which its archive carries. The
                    # CHD beside it is named after the disc.
                    set_archive = (
                        _arcade_set_archive(entries, rom_dir, rom.fs_name)
                        if ra_platform["ra_id"] == ARCADE_RA_ID
                        else None
                    )
                    # RAHasher can't process CHD files via the /* wildcard and instead expects
                    # track files (bin/cue/etc.). For a folder holding a CHD, pass the largest
                    # one directly, matching single-file CHD behaviour.
                    top_level_chds = [
                        (st.st_size, Path(f_path, file_name))
                        for f_path, file_name, st in entries
                        if f_path == rom_dir and is_chd_file(Path(f_path, file_name))
                    ]
                    largest_chd = max(top_level_chds, key=lambda c: c[0], default=None)
                    if set_archive is not None:
                        ra_path = str(set_archive)
                    elif largest_chd:
                        ra_path = str(largest_chd[1])
                    else:
                        ra_path = f"{abs_fs_path}/{rom.fs_name}/*"
                    rom_ra_h = await RAHasherService().calculate_hash(
                        ra_platform,
                        ra_path,
                    )

            for f_path, file_name, st in entries:
                is_top_level = f_path == rom_dir
                rel_dir = f_path.relative_to(self.base_path)
                abs_file_path = Path(f_path, file_name)
                row = (
                    existing_by_key.get((str(rel_dir), file_name))
                    if existing_by_key is not None
                    else None
                )
                # An unchanged top-level file is still re-read when its level
                # changed, since the ROM-level hash spans every file in it.
                if (
                    row is not None
                    and not (is_top_level and top_level_changed)
                    and rom_file_unchanged(
                        row,
                        size=st.st_size,
                        mtime=st.st_mtime,
                        hashable=hashable_platform,
                    )
                ):
                    # Title id extraction below may settle a content category.
                    stored_categories[id(row)] = row.category
                    row.category = self._file_category(rom, rel_dir, row.file_name)
                    rom_files.append(row)
                    _record_title_id_source(abs_file_path, row)
                    continue

                if hashable_platform:
                    if is_top_level:
                        # Include this file in the main ROM hash calculation
                        (
                            crc_c,
                            rom_crc_c,
                            md5_h,
                            rom_md5_h,
                            sha1_h,
                            rom_sha1_h,
                            chd_sha1_hash,
                        ) = await asyncio.to_thread(
                            self._calculate_rom_hashes,
                            abs_file_path,
                            rom_crc_c,
                            rom_md5_h,
                            rom_sha1_h,
                        )
                    else:
                        # Calculate individual file hash only
                        crc_c, _, md5_h, _, sha1_h, _, chd_sha1_hash = (
                            await asyncio.to_thread(
                                self._calculate_rom_hashes,
                                abs_file_path,
                            )
                        )

                    file_hash = _make_file_hash(
                        crc_c, md5_h, sha1_h, chd_sha1_hash=chd_sha1_hash
                    )
                else:
                    file_hash = FileHash(
                        crc_hash="",
                        md5_hash="",
                        sha1_hash="",
                        chd_sha1_hash="",
                    )

                rom_file = await self._build_rom_file(
                    rom=rom,
                    rom_path=rel_dir,
                    file_name=file_name,
                    file_hash=file_hash,
                    file_size_bytes=st.st_size,
                    last_modified=st.st_mtime,
                )
                # Every ROM file is a candidate (base, updates and DLC in
                # subfolders), not just the top-level one.
                _record_title_id_source(abs_file_path, rom_file)
                rom_files.append(rom_file)
        elif (
            existing_by_key is not None
            and (flat_row := existing_by_key.get((rel_roms_path, rom.fs_name)))
            is not None
            and await _flat_file_unchanged(flat_row, rom_dir, hashable_platform)
        ):
            rom_files.append(flat_row)
            flat_reused = True
            top_level_changed = False
            _record_title_id_source(rom_dir, flat_row)
        elif hashable_platform and rom_ext in ARCHIVE_READERS:
            # Multi-file archive: compute a composite hash across all
            # internal entries (in ASCII path order) for hash-database
            # matching, while still emitting a single RomFile for the
            # archive file itself. Per-member hashes are stored on that
            # RomFile in `archive_members` so consumers can identify each
            # internal file without us inventing RomFile rows whose
            # full_path would point inside the archive and break downloads.
            assert rom_md5_h is not None and rom_sha1_h is not None

            def _hash_archive_entries(
                crc: int, md5_h: Any, sha1_h: Any
            ) -> tuple[list[dict[str, Any]], int, Any, Any]:
                # Accumulate into copies so an archive we can't read in full
                # leaves the caller's hashers untouched for the raw fallback.
                original_crc, md5_h, sha1_h = crc, md5_h.copy(), sha1_h.copy()
                members: list[dict[str, Any]] = []
                try:
                    for name, size, chunks in ARCHIVE_READERS[rom_ext](
                        rom_dir,
                        DEFAULT_EXCLUDED_FILES,
                        DEFAULT_EXCLUDED_EXTENSIONS,
                    ):
                        member_crc = 0
                        member_md5 = hashlib.md5(usedforsecurity=False)
                        member_sha1 = hashlib.sha1(usedforsecurity=False)
                        for chunk in chunks:
                            crc = binascii.crc32(chunk, crc)
                            md5_h.update(chunk)
                            sha1_h.update(chunk)
                            member_crc = binascii.crc32(chunk, member_crc)
                            member_md5.update(chunk)
                            member_sha1.update(chunk)
                        members.append(
                            {
                                "name": name,
                                "size": size,
                                "crc_hash": crc32_to_hex(member_crc),
                                "md5_hash": member_md5.hexdigest(),
                                "sha1_hash": member_sha1.hexdigest(),
                            }
                        )
                except ArchiveReadError as e:
                    log.error(
                        f"Incomplete read of archive {rom_dir}: {e}. Hashing the "
                        "archive itself instead, which won't match a hash database."
                    )
                    return [], original_crc, None, None
                return members, crc, md5_h, sha1_h

            members, rom_crc_c, archive_md5_h, archive_sha1_h = await asyncio.to_thread(
                _hash_archive_entries, rom_crc_c, rom_md5_h, rom_sha1_h
            )

            # RAHasher extracts the ROM itself, independent of the member read.
            if calculate_hashes:
                ra_platform = meta_ra_handler.get_platform(rom.platform_slug)
                if ra_platform and ra_platform["ra_id"]:
                    rom_ra_h = await RAHasherService().calculate_hash(
                        ra_platform,
                        f"{abs_fs_path}/{rom.fs_name}",
                    )

            if members:
                rom_md5_h, rom_sha1_h = archive_md5_h, archive_sha1_h
                rom_file = await self._build_rom_file(
                    rom=rom,
                    rom_path=Path(rel_roms_path),
                    file_name=rom.fs_name,
                    file_hash=_make_file_hash(rom_crc_c, rom_md5_h, rom_sha1_h),
                    archive_members=members,
                )
            else:
                # Empty, malformed, unreadable, or all-excluded archive: hash the archive
                # file's raw bytes. We avoid `_calculate_rom_hashes` here because
                # it would decompress based on extension and end up hashing the
                # largest internal member, not the archive itself.
                # `archive_members` stays None.
                def _hash_raw_archive(crc: int) -> int:
                    for chunk in read_basic_file(rom_dir):
                        crc = binascii.crc32(chunk, crc)
                        if rom_md5_h:
                            rom_md5_h.update(chunk)
                        if rom_sha1_h:
                            rom_sha1_h.update(chunk)
                    return crc

                rom_crc_c = await asyncio.to_thread(_hash_raw_archive, rom_crc_c)
                rom_file = await self._build_rom_file(
                    rom=rom,
                    rom_path=Path(rel_roms_path),
                    file_name=rom.fs_name,
                    file_hash=_make_file_hash(rom_crc_c, rom_md5_h, rom_sha1_h),
                )
            rom_files.append(rom_file)
            _record_title_id_source(rom_dir, rom_file)
        else:
            if hashable_platform:
                crc_c, _, md5_h, _, sha1_h, _, chd_sha1_hash = await asyncio.to_thread(
                    self._calculate_rom_hashes,
                    Path(abs_fs_path, rom.fs_name),
                )

                # A single-file ROM spans exactly one file, so its ROM-level
                # hashes are that file's hashes.
                rom_crc_c, rom_md5_h, rom_sha1_h = crc_c, md5_h, sha1_h

                # Calculate the RA hash if the platform has a slug that matches a known RA slug
                if calculate_hashes:
                    ra_platform = meta_ra_handler.get_platform(rom.platform_slug)
                    if ra_platform and ra_platform["ra_id"]:
                        rom_ra_h = await RAHasherService().calculate_hash(
                            ra_platform,
                            f"{abs_fs_path}/{rom.fs_name}",
                        )

                file_hash = _make_file_hash(
                    crc_c, md5_h, sha1_h, chd_sha1_hash=chd_sha1_hash
                )
            else:
                file_hash = FileHash(
                    crc_hash="",
                    md5_hash="",
                    sha1_hash="",
                    chd_sha1_hash="",
                )

            rom_file = await self._build_rom_file(
                rom=rom,
                rom_path=Path(rel_roms_path),
                file_name=rom.fs_name,
                file_hash=file_hash,
            )
            rom_files.append(rom_file)
            _record_title_id_source(rom_dir, rom_file)

        # rom-converto reads new and changed rows, and reused rows it hasn't read yet.
        # Every row sits under the validated rom dir.
        converto_sources = [
            (path, rom_file)
            for rom_file in rom_files
            if rules.converto
            and rom_file.converto_read_at is None
            and _converto_may_read(
                path := abs_fs_path
                / Path(rom_file.full_path).relative_to(rel_roms_path),
                rom_file.category,
                rom_file.archive_members,
            )
        ]
        converto_recognized = await self._read_converto_infos(
            converto_sources,
            platform_firmware_dir(rom.platform_fs_slug, cnfg, rom.platform_slug),
        )

        # Same bytes parse to the same ids, and the stored rows already hold
        # what an earlier parse settled, categories included.
        files_unchanged = (
            existing_by_key is not None
            and len(rom_files) == len(existing_by_key)
            and (flat_reused or len(stored_categories) == len(rom_files))
        )
        reuse_title_ids = (
            reuse_title_ids
            and files_unchanged
            and not converto_recognized
            and rules.keeps_identity(rom, (s.rom_file for s in title_id_sources))
        )
        if not reuse_title_ids:
            # Switch reads every file for its content type. Elsewhere only playlists
            # and the first disc's set are read.
            first_disc: _TitleIdSource | None = None
            for source in sorted(title_id_sources, key=_TitleIdSource.order):
                playlist = is_playlist(source.rom_file)
                if first_disc is not None and not (
                    is_switch or playlist or source.is_disc_of_set(first_disc)
                ):
                    continue
                read = await _extract_title_id(source)
                if read and first_disc is None and not playlist:
                    first_disc = source
        # Only sigil settles a Switch file's content type, so a reused row keeps
        # the stored one unless this pass read a new one.
        if is_switch:
            for rom_file in rom_files:
                key = id(rom_file)
                if key in stored_categories and key not in settled_categories:
                    rom_file.category = stored_categories[key]

        if top_level_changed:
            crc_hash = crc32_to_hex(rom_crc_c) if rom_crc_c != DEFAULT_CRC_C else ""
            md5_hash = (
                rom_md5_h.hexdigest()
                if rom_md5_h and rom_md5_h.digest() != DEFAULT_MD5_H_DIGEST
                else ""
            )
            sha1_hash = (
                rom_sha1_h.hexdigest()
                if rom_sha1_h and rom_sha1_h.digest() != DEFAULT_SHA1_H_DIGEST
                else ""
            )
            ra_hash = rom_ra_h
        else:
            # Nothing was re-read at this level, so the stored hashes stand.
            crc_hash = rom.crc_hash or ""
            md5_hash = rom.md5_hash or ""
            sha1_hash = rom.sha1_hash or ""
            ra_hash = rom.ra_hash or ""

        return ParsedRomFiles(
            rom_files=rom_files,
            crc_hash=crc_hash,
            md5_hash=md5_hash,
            sha1_hash=sha1_hash,
            ra_hash=ra_hash,
            top_level_changed=top_level_changed,
            # rom-converto's file ids stand in only when extraction ran, so a
            # pass that skipped it can't blank the save target sigil wrote.
            identity=(
                RomIdentity.from_rom(rom)
                if reuse_title_ids
                else _rom_level_identity(
                    rom.platform_slug,
                    sigil_extractions,
                    rom_files if rules.converto and rules.title_ids else [],
                    RomIdentity.from_rom(rom),
                    (
                        disc_one_title_id(sigil_extractions[0].title_id, rom_files)
                        if sigil_extractions and not is_switch
                        else None
                    ),
                )
            ),
            embed_candidates=embed_candidates,
        )

    def _calculate_rom_hashes(
        self,
        file_path: Path,
        rom_crc_c: int = 0,
        rom_md5_h: Any = None,
        rom_sha1_h: Any = None,
    ) -> tuple[int, int, Any, Any, Any, Any, str]:
        """Hash one file, optionally folding its bytes into ROM-level accumulators.

        A ROM-level hash spans every top-level file of a multi-file ROM, so it
        can only be built by feeding each file through a second set of hashers.
        Callers that don't need one pass no accumulators, because a second pass
        over a chunk costs as much as the first.

        Returns:
            The file's and ROM-level hashes, then the embedded CHD SHA-1 ("" for
            a non-CHD file).
        """
        try:
            mime_type = detect_mime_type(file_path)
            chd_sha1_hash = (
                extract_chd_hash(file_path) if is_chd_file(file_path, mime_type) else ""
            )
            hashers = _FileHashers(rom_crc_c, rom_md5_h, rom_sha1_h)
            fed = hash_largest_member(file_path, hashers, mime_type)
            if fed is None:
                fed = hashers
                for chunk in read_basic_file(file_path):
                    fed.update(chunk)

            return (
                fed.crc_c,
                fed.rom_crc_c,
                fed.md5_h,
                fed.rom_md5_h,
                fed.sha1_h,
                fed.rom_sha1_h,
                chd_sha1_hash,
            )
        except FileNotFoundError, PermissionError:
            return (
                0,
                rom_crc_c,
                hashlib.md5(usedforsecurity=False),
                rom_md5_h,
                hashlib.sha1(usedforsecurity=False),
                rom_sha1_h,
                "",
            )

    async def _discover_structured_roms(
        self, structure: StructureTemplate, fs_slug: str
    ) -> list[FSRom]:
        """Discover a platform's roms following one library structure template.

        At the ``{game}`` terminal each file is a rom of its own and each folder
        is one multi-file rom. Hidden folders are never descended into.
        """
        dirs = [structure.platform_path(fs_slug)]
        for level in structure.levels:
            next_dirs: list[str] = []
            for directory in dirs:
                subs = await self.list_directories(directory)
                # A wildcard matches any folder, so the ones that are never a
                # game are dropped; naming one outright is an explicit opt-in.
                if level.literal is None:
                    subs = self.exclude_multi_roms(subs)
                for sub in subs:
                    if sub.startswith("."):
                        continue
                    if level.literal is not None and sub != level.literal:
                        continue
                    next_dirs.append(f"{directory}/{sub}")
            dirs = next_dirs

        fs_roms: list[FSRom] = []
        for directory in dirs:
            fs_roms += [
                build_empty_fs_rom(name, directory, flat=True)
                for name in self.exclude_single_files(await self.list_files(directory))
            ]
            fs_roms += [
                build_empty_fs_rom(name, directory, flat=False)
                for name in self.exclude_multi_roms(
                    await self.list_directories(directory)
                )
            ]
        return fs_roms

    async def _collect_fs_roms(self, platform: Platform) -> list[FSRom]:
        """Discover a platform's roms following its library structure.

        Several templates union, deduplicated by full path so an overlap does
        not surface a rom twice.
        """
        cnfg = cm.get_config()
        platform_path = cnfg.default_structure.platform_path(platform.fs_slug)
        structures = cnfg.platform_structure(platform.fs_slug)

        fs_roms: list[FSRom] = []
        seen: set[tuple[str, str]] = set()
        for structure in structures:
            for rom in await self._discover_structured_roms(
                structure, platform.fs_slug
            ):
                key = (rom["fs_path"], rom["fs_name"])
                if key in seen:
                    continue
                seen.add(key)
                fs_roms.append(rom)

        # A folder one template reads as a multi-file game can be a level another
        # template descends through (`{game}` + `{category}/{game}`). It is a
        # grouping level there, so drop it rather than surface its contents twice.
        grouping: set[str] = set()
        for path in {rom["fs_path"] for rom in fs_roms}:
            while len(path) > len(platform_path):
                grouping.add(path)
                path = path.rsplit("/", 1)[0]

        return [
            rom
            for rom in fs_roms
            if rom["flat"] or fs_rom_full_path(rom) not in grouping
        ]

    async def count_roms(self, platform: Platform) -> int:
        """Return the number of filesystem roms for a platform."""
        try:
            return len(await self._collect_fs_roms(platform))
        except FileNotFoundError as e:
            raise RomsNotFoundException(platform=platform.fs_slug) from e

    async def get_roms(self, platform: Platform) -> list[FSRom]:
        """Gets all filesystem roms for a platform

        Args:
            platform: platform where roms belong
        Returns:
            list with all the filesystem roms for a platform
        """
        try:
            fs_roms = await self._collect_fs_roms(platform)
        except FileNotFoundError as e:
            raise RomsNotFoundException(platform=platform.fs_slug) from e

        # Sorted in place, so a platform holding tens of thousands of entries
        # never has two full copies of the list alive.
        fs_roms.sort(key=lambda rom: (rom["fs_path"], rom["fs_name"]))

        return fs_roms

    def is_name_taken(self, old_name: str, new_name: str, fs_path: str) -> bool:
        """Whether renaming `old_name` to `new_name` would hit another file or folder."""
        new_path = f"{fs_path}/{new_name}"
        if not self.validate_path(new_path).exists(follow_symlinks=False):
            return False
        if new_name.casefold() != old_name.casefold() or not self.is_same_file(
            f"{fs_path}/{old_name}", new_path
        ):
            return True
        # A case-insensitive filesystem lists one entry for both spellings. If both
        # are listed, one links to the other and the move would destroy the target.
        entries = os.listdir(self.validate_path(fs_path))
        return old_name in entries and new_name in entries

    async def rename_fs_rom(self, old_name: str, new_name: str, fs_path: str) -> None:
        """Rename a rom's file or folder.

        Raises:
            RomAlreadyExistsException: A file or folder already has the new name.
        """
        if new_name == old_name:
            return

        new_path = f"{fs_path}/{new_name}"
        # Two gunicorn workers could otherwise both find the name free.
        async with redis_lock(
            rename_lock_key(new_path), timeout_seconds=RENAME_LOCK_TIMEOUT_SECONDS
        ):
            # shutil.move would nest the rom inside an existing folder.
            if self.is_name_taken(old_name, new_name, fs_path):
                raise RomAlreadyExistsException(new_name)

            await self.move_file_or_folder(f"{fs_path}/{old_name}", new_path)

    @staticmethod
    def moved_file_location(
        file: RomFile, fs_path: str, old_name: str, new_name: str
    ) -> dict[str, str] | None:
        """Where one of a rom's files sits once `rename_fs_rom` moved `old_name`
        (a folder's files keep their own names), or None when it did not move."""
        if file.file_path == fs_path and file.file_name == old_name:
            return {"file_name": new_name, "file_path": fs_path}
        old_root = f"{fs_path}/{old_name}"
        if file.file_path == old_root or file.file_path.startswith(f"{old_root}/"):
            moved = f"{fs_path}/{new_name}{file.file_path.removeprefix(old_root)}"
            return {"file_name": file.file_name, "file_path": moved}
        return None

    async def embed_switch_title_ids(self, parsed: ParsedRomFiles) -> str | None:
        """Rename each parsed Switch file to embed the title id read from it.

        Returns:
            The rom's new `fs_name` when the rom is itself one of the renamed
            files, else None.
        """
        renamed_rom_fs_name: str | None = None

        for candidate in parsed.embed_candidates:
            rom_file = candidate.rom_file
            new_name = await self._embed_switch_title_id_in_name(
                Path(rom_file.file_path, rom_file.file_name),
                candidate.extraction.title_id,
                candidate.extraction.version,
            )
            if new_name is None:
                continue
            rom_file.file_name = new_name
            if candidate.is_rom_level:
                renamed_rom_fs_name = new_name

        return renamed_rom_fs_name

    async def _embed_switch_title_id_in_name(
        self, rel_file_path: Path, title_id: str, title_version: int | None
    ) -> str | None:
        """Rename a Switch ROM file to embed ` [TITLEID][vVERSION]` before the
        extension.

        Args:
            rel_file_path: The file's path relative to the library root.
        Returns:
            The new file name, or None when the file was left untouched.
        """
        name = rel_file_path.name

        if switch.TITLE_ID_BRACKET_REGEX.search(name):
            log.debug(f"{name} already has an embedded title id, skipping rename")
            return None

        if not switch.TITLE_ID_REGEX.fullmatch(title_id):
            log.debug(f"Title id {title_id!r} is not a 16-hex value, skipping rename")
            return None

        version = title_version if title_version is not None else 0
        extension = compute_file_extension(name)
        new_name = (
            f"{compute_file_name_no_ext(name)} [{title_id.upper()}][v{version}]"
            f"{'.' + extension if extension else ''}"
        )

        try:
            await self.rename_fs_rom(name, new_name, rel_file_path.parent.as_posix())
        except RomAlreadyExistsException:
            log.warning(
                f"Cannot embed title id: target {new_name} already exists, skipping rename"
            )
            return None

        log.info(f"Embedded Switch title id: renamed {name} to {new_name}")
        return new_name

    def read_package_content_id(self, rom_file: RomFile) -> str | None:
        """Return the content ID in the header of a PlayStation `.pkg` file, or None."""
        if rom_file.file_extension.lower() != "pkg":
            return None
        return read_pkg_content_id(self.validate_path(rom_file.full_path))

    def read_small_json(self, rom_file: RomFile, max_size: int) -> object | None:
        """Parse a JSON file of at most `max_size` bytes, or return None."""
        try:
            with open(self.validate_path(rom_file.full_path), "rb") as fh:
                data = fh.read(max_size + 1)
            return json.loads(data) if len(data) <= max_size else None
        except OSError, ValueError:
            return None

    def find_rap_license(self, rom: Rom, content_id: str) -> tuple[RomFile, str] | None:
        """Return the rom's `.rap` license for `content_id` and its key as hex.

        The license named after `content_id` wins. A rom with one license uses it,
        unless that license is named after another content ID.
        """
        raps = [f for f in rom.files if f.file_extension.lower() == "rap"]
        content_id = content_id.upper()
        rap = next((f for f in raps if f.file_name_no_ext.upper() == content_id), None)
        # A license named after another content ID holds that content's key
        if (
            not rap
            and len(raps) == 1
            and not CONTENT_ID_REGEX.match(raps[0].file_name_no_ext.upper())
        ):
            rap = raps[0]
        if not rap:
            return None
        return rap, read_rap_key(self.validate_path(rap.full_path)) or ""

    def get_pico8_cover_url(
        self, platform_slug: str, fs_name: str, fs_path: str
    ) -> str | None:
        """Return a ``file://`` URL for a PICO-8 cartridge label, or ``None``.

        PICO-8 ``.p8.png`` files are valid PNG images whose visual content *is*
        the cartridge label/cover art.  When such a ROM is found we can use the
        file itself as the cover instead of fetching one from an external source.
        """
        if platform_slug == UPS.PICO and fs_name.lower().endswith(
            PICO8_CARTRIDGE_EXTENSION
        ):
            self.validate_path(f"{fs_path}/{fs_name}")
            return f"file://{fs_path}/{fs_name}"
        return None
