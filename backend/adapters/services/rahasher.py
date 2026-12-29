import asyncio
import re
import tempfile
import zipfile
from pathlib import Path

from handler.metadata.ra_handler import RAGamesPlatform
from logger.formatter import LIGHTMAGENTA
from logger.formatter import highlight as hl
from logger.logger import log
from utils.archives import extract_largest_archive_member
from utils.filesystem import COMPRESSED_FILE_EXTENSIONS
from utils.m3u import first_playlist_entry
from utils.platform_slugs import UniversalPlatformSlug as UPS
from utils.platform_slugs import fill_duplicate_slugs
from utils.psp_hasher import calculate_psp_ra_hash, is_psp_native_hash_file
from utils.rvz_hasher import (
    calculate_gamecube_ra_hash,
    calculate_wii_ra_hash,
    is_rvz_native_hash_file,
)

# Seconds for one file; RAHasher reads at most a few hundred MB of a disc.
_RAHASHER_TIMEOUT = 15 * 60

RAHASHER_VALID_HASH_REGEX = re.compile(r"[0-9a-f]{32}")

# The only archive format RAHasher decompresses itself (via miniz). Any other
# container is hashed as its raw archive bytes, silently producing a hash that
# matches nothing on RetroAchievements (issue #3808).
RAHASHER_NATIVE_ARCHIVE_EXTENSIONS: tuple[str, ...] = (".zip",)

