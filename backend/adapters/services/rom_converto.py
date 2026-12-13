import asyncio
import contextlib
import json
import os
import re
import resource
import shutil
import tempfile
from dataclasses import dataclass
from itertools import batched
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final

from config import (
    LIBRARY_BASE_PATH,
    ROM_CONVERTO_ENABLED,
    ROM_CONVERTO_MAX_CONCURRENCY,
    ROM_CONVERTO_TIMEOUT,
    ROMM_TMP_PATH,
)
from logger.formatter import LIGHTMAGENTA
from logger.formatter import highlight as hl
from logger.logger import log
from models.limits import TITLE_ID_MAX_LENGTH
from utils.archives import ArchiveReadError, list_archive_members, read_archive_member
from utils.filesystem import SERVED_FILE_MODE
from utils.platform_slugs import UniversalPlatformSlug as UPS

if TYPE_CHECKING:
    from models.rom import RomArchiveMember, RomFile

# Wider than the conversion targets: `info` only reads headers, so every
# platform it can pull a title id or serial from counts.
CONVERTO_PLATFORM_SLUGS: Final[frozenset[str]] = frozenset(
    {
        UPS.N3DS,
        UPS.NDS,
        UPS.PSP,
        UPS.PSVITA,
        UPS.PSX,
        UPS.PS2,
        UPS.PS3,
        UPS.NGC,
        UPS.WII,
        UPS.WIIU,
        UPS.SWITCH,
        UPS.SWITCH_2,
        UPS.XBOX,
        UPS.XBOX360,
    }
)

# The capabilities probe must never hang scan/download paths; a real
# manifest print is instant.
_PROBE_TIMEOUT_SECONDS = 30

_STDERR_TAIL_BYTES = 400

_BINARY: Final = "rom-converto"

CUE_EXT: Final = ".cue"
M3U_EXT: Final = ".m3u"
BOM: Final = "\ufeff"
# No file name can contain it, and `Path.stat()` raises ValueError, not OSError, on one.
NUL: Final = chr(0)
# What the CLI trims and splits words on (Rust's Unicode White_Space); Python's
# str.strip and str.split also take \x1c-\x1f.
RUST_WHITESPACE: Final = (
    "\t\n\v\f\r \x85\xa0\u1680"
    + "".join(chr(c) for c in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000"
)
# A run of anything else is one word of a cue line.
_CUE_WORD: Final = re.compile(f"[^{re.escape(RUST_WHITESPACE)}]+")
# Cue sheets and playlists run to a few KiB. The cap keeps reads small and far below
# the CLI's 16 MiB line cut, past which RomM and the CLI would parse a line differently.
SHEET_MAX_BYTES: Final = 1024**2
# The most discs one EBOOT holds (rom-converto's MAX_DISCS), so the most a playlist
# converting to one may list.
PBP_MAX_DISCS: Final = 5
# The disc formats `psx to-pbp` reads from a playlist.
PLAYLIST_DISC_EXTS: Final = (CUE_EXT, ".chd")

# The archives the CLI opens to read the image inside; a bare `.gz` is not a container.
ARCHIVE_SUFFIXES: Final[tuple[str, ...]] = (
    ".tar.gz",
    ".tgz",
    ".zip",
    ".7z",
    ".tar",
    ".rar",
)

# Bounds one run's output, which carries every file's embedded images as JSON.
INFO_RUN_MAX_FILES: Final = 64

_PSP_TITLE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Z]{4}[0-9]{5}")


class RomConvertoError(Exception): ...


class RomConvertoBinaryNotFoundError(RomConvertoError): ...


class RomConvertoTimeoutError(RomConvertoError): ...


class RomConvertoOperationError(RomConvertoError):
    """A conversion command exited nonzero."""


class RomConvertoUnsafeSourceError(RomConvertoError):
    """A cue sheet or playlist reads outside its own folder, or is too large to check."""


# A library never stores these outputs: `xbox convert` keeps only a dump's game
# partition, `psx to-pbp` leaves out subchannel data and has no way back, and
# `cue to-iso` keeps only the first track.
_LOSSY_ARGV: Final[frozenset[tuple[str, ...]]] = frozenset(
    {("xbox", "convert"), ("psx", "to-pbp"), ("cue", "to-iso")}
)


@dataclass(frozen=True)
class RomConvertoInfo:
    # Rendered the way sigil renders the same platform's id, so either
    # extractor can fill `Rom.title_id` interchangeably.
    title_id: str | None = None
    title_version: int | None = None


