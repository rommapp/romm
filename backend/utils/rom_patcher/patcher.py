"""Server-side ROM patching helpers.

Shells out to the sibling ``patcher.js`` (Node.js + RomPatcher.js) to apply
a patch file to a ROM file.
"""

import asyncio
import copy
import json
import resource
import shutil
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from anyio import Path as AnyioPath

from config import (
    ROM_PATCHER_MAX_CONCURRENCY,
    ROM_PATCHER_MAX_FILE_SIZE_BYTES,
    ROM_PATCHER_TIMEOUT,
)
from logger.logger import log
from utils.archives import (
    FILE_READ_CHUNK_SIZE,
    ArchiveReadError,
    ArchiveRejectedError,
    open_archive,
    read_zip_archive_files,
)
from utils.filesystem import archive_suffix
from utils.zip_bounds import ZIP_MEMBER_ERRORS

PATCHER_SCRIPT = Path(__file__).parent / "patcher.js"

SUPPORTED_PATCH_EXTENSIONS = frozenset(
    (
        ".ips",
        ".ups",
        ".bps",
        ".ppf",
        ".rup",
        ".aps",
        ".bdf",
        ".pmsr",
        ".vcdiff",
        ".xdelta",
    )
)


def is_patch_file_name(file_name: str) -> bool:
    """Whether a file name carries a supported patch format's extension."""
    return Path(file_name).suffix.lower() in SUPPORTED_PATCH_EXTENSIONS


# Hacks may double a ROM or expand a small one to its console's largest
# cartridge, but never further; the patch's own declared size is not trusted.
MIN_PATCH_OUTPUT_GROWTH_BYTES = 64 * 1024 * 1024

# What Node needs besides the files it loads. It maps over half of this at start,
# and touches little of it.
_PATCHER_BASE_MEMORY_BYTES = 1024 * 1024 * 1024
# RomPatcher.js keeps a patch as one JavaScript object per change, so one made of
# tiny changes takes many times its size.
_PATCHER_MEMORY_PER_PATCH_BYTE = 96

# Exit code patcher.js uses when the patch declares too large an output.
_OUTPUT_TOO_LARGE_EXIT_CODE = 3


def max_patch_output_size(rom_size: int) -> int:
    """Largest patched ROM accepted for a source ROM of ``rom_size`` bytes."""
    return min(
        ROM_PATCHER_MAX_FILE_SIZE_BYTES,
        rom_size + max(rom_size, MIN_PATCH_OUTPUT_GROWTH_BYTES),
    )


# Bound concurrent operations because each Node subprocess loads a full ROM.
_patch_semaphore = asyncio.Semaphore(ROM_PATCHER_MAX_CONCURRENCY)

_WRITABLE_ZIP_COMPRESSION_TYPES = frozenset(
    (
        zipfile.ZIP_STORED,
        zipfile.ZIP_DEFLATED,
        zipfile.ZIP_BZIP2,
        zipfile.ZIP_LZMA,
        zipfile.ZIP_ZSTANDARD,
    )
)


class PatcherError(Exception):
    """Raised when the Node.js patcher script fails or produces no output."""


class PatcherInputError(PatcherError):
    """Raised when a ROM cannot be safely prepared for patching."""


def patched_extension(rom_file_name: str) -> str:
    """Extension of the file patching `rom_file_name` produces."""
    return ".zip" if archive_suffix(rom_file_name) else Path(rom_file_name).suffix


def _select_member(names: list[str], member_name: str | None) -> str:
    if not names:
        raise PatcherInputError("The ROM archive contains no files")
    if member_name is None:
        if len(names) != 1:
            raise PatcherInputError("Select which file inside the ROM archive to patch")
        return names[0]
    if names.count(member_name) != 1:
        raise PatcherInputError(
            "The selected file was not found uniquely in the ROM archive"
        )
    return member_name


