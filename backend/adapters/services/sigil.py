import asyncio
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from logger.formatter import highlight as hl
from logger.logger import log
from models.rom import Rom, RomFile, RomFileCategory
from utils.filesystem import COMPRESSED_FILE_SUFFIXES
from utils.m3u import first_playlist_entry, playlist_discs
from utils.platform_slugs import UniversalPlatformSlug as UPS

try:
    import sigil
except ImportError:
    sigil = None

# The platforms whose files a scan reads with sigil, for a title id or for what
# their saves depend on.
SIGIL_EXTRACT_PLATFORM_SLUGS: Final[dict[str, str]] = {
    UPS.PSP: "psp",
    UPS.PSX: "psx",
    UPS.PS2: "ps2",
    UPS.PSVITA: "psvita",
    UPS.SWITCH: "switch",
    UPS.SWITCH_2: "switch",
    UPS.N3DS: "3ds",
    UPS.WII: "wii",
    UPS.WIIU: "wiiu",
    UPS.NGC: "gamecube",
    UPS.DC: "dreamcast",
    UPS.PS3: "ps3",
    UPS.PS4: "ps4",
    UPS.XBOX: "xbox",
    UPS.XBOX360: "xbox360",
    UPS.N64: "n64",
    UPS.GB: "gb",
    UPS.GBC: "gbc",
    UPS.GBA: "gba",
    UPS.GENESIS: "genesis",
}

# Platforms whose save folder is named by the title id, so a title id only
# rom-converto read (no sigil save target) still places the saves.
_TITLE_ID_IS_SAVE_ID_PLATFORM_SLUGS: Final = frozenset({UPS.XBOX360})

# The platforms sigil collects and restores saves for. Saturn, Sega CD, DS and
# the Sega cartridge saves carry no title id, so sigil restores them without one.
SIGIL_RESTORE_PLATFORM_SLUGS: Final[dict[str, str]] = {
    **SIGIL_EXTRACT_PLATFORM_SLUGS,
    UPS.SATURN: "saturn",
    UPS.SEGACD: "segacd",
    UPS.NDS: "nds",
    UPS.SEGA32: "32x",
    UPS.SMS: "sms",
    UPS.GAMEGEAR: "gamegear",
}

# Cartridge platforms with no sigil converter, whose stored save is already the
# file every emulator for them reads.
NATIVE_SAVE_PLATFORM_SLUGS: Final = frozenset(
    {
        UPS.NES,
        UPS.FAMICOM,
        UPS.SNES,
        UPS.SFAM,
    }
)

# The Switch family in RomM's own terms. Its headers need prod.keys to decrypt,
# and it is the only family whose files may carry their title id in the filename.
SWITCH_PLATFORM_SLUGS: Final = frozenset({UPS.SWITCH, UPS.SWITCH_2})

# Sigil reads the binary inside a zip in place, but opens no other archive.
UNREADABLE_ARCHIVE_SUFFIXES: Final = tuple(
    suffix for suffix in COMPRESSED_FILE_SUFFIXES if suffix != ".zip"
)


# The stored SigilResult fields a game's saves depend on, by RomFile column.
_SAVE_RESULT_COLUMNS: Final[dict[str, str]] = {
    "raw_serial": "raw_serial",
    "sigil_features": "features",
    "n64_header": "n64_header",
    "n64_md5": "n64_md5",
    "n64_md5_n64": "n64_md5_n64",
    "n64_sha256": "n64_sha256",
    "n64_gopher64_name": "n64_gopher64_name",
    "xbox_signature_key": "xbox_signature_key",
    "header_title": "header_title",
    "genesis_ram_type": "genesis_ram_type",
    "genesis_ram_start": "genesis_ram_start",
    "genesis_ram_end": "genesis_ram_end",
}
# The SigilResult fields a scan stores on each RomFile, by column. Sigil takes no
# disc number back when it collects or restores a save.
_SIGIL_RESULT_COLUMNS: Final[dict[str, str]] = {
    **_SAVE_RESULT_COLUMNS,
    "disc_number": "disc_number",
    "disc_count": "disc_count",
}
# Every RomFile column a sigil read sets.
SIGIL_FILE_COLUMNS: Final = (*_SIGIL_RESULT_COLUMNS, "playlist_title_ids")