@dataclass(frozen=True)
class Operation:
    """A subcommand bringing `input_exts` files to `target`; source and output are appended to `argv`."""

    target: str
    platforms: frozenset[str]
    argv: tuple[str, ...]
    input_exts: frozenset[str]
    output_ext: str

    @property
    def lossless(self) -> bool:
        return self.argv not in _LOSSY_ARGV

    def output_name(self, src: Path, input_ext: str) -> str:
        """Drop an archive suffix and a matching `input_ext`, then append the output extension."""
        name = src.name
        for suffix in ARCHIVE_SUFFIXES:
            if name.lower().endswith(suffix):
                name = name[: -len(suffix)]
                break
        if name.lower().endswith(input_ext.lower()):
            name = name[: -len(input_ext)]
        return f"{name}{self.output_ext}"


def _op(
    target: str,
    platforms: set[UPS],
    argv: str,
    input_exts: str,
    output_ext: str,
) -> Operation:
    return Operation(
        target=target,
        platforms=frozenset(platforms),
        argv=tuple(argv.split()),
        input_exts=frozenset(input_exts.split()),
        output_ext=output_ext,
    )


_DVD_PLATFORMS = {UPS.PSP, UPS.PS2}
_CD_PLATFORMS = {UPS.PSX, UPS.SATURN, UPS.SEGACD, UPS.DC}

# The CLI's single-file format conversions. Decrypt/encrypt and directory-shaped
# operations (Wii U packs, Switch merge/split, `extract`, Xbox 360 GoD) are left out.
OPERATIONS: Final[tuple[Operation, ...]] = (
    # 3DS
    # The CLI refuses an encrypted ROM, so --decrypt uses the keys in the 3DS bios folder.
    # Library conversion therefore replaces an encrypted dump with a decrypted one.
    _op("z3ds", {UPS.N3DS}, "ctr compress --decrypt", ".cia", ".zcia"),
    _op("z3ds", {UPS.N3DS}, "ctr compress --decrypt", ".cci .3ds", ".zcci"),
    _op("z3ds", {UPS.N3DS}, "ctr compress --decrypt", ".cxi", ".zcxi"),
    _op("cia", {UPS.N3DS}, "ctr decompress", ".zcia", ".cia"),
    _op("cia", {UPS.N3DS}, "ctr convert", ".3ds .cci", ".cia"),
    _op("cci", {UPS.N3DS}, "ctr decompress", ".zcci", ".cci"),
    _op("cci", {UPS.N3DS}, "ctr convert", ".cia", ".cci"),
    # Sony discs
    _op("iso", _DVD_PLATFORMS, "cso decompress", ".cso .zso .dax", ".iso"),
    # CD-mode CHDs extract to .bin/.cue, so only DVD platforms get this.
    _op("iso", _DVD_PLATFORMS, "chd extract", ".chd", ".iso"),
    _op("iso", _DVD_PLATFORMS, "cue to-iso", ".cue", ".iso"),
    _op("iso", {UPS.PSP}, "psp to-iso", ".pbp", ".iso"),
    _op("cso", _DVD_PLATFORMS, "cso compress --format cso", ".iso", ".cso"),
    _op("cso", _DVD_PLATFORMS, "chd to-cso --format cso", ".chd", ".cso"),
    _op("zso", _DVD_PLATFORMS, "cso compress --format zso", ".iso", ".zso"),
    _op("zso", _DVD_PLATFORMS, "chd to-cso --format zso", ".chd", ".zso"),
    _op("chd", _DVD_PLATFORMS | _CD_PLATFORMS, "chd compress", ".cue .iso", ".chd"),
    _op("chd", _DVD_PLATFORMS, "cso to-chd", ".cso .zso .dax", ".chd"),
    # The EBOOT the PSP's PS1 emulator runs. A playlist's discs share one EBOOT only
    # with psp_pops_multidisc_table in the bios folder's psp.keys; the CLI refuses without it.
    _op("pbp", {UPS.PSX}, "psx to-pbp", ".chd .cue .m3u", ".pbp"),
    # GameCube / Wii
    _op("rvz", {UPS.NGC}, "dol compress", ".iso .gcm", ".rvz"),
    _op("rvz", {UPS.NGC}, "dol migrate", ".gcz .nkit.iso .nkit.gcz", ".rvz"),
    _op("iso", {UPS.NGC}, "dol decompress", ".rvz", ".iso"),
    _op("rvz", {UPS.WII}, "rvl compress", ".iso .wbfs", ".rvz"),
    _op("rvz", {UPS.WII}, "rvl migrate", ".wia .gcz .nkit.iso .nkit.gcz", ".rvz"),
    _op("iso", {UPS.WII}, "rvl decompress", ".rvz", ".iso"),
    _op("wbfs", {UPS.WII}, "rvl decompress", ".rvz", ".wbfs"),
    # Switch (prod.keys resolved by the CLI itself)
    _op("nsz", {UPS.SWITCH, UPS.SWITCH_2}, "nx compress", ".nsp", ".nsz"),
    _op("xcz", {UPS.SWITCH, UPS.SWITCH_2}, "nx compress", ".xci", ".xcz"),
    _op("nsp", {UPS.SWITCH, UPS.SWITCH_2}, "nx decompress", ".nsz", ".nsp"),
    _op("xci", {UPS.SWITCH, UPS.SWITCH_2}, "nx decompress", ".xcz", ".xci"),
    # Xbox
    _op("xiso", {UPS.XBOX}, "xbox convert", ".iso", ".xiso"),
    _op("zar", {UPS.XBOX360}, "xenon compress", ".iso", ".zar"),
)