def _safe_entry_name(member_name: str) -> str:
    """A member name that can't escape the folder the output is extracted into."""
    parts = member_name.replace("\\", "/").split("/")
    return "/".join(p for p in parts if p not in ("", ".", "..")) or "rom"


def _repack_as_zip(
    archive_path: Path,
    output_path: Path,
    extracted_path: Path,
    member_name: str | None,
) -> str:
    """Write a ZIP of every member but the selected one, which goes to `extracted_path`.

    Returns:
        The selected member's name.
    """
    try:
        names, members = open_archive(archive_path, ROM_PATCHER_MAX_FILE_SIZE_BYTES)
        selected = _select_member(names, member_name)
        if len({_safe_entry_name(name) for name in names}) != len(names):
            raise PatcherInputError(
                "The ROM archive holds files whose names would collide"
            )
        total = 0
        found = False
        with zipfile.ZipFile(
            output_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True
        ) as output_archive:
            for name, size, chunks in members:
                is_selected = name == selected
                found = found or is_selected
                entry = zipfile.ZipInfo(_safe_entry_name(name), time.localtime()[:6])
                entry.compress_type = zipfile.ZIP_DEFLATED
                # Declaring the size lets zipfile use ZIP64 only where needed.
                entry.file_size = size
                with (
                    extracted_path.open("wb")
                    if is_selected
                    else output_archive.open(entry, "w")
                ) as output:
                    for chunk in chunks:
                        # Budgeted as the bytes come out, whatever a header claims.
                        total += len(chunk)
                        if total > ROM_PATCHER_MAX_FILE_SIZE_BYTES:
                            raise PatcherInputError(
                                "The uncompressed ROM archive is too large"
                            )
                        output.write(chunk)
    except ArchiveRejectedError as e:
        raise PatcherInputError(str(e)) from e
    except ArchiveReadError as e:
        raise PatcherInputError("The ROM archive could not be read") from e
    if not found:
        raise PatcherInputError("The ROM archive could not be read")
    return selected


def _append_to_zip(zip_path: Path, patched_path: Path, member_name: str) -> None:
    with zipfile.ZipFile(
        zip_path, "a", zipfile.ZIP_DEFLATED, allowZip64=True
    ) as archive:
        archive.write(patched_path, _safe_entry_name(member_name))


def _extract_zip_member(
    archive_path: Path, output_path: Path, member_name: str | None
) -> str:
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            members = [entry for entry in archive.infolist() if not entry.is_dir()]
            selected_name = _select_member(
                [entry.filename for entry in members], member_name
            )
            selected = next(e for e in members if e.filename == selected_name)

            if any(entry.flag_bits & 0x1 for entry in members):
                raise PatcherInputError("Encrypted ROM archives are not supported")
            if selected.file_size > ROM_PATCHER_MAX_FILE_SIZE_BYTES:
                raise PatcherInputError(
                    "The uncompressed ROM is too large to patch "
                    f"({selected.file_size} bytes, max {ROM_PATCHER_MAX_FILE_SIZE_BYTES})"
                )
            if (
                sum(entry.file_size for entry in members)
                > ROM_PATCHER_MAX_FILE_SIZE_BYTES
            ):
                raise PatcherInputError("The uncompressed ROM archive is too large")
    except PatcherInputError:
        raise
    # Looked up at raise time: several test modules reload zipfile, which
    # rebinds BadZipFile and would let it escape a module-level tuple.
    except (zipfile.BadZipFile, *ZIP_MEMBER_ERRORS) as e:
        raise PatcherInputError("The ROM archive could not be read") from e

    try:
        for name, _size, chunks in read_zip_archive_files(archive_path, [], []):
            if name != selected_name:
                for _chunk in chunks:
                    pass
                continue

            written = 0
            with output_path.open("wb") as output:
                for chunk in chunks:
                    # Budgeted as the bytes come out: `file_size` is whatever
                    # the uploader put there, and a lying header fills the disk.
                    written += len(chunk)
                    if written > ROM_PATCHER_MAX_FILE_SIZE_BYTES:
                        raise PatcherInputError(
                            "The uncompressed ROM is too large to patch"
                        )
                    output.write(chunk)
            break
        else:
            raise PatcherInputError(
                "The selected file was not found uniquely in the ROM archive"
            )
    except ArchiveReadError as e:
        raise PatcherInputError("The ROM archive could not be read") from e
    except PatcherInputError:
        output_path.unlink(missing_ok=True)
        raise

    return selected_name


