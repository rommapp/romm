from __future__ import annotations

import asyncio
import contextlib
import enum
import fcntl
import hashlib
import os
import shutil
import time
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

from adapters.services.rom_converto import (
    M3U_EXT,
    UNCOMPRESSED_TARGETS,
    Operation,
    RomConvertoOperationError,
    RomConvertoTimeoutError,
    RomConvertoUnsafeSourceError,
    canonical_format,
    conversion_source,
    download_targets,
    file_format,
    is_archive,
    playlist_sources,
    resolve_operation,
    rom_converto_service,
)
from config import (
    LIBRARY_BASE_PATH,
    ROM_CONVERTO_CACHE_PATH,
    ROM_CONVERTO_ENABLED,
    ROM_CONVERTO_MAX_CONCURRENCY,
)
from config.config_manager import config_manager as cm
from handler.filesystem.firmware_handler import platform_firmware_dir
from logger.formatter import highlight as hl
from logger.logger import log
from utils.background_tasks import fire_and_forget
from utils.zip_cache import CACHE_KEY_LENGTH, SECONDS_PER_HOUR

if TYPE_CHECKING:
    from starlette.requests import Request

    from models.rom import Rom, RomFile

BYTES_PER_GB = 1024**3
# How long a download waits on a conversion it started before answering 202.
CONVERSION_WAIT_SECONDS: Final = 15
RETRY_AFTER_SECONDS: Final = 30
PARTIAL_DIR: Final = ".partial"
FAILED_FILE: Final = ".failed"
# Touched on each serve so TTL cleanup measures demand without changing the
# served copy's mtime, which nginx builds its ETag from.
SERVED_FILE: Final = ".served"
# Give nginx time to open a copy after the X-Accel-Redirect response.
SERVE_GRACE_SECONDS: Final = 60
# Room a conversion to an uncompressed target reserves per input byte; the
# cleanup pass after it evicts any overshoot.
EXPANSION_RESERVE_FACTOR: Final = 4
# Room a decrypting conversion reserves per input byte, since the decrypted copy
# sits beside the output until it is compressed.
DECRYPT_RESERVE_FACTOR: Final = 2
# Downloads may start conversions until this many wait for or hold the semaphore.
MAX_STARTED_CONVERSIONS: Final = ROM_CONVERTO_MAX_CONCURRENCY * 4

# Each conversion reads and writes whole disc images.
_convert_semaphore = asyncio.Semaphore(ROM_CONVERTO_MAX_CONCURRENCY)
_started_conversions: set[asyncio.Task[Path | None]] = set()


def _playlist_state(rom_file: RomFile) -> list[tuple[Path, os.stat_result | None]]:
    """Each file a playlist's conversion reads with its stat (None when missing), or nothing for any other file."""
    if not rom_file.file_name.lower().endswith(M3U_EXT):
        return []
    try:
        sources = playlist_sources(Path(LIBRARY_BASE_PATH) / rom_file.full_path)
    # The conversion refuses this playlist too, and records why.
    except OSError, RomConvertoUnsafeSourceError:
        return []
    state: list[tuple[Path, os.stat_result | None]] = []
    for source in sources:
        try:
            state.append((source, source.stat()))
        except OSError:
            state.append((source, None))
    return state


def converted_file_path(
    rom_id: int, rom_file: RomFile, operation: Operation, input_ext: str
) -> Path:
    """Deterministic cache path for a converted ROM file, keyed on every file a playlist lists."""
    sources = "".join(
        f"|{path}:{st.st_mtime_ns}:{st.st_size}" if st else f"|{path}:missing"
        for path, st in _playlist_state(rom_file)
    )
    key = hashlib.sha1(
        f"{rom_file.file_path}/{rom_file.file_name}|{rom_file.last_modified}|{rom_file.file_size_bytes}|{operation.target}{sources}".encode(),
        usedforsecurity=False,
    ).hexdigest()[:CACHE_KEY_LENGTH]
    key_dir = Path(ROM_CONVERTO_CACHE_PATH) / f"{rom_id}-{key}"
    return key_dir / operation.output_name(Path(rom_file.file_name), input_ext)