# Targets that store the image as-is, so converting to one can grow the file.
UNCOMPRESSED_TARGETS: Final[frozenset[str]] = frozenset(
    {"cci", "cia", "iso", "nsp", "wbfs", "xci", "xiso"}
)


# Platform slug -> the targets a library can be stored in.
LIBRARY_TARGETS_BY_PLATFORM: Final[dict[str, frozenset[str]]] = {
    slug: frozenset(
        op.target for op in OPERATIONS if slug in op.platforms and op.lossless
    )
    for slug in sorted(
        {slug for op in OPERATIONS if op.lossless for slug in op.platforms}
    )
}


# Extensions whose format goes by another name than the extension itself.
_FORMAT_ALIASES: Final[dict[str, str]] = {
    ".3ds": "cci",
    ".gcm": "iso",
    ".zcci": "z3ds",
    ".zcia": "z3ds",
    ".zcxi": "z3ds",
}
_KNOWN_EXTS: Final[frozenset[str]] = frozenset(
    {ext for op in OPERATIONS for ext in (*op.input_exts, op.output_ext)}
    | _FORMAT_ALIASES.keys()
)
# The CLI's commands also pick these from an archive (`chd compress` .gdi/.avi, `ctr`
# .3dsx/.z3dsx, `nx` .nca/.ncz), so one beside the image makes its pick ambiguous.
# A playlist is never the image: an archived one is refused, not read.
_ARCHIVE_IMAGE_EXTS: Final[frozenset[str]] = (_KNOWN_EXTS - {M3U_EXT}) | {
    ".gdi",
    ".avi",
    ".3dsx",
    ".z3dsx",
    ".nca",
    ".ncz",
}


def is_archive(file_name: str) -> bool:
    """Whether `file_name` has an archive suffix the CLI opens."""
    return file_name.lower().endswith(ARCHIVE_SUFFIXES)


def is_playlist(file_name: str) -> bool:
    """Whether `file_name` is an .m3u playlist."""
    return file_name.lower().endswith(M3U_EXT)


def conversion_source(rom_file: RomFile) -> tuple[str, int] | None:
    """The name and size of the image a conversion reads (the file itself, or an archive's single recorded image), or None when an archive records no image or several."""
    if not is_archive(rom_file.file_name):
        return rom_file.file_name, rom_file.file_size_bytes
    source: tuple[str, int] | None = None
    for member in rom_file.archive_members or []:
        name = member["name"].lower()
        if not any(name.endswith(ext) for ext in _ARCHIVE_IMAGE_EXTS):
            continue
        if source is not None:
            return None
        source = member["name"], member["size"]
    return source


def file_format(file_name: str) -> str:
    """The format `file_name` is in, as a target name or its extension (`nkit-iso`)."""
    name = file_name.lower()
    ext = max((e for e in _KNOWN_EXTS if name.endswith(e)), key=len, default=None)
    if ext is None:
        return Path(name).suffix.lstrip(".")
    return _FORMAT_ALIASES.get(ext, ext.lstrip(".").replace(".", "-"))


def canonical_format(name: str) -> str:
    """The target name a client means by `name`, so `3ds` reads as `cci`."""
    return _FORMAT_ALIASES.get(f".{name}", name)


def normalize_platform_formats(raw: dict[str, str]) -> dict[str, str]:
    """`raw` with slugs and library targets trimmed and lowercased.

    Raises:
        ValueError: A platform has no library targets, or a target isn't one of them.
    """
    cleaned = {
        str(slug).strip().lower(): str(target).strip().lower()
        for slug, target in raw.items()
    }
    for slug, target in cleaned.items():
        targets = LIBRARY_TARGETS_BY_PLATFORM.get(slug)
        if targets is None:
            raise ValueError(
                f"rom-converto has no library formats for {slug!r}. "
                f"Supported: {sorted(LIBRARY_TARGETS_BY_PLATFORM)}."
            )
        if target not in targets:
            raise ValueError(
                f"{target!r} is not a conversion target for {slug}. "
                f"Valid options: {sorted(targets)}."
            )
    return cleaned