# The zip methods miniz can inflate; RAHasher fails outright on any other.
RAHASHER_ZIP_METHODS: frozenset[int] = frozenset(
    {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
)


def _rahasher_reads_zip(file_path: Path) -> bool:
    """Whether RAHasher unzips this itself: one entry (directories count), stored or deflated."""
    try:
        with zipfile.ZipFile(file_path) as z:
            entries = z.infolist()
    except zipfile.BadZipFile, OSError:
        return False
    return (
        len(entries) == 1
        and not entries[0].is_dir()
        and entries[0].compress_type in RAHASHER_ZIP_METHODS
    )


# Disc descriptor / playlist files that point RAHasher at the real data
# tracks. Handing RAHasher one of these reproduces the hash a shell-expanded
# glob would, in priority order: a per-disc descriptor (.cue/.gdi) wins over
# an .m3u playlist so single-disc folders resolve to their own disc.
RA_DISC_DESCRIPTOR_EXTENSIONS: tuple[str, ...] = (".cue", ".gdi", ".m3u")


def _pick_ra_file(folder: Path) -> Path | None:
    """Pick a single real file to hand RAHasher for a folder-based ROM.

    RAHasher is launched without a shell, so it never expands a ``/*`` glob —
    it must be given a concrete file. Prefer a disc descriptor
    (``.cue``/``.gdi``/``.m3u``), which RAHasher follows to the referenced
    tracks; otherwise fall back to the largest file in the folder (a raw
    ``.iso``/``.bin`` image, or the main file of a multi-file cartridge set).
    Returns ``None`` when the folder is missing or holds no files.
    """
    if not folder.is_dir():
        return None
    try:
        files = [f for f in folder.iterdir() if f.is_file()]
    except OSError, PermissionError:
        return None
    if not files:
        return None

    def _size(p: Path) -> int:
        try:
            return p.stat().st_size
        except OSError, PermissionError:
            return -1

    for ext in RA_DISC_DESCRIPTOR_EXTENSIONS:
        matches = [f for f in files if f.name.lower().endswith(ext)]
        if matches:
            picked = max(matches, key=_size)
            return picked if _size(picked) >= 0 else None

    picked = max(files, key=_size)
    return picked if _size(picked) >= 0 else None


# Platforms whose hash algorithm requires an on-disk disc image
# (ISO9660/bin+cue/CHD). When the source file is an archive, RAHasher falls
# back to "buffer hash" mode which these consoles don't support, failing
# with "Unsupported console for buffer hash: <id>" after paying a full
# subprocess spawn.
RA_BUFFER_HASH_UNSUPPORTED: frozenset[UPS] = frozenset(
    {
        UPS.SEGACD,
        UPS.PSX,
        UPS.PS2,
        UPS.SATURN,
        UPS.DC,
        UPS.PSP,
        UPS._3DO,
        UPS.PC_FX,
        UPS.NEO_GEO_CD,
        UPS.TURBOGRAFX_CD,
        UPS.ATARI_JAGUAR_CD,
        UPS.WII,
    }
)

PLATFORM_SLUG_TO_RETROACHIEVEMENTS_ID: dict[UPS, int] = {
    UPS._3DO: 43,
    UPS.ACPC: 37,
    UPS.APPLEII: 38,
    UPS.ARCADE: 27,
    UPS.ARCADIA_2001: 73,
    UPS.ARDUBOY: 71,
    UPS.ATARI_JAGUAR_CD: 77,
    UPS.ATARI2600: 25,
    UPS.ATARI7800: 51,
    UPS.COLECOVISION: 44,
    UPS.DC: 40,
    UPS.ELEKTOR: 75,
    UPS.FAIRCHILD_CHANNEL_F: 57,
    UPS.FAMICOM: 7,
    UPS.FDS: 81,
    UPS.GAMEGEAR: 15,
    UPS.GB: 4,
    UPS.GBA: 5,
    UPS.GBC: 6,
    UPS.GENESIS: 1,
    UPS.INTELLIVISION: 45,
    UPS.INTERTON_VC_4000: 74,
    UPS.JAGUAR: 17,
    UPS.LYNX: 13,
    UPS.MEGA_DUCK_SLASH_COUGAR_BOY: 69,
    UPS.MSX: 29,
    UPS.MSX2: 29,
    UPS.N64: 2,
    UPS.NDS: 18,
    UPS.NEO_GEO_CD: 56,
    UPS.NEO_GEO_POCKET: 14,
    UPS.NEO_GEO_POCKET_COLOR: 14,
    UPS.NES: 7,
    UPS.NGC: 16,
    UPS.NINTENDO_DSI: 78,
    UPS.ODYSSEY_2: 23,
    UPS.PC_8000: 47,
    UPS.PC_8800_SERIES: 47,
    UPS.PC_FX: 49,
    UPS.POKEMON_MINI: 24,
    UPS.PSX: 12,
    UPS.PS2: 21,
    UPS.PSP: 41,
    UPS.SATURN: 39,
    UPS.SEGACD: 9,
    UPS.SEGA32: 10,
    UPS.SFAM: 3,
    UPS.SG1000: 33,
    UPS.SMS: 11,
    UPS.SNES: 3,
    UPS.TURBOGRAFX_CD: 76,
    UPS.TG16: 8,
    UPS.SUPERGRAFX: 8,
    UPS.UZEBOX: 80,
    UPS.VECTREX: 46,
    UPS.VIRTUALBOY: 28,
    UPS.WASM_4: 72,
    UPS.SUPERVISION: 63,
    UPS.WIN: 102,
    UPS.WII: 19,
    UPS.WONDERSWAN: 53,
    UPS.WONDERSWAN_COLOR: 53,
}

fill_duplicate_slugs(PLATFORM_SLUG_TO_RETROACHIEVEMENTS_ID)

RA_BUFFER_HASH_UNSUPPORTED_IDS: frozenset[int] = frozenset(
    PLATFORM_SLUG_TO_RETROACHIEVEMENTS_ID[ups] for ups in RA_BUFFER_HASH_UNSUPPORTED
)

PSP_RA_ID: int = PLATFORM_SLUG_TO_RETROACHIEVEMENTS_ID[UPS.PSP]
NGC_RA_ID: int = PLATFORM_SLUG_TO_RETROACHIEVEMENTS_ID[UPS.NGC]
WII_RA_ID: int = PLATFORM_SLUG_TO_RETROACHIEVEMENTS_ID[UPS.WII]
ARCADE_RA_ID: int = PLATFORM_SLUG_TO_RETROACHIEVEMENTS_ID[UPS.ARCADE]


class RAHasherError(Exception): ...


class RAHasherService:
    """Service to calculate RetroAchievements hashes using RAHasher."""

    async def calculate_hash(self, platform: RAGamesPlatform, file_path: str) -> str:
        # Skip the subprocess entirely when the file is an archive and the
        # RA platform needs an on-disk disc image. RAHasher would just spawn,
        # fail with "Unsupported console for buffer hash: {id}", and return
        # nothing, so we'd pay process-spawn overhead per ROM for no result.
        if file_path.lower().endswith(tuple(COMPRESSED_FILE_EXTENSIONS)):
            if platform["ra_id"] in RA_BUFFER_HASH_UNSUPPORTED_IDS:
                log.debug(
                    f"Skipping {hl('RAHasher', color=LIGHTMAGENTA)} for archived "
                    f"{platform['slug']} file {hl(file_path)}: "
                    f"disc-based platforms don't support buffer hashing"
                )
                return ""

        # For folder-based multi-file ROMs the path ends with /*. RAHasher is
        # launched without a shell (create_subprocess_exec), so it never expands
        # the glob: it receives the literal "*" and fails ("Could not open
        # track/file"). Resolve "/*" to a single real file: hash the largest
        # archive directly when the folder holds archives (or skip for disc
        # platforms that can't buffer-hash them), otherwise pick a disc
        # descriptor / track via _pick_ra_file.
        if file_path.endswith("/*"):
            folder = Path(file_path[:-2])

            def _find_archives() -> list[Path]:
                if not folder.is_dir():
                    return []
                return [
                    f
                    for f in folder.iterdir()
                    if f.is_file()
                    and f.name.lower().endswith(tuple(COMPRESSED_FILE_EXTENSIONS))
                ]

            archive_files = await asyncio.to_thread(_find_archives)
            if archive_files:
                if platform["ra_id"] in RA_BUFFER_HASH_UNSUPPORTED_IDS:
                    log.debug(
                        f"Skipping {hl('RAHasher', color=LIGHTMAGENTA)} for folder "
                        f"{hl(file_path)}: contains compressed files on disc-based platform"
                    )
                    return ""
                # Cartridge platform: buffer-hash the largest archive directly
                largest = await asyncio.to_thread(
                    max, archive_files, key=lambda f: f.stat().st_size
                )
                file_path = str(largest)
            else:
                # Folder of uncompressed disc tracks (the standard Redump
                # .cue + .bin layout, .gdi sets, multi-bin) or a multi-file
                # cartridge set. RAHasher never expands the "/*" glob itself,
                # so resolve it to a single real file; the disc descriptor
                # when present, otherwise the largest track.
                resolved = await asyncio.to_thread(_pick_ra_file, folder)
                if resolved is not None:
                    file_path = str(resolved)

        # Multi-disc .m3u playlists are followed by RAHasher itself, but only
        # to formats it can read. When the first playlist entry is a container
        # we hash natively (RVZ/WIA on GameCube/Wii, compressed ISO on PSP),
        # resolve the playlist to that disc so the native-hash dispatch below
        # sees it (issue #3797).
        if file_path.lower().endswith(".m3u"):
            entry = await asyncio.to_thread(first_playlist_entry, Path(file_path))
            if entry is not None:
                entry_str = str(entry)
                is_native_entry = (
                    platform["ra_id"] == PSP_RA_ID
                    and is_psp_native_hash_file(entry_str)
                ) or (
                    platform["ra_id"] in (NGC_RA_ID, WII_RA_ID)
                    and is_rvz_native_hash_file(entry_str)
                )
                if is_native_entry:
                    file_path = entry_str

        # RAHasher only decompresses single-entry .zip archives itself; any
        # other container gets hashed as its raw archive bytes, storing a hash that
        # matches nothing on RetroAchievements (issue #3808). Extract the ROM
        # to a temp file and hash that instead. Arcade is exempt: its RA hash
        # is the file's own basename, so the container format never matters
        # and extraction (which renames the file) would break it.
        lower_path = file_path.lower()
        if (
            lower_path.endswith(tuple(COMPRESSED_FILE_EXTENSIONS))
            and platform["ra_id"] != ARCADE_RA_ID
            and not (
                lower_path.endswith(RAHASHER_NATIVE_ARCHIVE_EXTENSIONS)
                and await asyncio.to_thread(_rahasher_reads_zip, Path(file_path))
            )
        ):
            with tempfile.TemporaryDirectory(prefix="romm_rahasher_") as tmp_dir:
                extracted = await asyncio.to_thread(
                    extract_largest_archive_member, Path(file_path), Path(tmp_dir)
                )
                if extracted is None:
                    log.debug(
                        f"Skipping {hl('RAHasher', color=LIGHTMAGENTA)} for "
                        f"{hl(file_path)}: could not extract a ROM from the archive"
                    )
                    return ""
                return await self._hash_resolved_file(platform, str(extracted))

        return await self._hash_resolved_file(platform, file_path)

    async def _hash_resolved_file(
        self, platform: RAGamesPlatform, file_path: str
    ) -> str:
        """Hash a single real file: natively for containers RAHasher can't
        read (PSP compressed ISOs, RVZ/WIA), via the RAHasher binary otherwise.
        """
        # PSP compressed-ISO containers (.cso/.ciso/.zso/.dax) can't be read by
        # RAHasher ("Could not open track"). Compute the PSP RA hash natively
        # from the container instead, decompressing only PARAM.SFO + EBOOT.BIN.
        # On failure we fall through to RAHasher (no worse than before).
        if platform["ra_id"] == PSP_RA_ID and is_psp_native_hash_file(file_path):
            native_hash = await asyncio.to_thread(calculate_psp_ra_hash, file_path)
            if native_hash:
                log.debug(
                    f"Computed native {hl('RA', color=LIGHTMAGENTA)} hash for PSP "
                    f"container {hl(file_path)}"
                )
                return native_hash

        # GameCube/Wii RVZ and WIA images can't be read by RAHasher ("Not a
        # Gamecube disc" / "Not a supported Wii file"). Compute the RA hash
        # natively instead, reconstructing only the disc byte ranges the hash
        # covers. On failure we fall through to RAHasher (no worse than before).
        if platform["ra_id"] in (NGC_RA_ID, WII_RA_ID) and is_rvz_native_hash_file(
            file_path
        ):
            native_hash = await asyncio.to_thread(
                (
                    calculate_gamecube_ra_hash
                    if platform["ra_id"] == NGC_RA_ID
                    else calculate_wii_ra_hash
                ),
                file_path,
            )
            if native_hash:
                log.debug(
                    f"Computed native {hl('RA', color=LIGHTMAGENTA)} hash for "
                    f"{platform['slug']} RVZ/WIA image {hl(file_path)}"
                )
                return native_hash

        log.debug(
            f"Executing {hl('RAHasher', color=LIGHTMAGENTA)} for platform: {hl(platform['slug'], color=LIGHTMAGENTA)} - file: {hl(file_path)}"
        )
        args = (str(platform["ra_id"]), file_path)

        try:
            proc = await asyncio.create_subprocess_exec(
                "RAHasher",
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            log.error("RAHasher executable not found in PATH")
            return ""

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=_RAHASHER_TIMEOUT
            )
        except asyncio.CancelledError:
            proc.kill()
            raise
        except TimeoutError:
            proc.kill()
            await proc.wait()
            log.error(f"RAHasher took over {_RAHASHER_TIMEOUT}s on {hl(file_path)}")
            return ""

        if proc.returncode != 0:
            log.error(
                f"RAHasher failed with code {proc.returncode}. "
                f"stderr={stderr.decode(errors='replace')!r}"
            )
            return ""

        file_hash = stdout.decode(errors="replace").strip()
        if not file_hash:
            log.error(
                f"RAHasher returned an empty hash for file {file_path} (platform ID: {platform['ra_id']})"
            )
            return ""

        match = RAHASHER_VALID_HASH_REGEX.search(file_hash)
        if not match:
            log.error(
                f"RAHasher returned invalid hash {file_hash} for file {file_path} (platform ID: {platform['ra_id']})"
            )
            return ""

        return match.group(0)