def _read_zip_entry(
    archive: zipfile.ZipFile, entry: zipfile.ZipInfo
) -> Iterator[bytes]:
    try:
        with archive.open(entry, "r") as source:
            while chunk := source.read(FILE_READ_CHUNK_SIZE):
                yield chunk
    except (zipfile.BadZipFile, *ZIP_MEMBER_ERRORS) as e:
        raise PatcherInputError("The ROM archive could not be read") from e


def _rebuild_zip(
    archive_path: Path,
    output_path: Path,
    patched_path: Path,
    patched_size: int,
    patched_member_name: str,
) -> None:
    try:
        source_archive = zipfile.ZipFile(archive_path, "r")
    except (zipfile.BadZipFile, *ZIP_MEMBER_ERRORS) as e:
        raise PatcherInputError("The ROM archive could not be read") from e

    try:
        with (
            source_archive,
            zipfile.ZipFile(output_path, "w", allowZip64=True) as output_archive,
        ):
            output_archive.comment = source_archive.comment
            for source_entry in source_archive.infolist():
                output_entry = copy.copy(source_entry)
                if output_entry.compress_type not in _WRITABLE_ZIP_COMPRESSION_TYPES:
                    output_entry.compress_type = zipfile.ZIP_DEFLATED

                if source_entry.is_dir():
                    output_archive.writestr(output_entry, b"")
                    continue

                is_patched = source_entry.filename == patched_member_name
                # Declaring the final size up front lets zipfile pick ZIP64 only
                # where it is needed, keeping small entries widely readable.
                output_entry.file_size = (
                    patched_size if is_patched else source_entry.file_size
                )
                with output_archive.open(output_entry, "w") as output_file:
                    if is_patched:
                        with patched_path.open("rb") as patched_file:
                            shutil.copyfileobj(patched_file, output_file)
                    else:
                        for chunk in _read_zip_entry(source_archive, source_entry):
                            output_file.write(chunk)
    except PatcherInputError:
        output_path.unlink(missing_ok=True)
        raise


def _patcher_memory_limit(rom_size: int, patch_size: int) -> int:
    """Bytes of memory the patcher may allocate for files of these sizes."""
    return (
        _PATCHER_BASE_MEMORY_BYTES
        + rom_size
        + max_patch_output_size(rom_size)
        + patch_size * _PATCHER_MEMORY_PER_PATCH_BYTE
    )


def _limit_memory(pid: int, limit: int) -> None:
    """Cap the memory a running child process can allocate, where the OS can."""
    # macOS has no prlimit.
    if not hasattr(resource, "prlimit"):
        return
    try:
        # RLIMIT_AS would also count address space V8 reserves and never uses.
        resource.prlimit(pid, resource.RLIMIT_DATA, (limit, limit))
    except (OSError, ValueError) as e:
        log.warning(f"Could not limit the patcher's memory: {e}")