def resolve_operation(
    platform_slug: str, target: str, file_name: str, *, lossless: bool = False
) -> tuple[Operation, str] | None:
    """The operation and matched extension bringing `file_name` to `target`, or None if none applies."""
    name = file_name.lower()
    best: tuple[Operation, str] | None = None
    for op in OPERATIONS:
        if op.target != target or platform_slug not in op.platforms:
            continue
        if lossless and not op.lossless:
            continue
        for ext in op.input_exts:
            # Prefer the longer extension so `.nkit.iso` is not read as `.iso`.
            if name.endswith(ext) and (best is None or len(ext) > len(best[1])):
                best = (op, ext)
    return best


def download_targets(platform_slug: str, file_name: str) -> list[str]:
    """The formats a download of `file_name` can be converted to, not counting the one it is stored in."""
    stored = file_format(file_name)
    targets = {op.target for op in OPERATIONS if platform_slug in op.platforms}
    return sorted(
        target
        for target in targets
        if target != stored and resolve_operation(platform_slug, target, file_name)
    )


def _read_sheet(path: Path) -> str:
    """The text of `path`, refusing a file larger than `SHEET_MAX_BYTES`.

    Raises:
        RomConvertoUnsafeSourceError: `path` is larger than `SHEET_MAX_BYTES`.
    """
    with path.open("rb") as sheet:
        data = sheet.read(SHEET_MAX_BYTES + 1)
    if len(data) > SHEET_MAX_BYTES:
        raise RomConvertoUnsafeSourceError(
            f"{path.name} is larger than RomM allows for a cue sheet or playlist"
        )
    return data.decode("utf-8", errors="replace")


def _cue_file_name(line: str, *, any_case: bool = False) -> str | None:
    """The track a cue `FILE` line names, or None for any other line; `any_case` accepts the keyword in any letter case or behind a BOM, unlike the CLI."""
    parts = _CUE_WORD.findall(line)
    if not parts or (parts[0].lstrip(BOM).upper() if any_case else parts[0]) != "FILE":
        return None
    # The CLI takes everything between the first and last quote, or the bare second word.
    start, end = line.find('"'), line.rfind('"')
    if start != -1:
        return line[start + 1 : end] if start < end else ""
    # Lenient players also take a bare name with no file type after it.
    return parts[1] if len(parts) >= (2 if any_case else 3) else ""


def cue_track_names(text: str, cue_name: str) -> list[str]:
    """The safe FILE names that own at least one TRACK, in cue order.

    Raises:
        RomConvertoUnsafeSourceError: A FILE line, in any keyword case, is not a plain file name in the cue's folder or holds a NUL byte.
    """
    tracks: list[str] = []
    pending: str | None = None
    # Split on "\n" alone so a lone \r stays inside its line, as it does for the CLI,
    # which also drops leading BOMs from every line.
    for line in (raw.lstrip(BOM) for raw in text.split("\n")):
        name = _cue_file_name(line)
        # The CLI joins the name onto the cue's folder, so `..` or `/` would read any
        # file; the check reads every keyword case so it never trails the CLI's parse.
        for candidate in (name, _cue_file_name(line, any_case=True)):
            if candidate is None:
                continue
            if NUL in candidate:
                raise RomConvertoUnsafeSourceError(
                    f"{cue_name} names a track with a NUL byte"
                )
            if candidate in ("", ".", "..") or Path(candidate).name != candidate:
                raise RomConvertoUnsafeSourceError(
                    f"{cue_name} references a track outside its folder"
                )
        if name is None:
            if pending is not None and _CUE_WORD.findall(line)[:1] == ["TRACK"]:
                tracks.append(pending)
                pending = None
            continue
        pending = name
    return tracks


def cue_file_names(text: str) -> list[str]:
    """Every FILE name, in any keyword case and with or without a track, as lenient players read a sheet."""
    return [
        name
        for line in text.splitlines()
        if (name := _cue_file_name(line, any_case=True))
    ]


def cue_tracks(cue: Path) -> list[Path]:
    """The track files a cue sheet references, all beside it.

    Raises:
        RomConvertoUnsafeSourceError: A track is not a plain file name in the cue's folder,
            holds a NUL byte, or the cue is larger than `SHEET_MAX_BYTES`.
    """
    return [cue.with_name(name) for name in cue_track_names(_read_sheet(cue), cue.name)]