def sigil_binding() -> Any:
    """The `sigil` module, or None when this build has no binding."""
    return sigil


# Files the current scan skipped because RomM holds no keys for their headers.
# A context var, so scans overlapping in one process (DEV_MODE) keep their own.
_needs_key_paths: ContextVar[set[str] | None] = ContextVar(
    "sigil_needs_key_paths", default=None
)


def begin_scan() -> None:
    _needs_key_paths.set(set())


def log_scan_summary() -> None:
    """Say how many encrypted Switch files this scan left without a title id."""
    paths = _needs_key_paths.get()
    if not paths:
        return
    log.info(
        f"{hl(str(len(paths)))} encrypted Switch files got no title id: "
        "RomM doesn't decrypt Switch files. Decrypted dumps, or a client "
        "holding your keys, can identify them."
    )


@dataclass(frozen=True)
class SigilExtractionResult:
    title_id: str
    save_target: str
    usage: str
    content_type: str | None = None
    version: int | None = None
    raw_serial: str = ""
    features: int = 0
    n64_header: str = ""
    n64_md5: str = ""
    n64_md5_n64: str = ""
    n64_sha256: str = ""
    n64_gopher64_name: str = ""
    xbox_signature_key: str = ""
    header_title: str = ""
    genesis_ram_type: int = 0
    genesis_ram_start: int = 0
    genesis_ram_end: int = 0
    disc_number: int = 0
    disc_count: int = 0
    # Each listed disc's title id, disc 1 first, when the file read is a playlist.
    playlist_title_ids: tuple[str, ...] | None = None

    def file_columns(self) -> dict[str, Any]:
        """The `SIGIL_FILE_COLUMNS` values this read stores, None where it read nothing."""
        columns: dict[str, Any] = {
            column: getattr(self, field) or None
            for column, field in _SIGIL_RESULT_COLUMNS.items()
        }
        # 0 records a read that found no features, so a stored game can tell it
        # apart from a file sigil never read.
        columns["sigil_features"] = self.features
        columns["playlist_title_ids"] = (
            list(self.playlist_title_ids)
            if self.playlist_title_ids is not None
            else None
        )
        return columns


@dataclass(frozen=True)
class SigilGame:
    """A ROM's game as sigil's collect and restore take it."""

    result: "sigil.SigilResult"
    # Every id the game's saves may carry: each disc's title id, disc 1 first.
    game_ids: tuple[str, ...]