async def _apply_binary_patch(
    rom_path: Path, patch_path: Path, output_path: Path
) -> bool:
    """Apply ``patch_path`` to ``rom_path`` and write the result to ``output_path``.

    Returns whether the patch's embedded source checksum matched the ROM (always
    ``True`` for formats that carry no source checksum). The patch is applied
    regardless; the result lets callers warn on a likely ROM/patch mismatch.

    Raises :class:`PatcherError` if the subprocess fails, times out, or the
    output file is missing, and :class:`PatcherInputError` if the patch
    declares an output larger than :func:`max_patch_output_size` allows.
    """
    rom_size = (await AnyioPath(rom_path).stat()).st_size
    patch_size = (await AnyioPath(patch_path).stat()).st_size
    proc = await asyncio.create_subprocess_exec(
        "node",
        str(PATCHER_SCRIPT),
        str(rom_path),
        str(patch_path),
        str(output_path),
        str(max_patch_output_size(rom_size)),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _limit_memory(proc.pid, _patcher_memory_limit(rom_size, patch_size))
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=ROM_PATCHER_TIMEOUT
        )
    except asyncio.CancelledError:
        proc.kill()
        raise
    except TimeoutError as e:
        proc.kill()
        await proc.wait()
        raise PatcherError(f"Patching timed out after {ROM_PATCHER_TIMEOUT}s") from e

    if proc.returncode == _OUTPUT_TOO_LARGE_EXIT_CODE:
        raise PatcherInputError("The patch would produce a ROM that is too large")
    if proc.returncode != 0:
        error = _last_json_object(stderr).get("error")
        if isinstance(error, str) and error:
            raise PatcherError(error)
        raise PatcherError(stderr.decode(errors="replace").strip() or "Patching failed")

    if not await AnyioPath(output_path).exists():
        raise PatcherError("Patcher did not produce an output file")

    # The script reports source-checksum validation in its JSON stdout.
    return bool(_last_json_object(stdout).get("validated", True))


def _last_json_object(output: bytes) -> dict[str, Any]:
    """Return the last JSON-object line or ``{}``, ignoring RomPatcher.js logs."""
    for line in reversed(output.decode(errors="replace").splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return {}


async def apply_patch(
    rom_path: Path,
    patch_path: Path,
    output_path: Path,
    archive_member_name: str | None = None,
) -> bool:
    """Apply a patch to a raw ROM or to one member of an archived ROM.

    Args:
        output_path: Should end in `patched_extension(rom_path.name)`, since any
            archive other than a ZIP is repacked as one.

    Returns:
        Whether the patch's source checksum matched the ROM (``True`` for formats
        without one); the patch is applied either way.
    """
    async with _patch_semaphore:
        suffix = archive_suffix(rom_path.name)
        if suffix is None:
            if archive_member_name is not None:
                raise PatcherInputError("Archive member selection requires an archive")
            return await _apply_binary_patch(rom_path, patch_path, output_path)

        extracted_path = output_path.parent / "source_rom"
        if suffix == ".zip":
            member_name = await asyncio.to_thread(
                _extract_zip_member, rom_path, extracted_path, archive_member_name
            )
        else:
            member_name = await asyncio.to_thread(
                _repack_as_zip,
                rom_path,
                output_path,
                extracted_path,
                archive_member_name,
            )
        patched_path = output_path.parent / "patched_rom"
        validated = await _apply_binary_patch(extracted_path, patch_path, patched_path)
        # The intermediates are each as large as the ROM; only the archive is
        # streamed back, so don't keep three copies on disk.
        await AnyioPath(extracted_path).unlink(missing_ok=True)
        patched_size = (await AnyioPath(patched_path).stat()).st_size
        if patched_size > ROM_PATCHER_MAX_FILE_SIZE_BYTES:
            raise PatcherInputError(
                "The patched ROM is too large "
                f"({patched_size} bytes, max {ROM_PATCHER_MAX_FILE_SIZE_BYTES})"
            )
        if suffix == ".zip":
            await asyncio.to_thread(
                _rebuild_zip,
                rom_path,
                output_path,
                patched_path,
                patched_size,
                member_name,
            )
        else:
            await asyncio.to_thread(
                _append_to_zip, output_path, patched_path, member_name
            )
        await AnyioPath(patched_path).unlink(missing_ok=True)
        return validated