def check_cue_tracks(src: Path, *, playlists: bool = False) -> None:
    """Refuse `src` when it is, or is an archive holding, a cue with a track outside its folder.

    Args:
        playlists: Also refuse an archive holding an .m3u, which the CLI could open unchecked.

    Raises:
        RomConvertoUnsafeSourceError: A track is not a plain file name, an archive's cues
            can't be read, or `playlists` is set and an archive holds a playlist.
    """
    name = src.name.lower()
    if name.endswith(CUE_EXT):
        cue_tracks(src)
        return
    if not is_archive(name):
        return
    # The CLI unpacks the cue as-is and joins its FILE names onto the unpack folder.
    try:
        for member in list_archive_members(src):
            if playlists and is_playlist(member):
                raise RomConvertoUnsafeSourceError(f"{src.name} holds a playlist")
            if member.lower().endswith(CUE_EXT):
                text = read_archive_member(src, member, SHEET_MAX_BYTES)
                cue_track_names(text.decode("utf-8", errors="replace"), member)
    except ArchiveReadError as exc:
        raise RomConvertoUnsafeSourceError(str(exc)) from exc


def m3u_discs(m3u: Path) -> list[Path]:
    """The discs an .m3u playlist lists, at most `PBP_MAX_DISCS`, each inside its folder or a subfolder such as `.hidden/`.

    Raises:
        RomConvertoUnsafeSourceError: An entry is absolute, climbs out with `..` or holds
            a NUL byte or BOM, the playlist lists more than `PBP_MAX_DISCS` discs, or it is
            larger than `SHEET_MAX_BYTES`.
    """
    # Read as the CLI reads it, so the entry checked is the path it opens: every leading
    # BOM dropped, lines split on "\n" alone, each trimmed of Rust's whitespace.
    lines = _read_sheet(m3u).split("\n")
    lines[0] = lines[0].lstrip(BOM)
    entries = [
        entry
        for line in lines
        if (entry := line.strip(RUST_WHITESPACE)) and not entry.startswith("#")
    ]
    if len(entries) > PBP_MAX_DISCS:
        raise RomConvertoUnsafeSourceError(
            f"{m3u.name} lists more discs than one EBOOT holds"
        )
    for entry in entries:
        if NUL in entry:
            raise RomConvertoUnsafeSourceError(
                f"{m3u.name} lists a disc with a NUL byte"
            )
        # A BOM the CLI drops past the first line would hide a leading `/` or `..` here.
        if BOM in entry:
            raise RomConvertoUnsafeSourceError(f"{m3u.name} lists a disc with a BOM")
        # The CLI joins the entry onto the playlist's folder and keeps `..` and absolute paths.
        relative = PurePosixPath(entry)
        if relative.is_absolute() or ".." in relative.parts:
            raise RomConvertoUnsafeSourceError(
                f"{m3u.name} lists a disc outside its folder"
            )
    return [m3u.parent / entry for entry in entries]


def playlist_sources(m3u: Path) -> list[Path]:
    """Every file that converting playlist `m3u` reads: each disc it lists, and each listed cue followed by its tracks.

    Raises:
        RomConvertoUnsafeSourceError: As `m3u_discs`, a disc is not a .cue or .chd, or a
            listed cue references a track outside its folder or is larger than `SHEET_MAX_BYTES`.
        OSError: The playlist or a listed cue can't be read.
    """
    sources: list[Path] = []
    for disc in m3u_discs(m3u):
        name = disc.name.lower()
        # The CLI builds only these, but its space check first parses any other entry
        # as a cue sheet, statting the files it names unchecked.
        if not name.endswith(PLAYLIST_DISC_EXTS):
            raise RomConvertoUnsafeSourceError(
                f"{m3u.name} lists a disc that is not a .cue or .chd"
            )
        sources.append(disc)
        if name.endswith(CUE_EXT):
            sources.extend(cue_tracks(disc))
    return sources


def _convert_argv(operation: Operation, src: Path, out: Path) -> list[str]:
    """The CLI arguments that run `operation` on `src`, refusing a cue or playlist that reaches outside its folder."""
    if is_playlist(src.name):
        playlist_sources(src)
    else:
        check_cue_tracks(src, playlists=M3U_EXT in operation.input_exts)
    # The paths are absolute because the CLI runs from a different folder.
    return [*operation.argv, os.path.abspath(src), os.path.abspath(out)]


def _listable(path: Path) -> bool:
    """Whether `info` may read `path` from a paths file, which the CLI decodes as UTF-8 and trims per line."""
    name = str(path)
    if "\n" in name or name != name.strip():
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    try:
        check_cue_tracks(path)
    except (RomConvertoUnsafeSourceError, OSError) as exc:
        log.warning(f"Skipping rom-converto info on {path}: {exc}")
        return False
    return True