def get_redirect_path(converted_path: Path) -> Path:
    """The nginx-internal path for a converted file (`/cache/` aliases CACHE_BASE_PATH)."""
    return Path("/cache/converts") / converted_path.relative_to(ROM_CONVERTO_CACHE_PATH)


def _dir_size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.stat(os.path.join(root, name)).st_size
    return total


def _files(key_dir: Path) -> list[Path]:
    return [p for p in key_dir.iterdir() if p.is_file()]


@contextlib.contextmanager
def _try_lock(key_dir: Path, *, shared: bool = False) -> Generator[bool]:
    """Lock the key dir without blocking, yielding False if it is busy, removed or replaced."""
    fd = os.open(key_dir, os.O_RDONLY)
    try:
        try:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            current_dir = os.path.samestat(os.fstat(fd), os.stat(key_dir))
        except FileNotFoundError:
            current_dir = False
        yield current_dir
    finally:
        os.close(fd)


def _stat_files(key_dir: Path) -> tuple[dict[str, os.stat_result], float]:
    """The stats of `key_dir`'s files and the newest mtime among them."""
    stats = {p.name: p.stat() for p in _files(key_dir)}
    return stats, max((st.st_mtime for st in stats.values()), default=0.0)


def _firmware_changed_at(firmware_dir: Path | None) -> float:
    """The newest mtime of `firmware_dir` and its entries, or 0 when it can't be read."""
    if firmware_dir is None:
        return 0.0
    try:
        with os.scandir(firmware_dir) as entries:
            times = [e.stat(follow_symlinks=False).st_mtime for e in entries]
        return max([firmware_dir.stat().st_mtime, *times])
    except OSError:
        return 0.0


def _failed(key_dir: Path, firmware_dir: Path | None) -> bool:
    """Whether a conversion into `key_dir` failed since `firmware_dir` last changed."""
    try:
        failed_at = (key_dir / FAILED_FILE).stat().st_mtime
    except FileNotFoundError:
        return False
    # Uploading missing key files to the firmware folder can fix a failure.
    return _firmware_changed_at(firmware_dir) <= failed_at


def cache_size_bytes() -> int:
    """Bytes every key dir holds on disk, partial output included."""
    return _dir_size(Path(ROM_CONVERTO_CACHE_PATH))


def has_room_for(size_bytes: int) -> bool:
    """Whether adding `size_bytes` keeps the cache under `converto.cache_max_size_gb`."""
    max_bytes = cm.get_config().CONVERTO.cache_max_size_gb * BYTES_PER_GB
    return not max_bytes or cache_size_bytes() + size_bytes <= max_bytes


def _reads_only_its_rom(rom: Rom, rom_file: RomFile) -> bool:
    """Whether converting `rom_file` reads only `rom`'s files, so `rom`'s visibility covers them."""
    if not rom_file.file_name.lower().endswith(M3U_EXT):
        return True
    # A folder ROM owns its folder alone, but a single-file ROM's folder holds other ROMs.
    return PurePosixPath(rom_file.file_path).is_relative_to(rom.full_path)


def _lookup(
    rom_id: int, rom_file: RomFile, platform_slug: str, target: str
) -> tuple[Operation, Path, int] | None:
    """The operation bringing `rom_file` to `target`, its cache path and the bytes it reads, read in a thread by async callers."""
    source = conversion_source(rom_file)
    if source is None:
        return None
    name, size = source
    if is_archive(rom_file.file_name):
        # A cue image brings its tracks along, so count every recorded member.
        size = sum(member["size"] for member in rom_file.archive_members or [])
    resolved = resolve_operation(platform_slug, target, name)
    if resolved is None:
        return None
    operation, input_ext = resolved
    return operation, converted_file_path(rom_id, rom_file, operation, input_ext), size