class SigilService:
    """Service to extract platform-native title ids from ROM binaries via the
    optional `sigil` cffi binding."""

    @classmethod
    def is_enabled(cls) -> bool:
        """Whether this build can read title ids at all.

        The results alone can't say: an absent binding looks like a file with
        no title id.
        """
        return sigil is not None

    async def extract_title_id(
        self,
        platform_slug: str,
        file_path: str,
    ) -> SigilExtractionResult | None:
        if sigil is None:
            return None

        sigil_slug = SIGIL_EXTRACT_PLATFORM_SLUGS.get(platform_slug)
        if sigil_slug is None:
            return None

        if not file_path.lower().endswith(".m3u"):
            result = await self._extract(sigil_slug, file_path)
            return self._extraction(result) if result else None

        # A playlist is identified by its first disc, and lists the rest.
        playlist = Path(file_path)
        entry = await asyncio.to_thread(first_playlist_entry, playlist)
        if entry is None:
            return None
        result = await self._extract(sigil_slug, str(entry))
        if result is None:
            return None
        title_ids = [result.title_id]
        for disc in await asyncio.to_thread(playlist_discs, playlist):
            if disc != entry and (other := await self._extract(sigil_slug, str(disc))):
                title_ids.append(other.title_id)
        return replace(
            self._extraction(result),
            playlist_title_ids=tuple(t for t in title_ids if t),
            # The playlist itself is no disc of the set.
            disc_number=0,
            disc_count=0,
        )

    @staticmethod
    async def _extract(sigil_slug: str, file_path: str) -> "sigil.SigilResult | None":
        if file_path.lower().endswith(UNREADABLE_ARCHIVE_SUFFIXES):
            return None
        try:
            return await asyncio.to_thread(
                sigil.extract, file_path, platform=sigil_slug, filename_fallback=False
            )
        # A Switch header RomM holds no keys for, reported in the scan summary.
        except sigil.SigilNeedsKeyError as exc:
            if (paths := _needs_key_paths.get()) is not None:
                paths.add(file_path)
            log.debug(f"Sigil found no title id for {file_path}: {exc}")
            return None
        # Expected for arbitrary library files: no title id, a format sigil
        # can't parse, or a truncated file.
        except (
            sigil.SigilNotFoundError,
            sigil.SigilUnsupportedFormatError,
            sigil.SigilIOError,
        ) as exc:
            log.debug(f"Sigil found no title id for {file_path}: {exc}")
            return None
        except Exception as exc:
            log.error(f"Sigil extraction failed for {file_path}: {exc}")
            return None

    @staticmethod
    def _extraction(result: "sigil.SigilResult") -> SigilExtractionResult:
        raw_content_type = getattr(result, "switch_content_type", None)
        content_type = (
            raw_content_type if raw_content_type not in (None, "", "unknown") else None
        )

        return SigilExtractionResult(
            title_id=result.title_id,
            # sigil calls this save_id; RomM's name for it is save_target.
            save_target=result.save_id,
            usage=result.usage,
            content_type=content_type,
            # Version 0 is a valid base-game version, so keep the int as-is;
            # a missing field (non-Switch, older binding) maps to None.
            version=getattr(result, "title_version", None),
            **{
                field: getattr(result, field)
                for field in _SIGIL_RESULT_COLUMNS.values()
            },
        )

    @staticmethod
    def stored_game(
        rom: Rom, rom_files: Iterable[RomFile], content_file: RomFile | None = None
    ) -> SigilGame | None:
        """The game sigil identified at scan time, from the columns of a file
        holding the ROM's title id; None without the binding or a restorable platform.

        Args:
            content_file: the file the emulator loads, read first, since revisions
                in one folder share a title id but not their hashes.
        """
        sigil_slug = SIGIL_RESTORE_PLATFORM_SLUGS.get(rom.platform_slug)
        if sigil is None or sigil_slug is None:
            return None

        own_files = sorted(
            (f for f in rom_files if f.category in (None, RomFileCategory.GAME)),
            key=lambda f: f.listing_order,
        )
        source = next(
            (
                f
                for f in (*((content_file,) if content_file else ()), *own_files)
                if f.sigil_features is not None
                and (f.title_id or None) == (rom.title_id or None)
            ),
            None,
        )
        game_ids = dict.fromkeys(
            title_id
            for title_id in (
                rom.title_id,
                *(f.title_id for f in own_files),
                *(t for f in own_files for t in f.playlist_title_ids or ()),
            )
            if title_id
        )
        # A field with nothing stored is left out, so it takes sigil's own default.
        stored = {
            field: value
            for column, field in _SAVE_RESULT_COLUMNS.items()
            if source and (value := getattr(source, column)) is not None
        }
        save_id = rom.save_target or (
            rom.title_id
            if rom.platform_slug in _TITLE_ID_IS_SAVE_ID_PLATFORM_SLUGS
            else None
        )
        return SigilGame(
            result=sigil.SigilResult.persisted(
                platform=sigil_slug,
                title_id=rom.title_id or "",
                save_id=save_id or "",
                **{"features": 0, **stored},
            ),
            game_ids=tuple(game_ids),
        )