def _finds_dotenv(cwd: Path) -> bool:
    """Whether the CLI, run from `cwd`, would load a `.env` from it or a library folder above it."""
    # The CLI loads the first `.env` in its cwd or a parent folder, and uploads can be named `.env`.
    library = Path(LIBRARY_BASE_PATH)
    for folder in (cwd, *cwd.parents):
        if (folder / ".env").exists():
            return True
        if folder == library or library not in folder.parents:
            return False
    return False


def _make_sandbox(firmware_dir: Path | None) -> tuple[Path, Path, Path]:
    """Make a temp dir with an empty config file; return both and the CLI's cwd.

    The cwd is `firmware_dir` when it can be entered and the CLI wouldn't load a
    `.env` there, otherwise the temp dir.
    """
    # Archives unpack in here, so it sits on ROMM_TMP_PATH with RomM's other large temp files.
    if ROMM_TMP_PATH:
        Path(ROMM_TMP_PATH).mkdir(parents=True, exist_ok=True)
    sandbox = Path(tempfile.mkdtemp(prefix="rom-converto-", dir=ROMM_TMP_PATH))
    config = sandbox / "config.toml"
    config.touch()
    if (
        firmware_dir is not None
        and firmware_dir.is_dir()
        and os.access(firmware_dir, os.X_OK)
    ):
        if not _finds_dotenv(firmware_dir):
            return sandbox, config, firmware_dir
        log.warning(
            f"Running {_BINARY} from a temp folder instead of {firmware_dir}, "
            "because it would load a .env file from that folder or a folder above it"
        )
    return sandbox, config, sandbox


def _discard_sandbox(creating: "asyncio.Future[tuple[Path, Path, Path]]") -> None:
    if not creating.cancelled() and creating.exception() is None:
        shutil.rmtree(creating.result()[0], ignore_errors=True)


def _tail(text: str) -> str:
    return text.strip()[-_STDERR_TAIL_BYTES:]


async def _run(
    argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
) -> tuple[int, str, str]:
    """Run a rom-converto subcommand and return (returncode, stdout, stderr)."""
    binary = await asyncio.to_thread(shutil.which, _BINARY)
    if binary is None:
        raise RomConvertoBinaryNotFoundError(f"{_BINARY} binary not found on PATH")
    # rom-converto looks for key files in its cwd, so it runs from the platform's firmware
    # folder. The empty config and --no-cache stop it reading a toml or writing a hash cache.
    creating = asyncio.ensure_future(asyncio.to_thread(_make_sandbox, firmware_dir))
    try:
        sandbox, config, cwd = await asyncio.shield(creating)
    except asyncio.CancelledError:
        # The thread still finishes making the dir, so remove it once it has.
        creating.add_done_callback(_discard_sandbox)
        raise
    try:
        # Turns core dumps off for this whole process, and the CLI inherits that, so a
        # crash can't write a core file (holding RomM's env) into the bios folder.
        resource.setrlimit(
            resource.RLIMIT_CORE, (0, resource.getrlimit(resource.RLIMIT_CORE)[1])
        )
        # The CLI otherwise asks api.github.com for a newer release on every run.
        proc = await asyncio.create_subprocess_exec(
            binary,
            "--no-update-check",
            "--no-cache",
            "--config",
            str(config),
            *argv,
            cwd=cwd,
            # Archives unpack under TMPDIR, so a killed CLI leaves nothing behind.
            env={**os.environ, "TMPDIR": str(sandbox)},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        return await _communicate(proc, argv, timeout_seconds)
    finally:
        await asyncio.to_thread(shutil.rmtree, sandbox, True)


async def _communicate(
    proc: asyncio.subprocess.Process, argv: list[str], timeout_seconds: float
) -> tuple[int, str, str]:
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout_seconds)
    except TimeoutError as err:
        _kill(proc)
        # Drain the pipes so the transport closes instead of leaking its fds.
        await proc.communicate()
        raise RomConvertoTimeoutError(
            f"rom-converto {' '.join(argv[:2])} timed out after {timeout_seconds}s"
        ) from err
    except BaseException:
        # A cancelled caller must not leave a conversion running unowned.
        _kill(proc)
        raise

    return (
        proc.returncode or 0,
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
    )


def _settle_output(operation: Operation, out: Path) -> None:
    """Check `out` is all the command wrote beside it, and make it servable."""
    if [p.name for p in out.parent.iterdir()] != [out.name]:
        raise RomConvertoOperationError(
            f"rom-converto {' '.join(operation.argv)} did not write exactly {out.name}"
        )
    # rom-converto may write an owner-only file, which nginx can't serve.
    out.chmod(SERVED_FILE_MODE)