def _source_bytes(rom_file: RomFile, source_size: int) -> int:
    """Bytes a conversion reads: every disc a playlist lists and their cues' tracks, else `source_size`."""
    if not rom_file.file_name.lower().endswith(M3U_EXT):
        return source_size
    return sum(st.st_size for _, st in _playlist_state(rom_file) if st)


def _record_served(key_dir: Path) -> None:
    with contextlib.suppress(OSError):
        (key_dir / SERVED_FILE).touch()


def _serve_cached(final_path: Path, *, touch: bool) -> Path | None:
    """`final_path` if it is cached, or None while cleanup or a conversion holds its dir."""
    with (
        contextlib.suppress(OSError),
        _try_lock(final_path.parent, shared=True) as locked,
    ):
        if locked and final_path.exists():
            if touch:
                _record_served(final_path.parent)
            return final_path
    return None


def get_cached_converted(
    rom_id: int,
    rom_file: RomFile,
    platform_slug: str,
    target: str,
    *,
    touch: bool = False,
) -> Path | None:
    """The converted file if it is already cached, without converting.

    Args:
        touch: Record the serve so TTL cleanup measures demand.
    """
    found = _lookup(rom_id, rom_file, platform_slug, target)
    return _serve_cached(found[1], touch=touch) if found else None


class FormatOutcome(enum.StrEnum):
    ORIGINAL = "original"
    CONVERTED = "converted"
    PENDING = "pending"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class FormatResolution:
    outcome: FormatOutcome
    # The cached copy to serve when `outcome` is CONVERTED.
    path: Path | None = None


_PENDING: Final = FormatResolution(FormatOutcome.PENDING)
_UNAVAILABLE: Final = FormatResolution(FormatOutcome.UNAVAILABLE)


def parse_formats(raw: str) -> tuple[str, ...]:
    """The comma-separated `?format=` list, canonical, lowercased and deduplicated in order."""
    formats = (canonical_format(f.strip().lower()) for f in raw.split(","))
    return tuple(dict.fromkeys(f for f in formats if f))


def _is_converting(final_path: Path) -> bool:
    """Whether a worker holds `final_path`'s key dir, which it locks before converting."""
    # A shared probe leaves downloads serving a cached copy undisturbed.
    with (
        contextlib.suppress(OSError),
        _try_lock(final_path.parent, shared=True) as locked,
    ):
        return not locked
    return False


def may_start_conversion(request: Request) -> bool:
    """Whether the caller may start a conversion, which is minutes of CPU.

    DISABLE_DOWNLOAD_ENDPOINT_AUTH and KIOSK_MODE let visitors download, not convert.
    """
    return request.user.is_authenticated and not request.user.is_kiosk_guest


def offered_download_formats(
    platform_slug: str, files: Sequence[RomFile], request: Request
) -> list[str]:
    """The formats the caller can ask a single-file download to be converted to."""
    if (
        len(files) != 1
        or not ROM_CONVERTO_ENABLED
        or not cm.get_config().CONVERTO.download_conversion_enabled
        or not may_start_conversion(request)
        # A lone playlist is a single-file ROM, whose discs belong to other ROMs.
        or files[0].file_name.lower().endswith(M3U_EXT)
    ):
        return []
    source = conversion_source(files[0])
    return download_targets(platform_slug, source[0]) if source is not None else []