def _kill(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


def _int(value: Any) -> int | None:
    """The value when it is an int a signed BIGINT column holds, else None."""
    # A corrupt header's u64 would otherwise overflow the column and fail the row.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value < 2**63 else None


def _text(value: Any, max_length: int) -> str | None:
    """The text on one line, clipped to `max_length`, or None if empty."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.replace("\x00", "").split())
    return text[:max_length].rstrip() or None


def _first_id(data: dict[str, Any], *keys: str) -> str | None:
    """The first of `keys` holding text, clipped to the title id column."""
    for key in keys:
        if title_id := _text(data.get(key), TITLE_ID_MAX_LENGTH):
            return title_id
    return None


def _title_id(kind: str, flat: dict[str, Any]) -> str | None:
    if kind in ("dol", "rvl"):
        # Sigil keys GameCube and Wii by the hex-encoded 4-char game id.
        game_id = flat.get("game_id")
        if isinstance(game_id, str) and len(game_id) >= 4:
            return game_id[:4].encode("ascii", "replace").hex().upper()
        return None
    if kind == "wup":
        title_id_hex = _first_id(flat, "title_id_hex")
        return title_id_hex[-8:] if title_id_hex else None
    if kind == "xbox":
        # An Xbox 360 disc image carries only the `xex` header, keyed by hex.
        return _first_id(flat, "title_id_code", "title_id_hex")
    if kind == "xenon":
        return _first_id(flat, "title_id_hex")
    title_id = _first_id(flat, "application_title_id_hex", "title_id", "game_code")
    if kind in ("psp", "pbp"):
        title_id = title_id or _first_id(flat, "disc_id")
        if title_id and _PSP_TITLE_ID_PATTERN.fullmatch(title_id):
            return f"{title_id[:4]}-{title_id[4:]}"
    return title_id


def _parse_info(payload: dict[str, Any]) -> RomConvertoInfo:
    kind = str(payload.get("kind") or "")
    if kind in ("chd", "cso"):
        # rom-converto only nests a PS1/PS2 or PSP disc here.
        content = payload.get("content")
        if isinstance(content, dict) and content.get("kind") not in ("chd", "cso"):
            return _parse_info(content)
        return RomConvertoInfo()
    # Consoles nest their header (Xbox `xbe`, 360 `xex`, Switch `full`, the Wii
    # `tmd` holding its title version); top-level keys win on conflict.
    flat = dict(payload)
    for key in ("xbe", "xex", "full", "tmd"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            flat = {**nested, **flat}
    return RomConvertoInfo(
        title_id=_title_id(kind, flat),
        title_version=_int(flat.get("title_version")),
    )


class RomConvertoService:
    """Service to inspect and convert ROMs using the rom-converto CLI."""

    def __init__(self) -> None:
        self._available: bool | None = None
        # None when the manifest predates `info_extensions`: inspect everything.
        self._info_extensions: frozenset[str] | None = None
        self._probe_lock = asyncio.Lock()
        self._archive_reads: (
            tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None
        ) = None

    def _archive_read_slots(self) -> asyncio.Semaphore:
        """The running loop's cap on archives unpacking at once; each RQ job runs its own loop."""
        loop = asyncio.get_running_loop()
        if self._archive_reads is None or self._archive_reads[0] is not loop:
            self._archive_reads = (
                loop,
                asyncio.Semaphore(ROM_CONVERTO_MAX_CONCURRENCY),
            )
        return self._archive_reads[1]

    async def is_enabled(self) -> bool:
        if not ROM_CONVERTO_ENABLED:
            return False
        if self._available is not None:
            return self._available
        async with self._probe_lock:
            if self._available is not None:
                return self._available
            # A corrupt or wrong-arch binary passes which(); a missing one
            # stays uncached so installing it needs no restart.
            failure: str | None
            try:
                code, stdout, _ = await _run(["capabilities"], _PROBE_TIMEOUT_SECONDS)
            except RomConvertoBinaryNotFoundError:
                return False
            except (RomConvertoTimeoutError, OSError) as exc:
                failure = str(exc)
            else:
                failure = f"code {code}" if code != 0 else None
            if failure is not None:
                log.warning(
                    f"{hl(_BINARY)} failed its capability "
                    f"probe ({failure}); disabling integration until restart"
                )
                self._available = False
                return False
            try:
                manifest = json.loads(stdout)
            except json.JSONDecodeError:
                manifest = None
            if not isinstance(manifest, dict):
                manifest = {}
            version = manifest.get("version") or "unknown version"
            extensions = manifest.get("info_extensions")
            if isinstance(extensions, list):
                self._info_extensions = frozenset(
                    f".{ext.lower()}" for ext in extensions if isinstance(ext, str)
                )
            log.info(
                f"Detected {hl('rom-converto', color=LIGHTMAGENTA)} {hl(str(version))}"
            )
            self._available = True
            return True

    def can_inspect(
        self, path: Path, members: list[RomArchiveMember] | None = None
    ) -> bool:
        """Whether `info` recognizes the extension of this file or of an archive's recorded member; an archive with no recorded members always is."""
        if self._info_extensions is None:
            return True
        if is_archive(path.name):
            exts = tuple(self._info_extensions)
            return members is None or any(
                member["name"].lower().endswith(exts) for member in members
            )
        return path.suffix.lower() in self._info_extensions

    async def read_infos(
        self, paths: list[Path], firmware_dir: Path | None = None
    ) -> dict[Path, RomConvertoInfo | None]:
        """Run `info` over plain files in batches of up to `INFO_RUN_MAX_FILES` and over each archive alone; never raises.

        Returns:
            Every path a run inspected, mapped to None when it wasn't recognized.
            A path in a failed run is left out, except an archive whose run
            timed out.
        """
        listed = await asyncio.to_thread(lambda: [p for p in paths if _listable(p)])
        plain: list[Path] = []
        archives: list[Path] = []
        for path in listed:
            (archives if is_archive(path.name) else plain).append(path)
        infos: dict[Path, RomConvertoInfo | None] = {}
        for chunk in batched(plain, INFO_RUN_MAX_FILES, strict=False):
            infos.update(await self._read_run(list(chunk), firmware_dir))
        # An archive's image is unpacked into the temp dir before it is read, so each
        # gets its own run and timeout, and concurrent scans share a few slots.
        slots = self._archive_read_slots()

        async def read_archive(archive: Path) -> dict[Path, RomConvertoInfo | None]:
            async with slots:
                return await self._read_run([archive], firmware_dir, archive=True)

        for result in await asyncio.gather(*map(read_archive, archives)):
            infos.update(result)
        return infos

    async def _read_run(
        self, listed: list[Path], firmware_dir: Path | None, *, archive: bool = False
    ) -> dict[Path, RomConvertoInfo | None]:
        log.debug(
            f"Executing {hl('rom-converto', color=LIGHTMAGENTA)} info on {len(listed)} file(s)"
        )
        paths_file: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", suffix=".txt", delete=False
            ) as fh:
                paths_file = fh.name
                fh.write("".join(f"{p}\n" for p in listed))
            code, stdout, stderr = await _run(
                ["info", "--json", "--paths-file", paths_file],
                ROM_CONVERTO_TIMEOUT,
                firmware_dir=firmware_dir,
            )
        except (RomConvertoError, OSError) as exc:
            log.warning(f"rom-converto info failed: {exc}")
            # Stamped so an archive too slow to unpack doesn't stall every scan.
            if archive and isinstance(exc, RomConvertoTimeoutError):
                return dict.fromkeys(listed)
            return {}
        finally:
            if paths_file is not None:
                with contextlib.suppress(OSError):
                    os.unlink(paths_file)
        if code != 0:
            log.warning(f"rom-converto info failed (code {code}): {_tail(stderr)}")
            return {}
        try:
            records = json.loads(stdout)
        except json.JSONDecodeError:
            log.warning("rom-converto info returned non-JSON output")
            return {}
        if not isinstance(records, list):
            return {}

        infos: dict[Path, RomConvertoInfo | None] = {}
        for record in records:
            if not isinstance(record, dict):
                continue
            payload = record.get("info")
            if record.get("ok") and isinstance(payload, dict):
                infos[Path(str(record.get("path")))] = _parse_info(payload)
            else:
                # Only an explicit miss counts as read. A malformed record is retried unless it is
                # an archive's, so an unchanged archive isn't unpacked on every scan.
                if record.get("ok") is False or archive:
                    infos[Path(str(record.get("path")))] = None
                log.debug(
                    f"rom-converto did not recognize {record.get('path')}: "
                    f"{record.get('error')}"
                )
        return infos

    async def convert(
        self,
        operation: Operation,
        src: Path,
        out: Path,
        firmware_dir: Path | None = None,
    ) -> None:
        """Run `operation` on `src`, writing `out`, which must be alone in its directory.

        Raises:
            RomConvertoUnsafeSourceError: `src` is a cue sheet or playlist reaching outside its folder.
            RomConvertoOperationError: The command failed or wrote more than `out`.
        """
        argv = await asyncio.to_thread(_convert_argv, operation, src, out)
        code, stdout, stderr = await _run(
            argv, ROM_CONVERTO_TIMEOUT, firmware_dir=firmware_dir
        )
        if code != 0:
            diagnostic = _tail(stderr) or _tail(stdout)
            raise RomConvertoOperationError(
                f"rom-converto {' '.join(operation.argv)} failed with code {code}: {diagnostic}"
            )
        await asyncio.to_thread(_settle_output, operation, out)


rom_converto_service = RomConvertoService()