async def resolve_format_download(
    rom: Rom,
    file: RomFile,
    formats: Sequence[str],
    *,
    allowed: bool,
    start: bool,
    touch: bool,
) -> FormatResolution:
    """What a `?format=` download serves: the stored file if listed, or else the first cached, then the first convertible format.

    Args:
        allowed: The caller may start a conversion.
        start: Start it now, rather than only report that one would run.
        touch: Record the serve so TTL cleanup measures demand.
    """
    if file_format(file.file_name) in formats:
        return FormatResolution(FormatOutcome.ORIGINAL)
    if not _reads_only_its_rom(rom, file):
        return _UNAVAILABLE

    cnfg = cm.get_config()
    converto = cnfg.CONVERTO
    if (
        not converto.download_conversion_enabled
        or not await rom_converto_service.is_enabled()
    ):
        return _UNAVAILABLE

    candidates = [
        (target, found[1])
        for target in formats
        if (
            found := await asyncio.to_thread(
                _lookup, rom.id, file, rom.platform_slug, target
            )
        )
    ]
    for _, final_path in candidates:
        if cached := _serve_cached(final_path, touch=touch):
            return FormatResolution(FormatOutcome.CONVERTED, cached)
    if not allowed:
        return _UNAVAILABLE

    firmware_dir = platform_firmware_dir(rom.platform_fs_slug, cnfg, rom.platform_slug)
    for target, final_path in candidates:
        if _failed(final_path.parent, firmware_dir):
            continue
        if (
            not start
            or _is_converting(final_path)
            or len(_started_conversions) >= MAX_STARTED_CONVERSIONS
        ):
            return _PENDING
        # The conversion finishes into the cache even when this request stops waiting.
        conversion = fire_and_forget(
            get_or_convert(
                rom.id,
                file,
                rom.platform_slug,
                target,
                firmware_dir=firmware_dir,
            )
        )
        _started_conversions.add(conversion)
        conversion.add_done_callback(_started_conversions.discard)
        done, _ = await asyncio.wait({conversion}, timeout=CONVERSION_WAIT_SECONDS)
        if done and (converted := conversion.result()):
            return FormatResolution(FormatOutcome.CONVERTED, converted)
        if not done or _is_converting(final_path):
            return _PENDING
    return _UNAVAILABLE


async def get_or_convert(
    rom_id: int,
    rom_file: RomFile,
    platform_slug: str,
    target: str,
    firmware_dir: Path | None = None,
) -> Path | None:
    """The converted file, converting it under a lock on its key dir, or None when it can't be."""
    found = await asyncio.to_thread(_lookup, rom_id, rom_file, platform_slug, target)
    if found is None:
        return None
    operation, final_path, source_size = found

    try:
        if cached := _serve_cached(final_path, touch=True):
            return cached

        final_path.parent.mkdir(parents=True, exist_ok=True)
        with _try_lock(final_path.parent) as locked:
            if not locked:
                # Another worker is converting it.
                return None
            # A conversion may have finished between the check above and the lock.
            if final_path.exists():
                _record_served(final_path.parent)
                return final_path
            if _failed(final_path.parent, firmware_dir):
                return None
            (final_path.parent / FAILED_FILE).unlink(missing_ok=True)
            async with _convert_semaphore:
                await asyncio.to_thread(
                    shutil.rmtree, final_path.parent / PARTIAL_DIR, True
                )
                if operation.target in UNCOMPRESSED_TARGETS:
                    reserve_factor = EXPANSION_RESERVE_FACTOR
                elif "--decrypt" in operation.argv:
                    reserve_factor = DECRYPT_RESERVE_FACTOR
                else:
                    reserve_factor = 1
                source_bytes = await asyncio.to_thread(
                    _source_bytes, rom_file, source_size
                )
                size_bytes = source_bytes * reserve_factor
                await asyncio.to_thread(cleanup_stale_conversions, size_bytes)
                if not await asyncio.to_thread(has_room_for, size_bytes):
                    log.info(
                        f"Conversion cache is full, not converting ROM {rom_id} (target {hl(target)})"
                    )
                    return None
                converted = await _convert(
                    rom_id, rom_file, target, operation, final_path, firmware_dir
                )
        if converted:
            try:
                await asyncio.to_thread(cleanup_stale_conversions)
            except Exception as e:
                log.warning(
                    f"Conversion cache cleanup failed for ROM {rom_id}: {e}; serving converted copy"
                )
        return converted
    except Exception as e:
        log.warning(
            f"Conversion cache unavailable for ROM {rom_id} (target {hl(target)}): {e}"
        )
        return None


async def _convert(
    rom_id: int,
    rom_file: RomFile,
    target: str,
    operation: Operation,
    final_path: Path,
    firmware_dir: Path | None,
) -> Path | None:
    """Convert into a partial file and rename it into place; the caller holds the key dir lock."""
    partial_dir = final_path.parent / PARTIAL_DIR
    produced = partial_dir / final_path.name
    try:
        partial_dir.mkdir()
        await rom_converto_service.convert(
            operation,
            src=Path(LIBRARY_BASE_PATH) / rom_file.full_path,
            out=produced,
            firmware_dir=firmware_dir,
        )
        os.replace(produced, final_path)
    except Exception as e:
        log.warning(f"Conversion failed for ROM {rom_id} (target {hl(target)}): {e}")
        if isinstance(
            e,
            (
                RomConvertoOperationError,
                RomConvertoTimeoutError,
                RomConvertoUnsafeSourceError,
            ),
        ):
            (final_path.parent / FAILED_FILE).touch()
        return None
    finally:
        await asyncio.to_thread(shutil.rmtree, partial_dir, True)
    return final_path


def cleanup_stale_conversions(reserve_bytes: int = 0) -> int:
    """Remove expired or leaked key dirs, then evict least recently served copies to make room."""
    cache_root = Path(ROM_CONVERTO_CACHE_PATH)
    if not cache_root.exists():
        return 0

    converto = cm.get_config().CONVERTO
    now = time.time()
    expired_before = now - converto.cache_ttl_hours * SECONDS_PER_HOUR
    deleted = 0
    # (last served, size) of the final copies in each dir that survives the TTL pass.
    kept: list[tuple[float, int, Path]] = []

    for key_dir in cache_root.iterdir():
        if not key_dir.is_dir():
            continue
        with contextlib.suppress(FileNotFoundError):
            stats, last_served = _stat_files(key_dir)
            partial_dir = key_dir / PARTIAL_DIR
            if last_served < expired_before or partial_dir.exists():
                with _try_lock(key_dir) as locked:
                    if locked:
                        stats, last_served = _stat_files(key_dir)
                        if last_served < expired_before:
                            shutil.rmtree(key_dir, ignore_errors=True)
                            deleted += 1
                            continue
                        shutil.rmtree(partial_dir, ignore_errors=True)
            # A failure marker frees nothing, and evicting it would retry the conversion.
            stats.pop(FAILED_FILE, None)
            if stats:
                kept.append(
                    (
                        max(st.st_mtime for st in stats.values()),
                        sum(st.st_size for st in stats.values()),
                        key_dir,
                    )
                )

    max_bytes = converto.cache_max_size_gb * BYTES_PER_GB
    if not max_bytes:
        return deleted
    used = cache_size_bytes()
    candidates = sorted(c for c in kept if c[0] < now - SERVE_GRACE_SECONDS)
    if reserve_bytes and used + reserve_bytes > max_bytes:
        evictable = 0
        for _, size, key_dir in candidates:
            # A dir a download or conversion holds right now can't be evicted.
            with contextlib.suppress(FileNotFoundError), _try_lock(key_dir) as locked:
                evictable += size if locked else 0
        if used + reserve_bytes - evictable > max_bytes:
            # Evicting every candidate would still not make room, so keep them.
            return deleted
    for _, _, key_dir in candidates:
        if used + reserve_bytes <= max_bytes:
            break
        with contextlib.suppress(FileNotFoundError), _try_lock(key_dir) as locked:
            # A download may have touched the copy since the pass above.
            if not locked or any(
                p.stat().st_mtime >= now - SERVE_GRACE_SECONDS for p in _files(key_dir)
            ):
                continue
            size = _dir_size(key_dir)
            shutil.rmtree(key_dir, ignore_errors=True)
            used -= size
            deleted += 1

    return deleted
