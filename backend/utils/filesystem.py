import errno
import filecmp
import os
import posixpath
import re
import shutil
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final, Literal

from logger.logger import log

ArchiveFormat = Literal["zip", "tar", "gzip", "bz2", "xz", "7z", "rar"]

# Longest suffix first, so a .tar.gz is not taken for a plain .gz.
ARCHIVE_FORMAT_BY_SUFFIX: Final[tuple[tuple[str, ArchiveFormat], ...]] = (
    (".tar.gz", "tar"),
    (".tar.bz2", "tar"),
    (".tar.xz", "tar"),
    (".tgz", "tar"),
    (".tbz2", "tar"),
    (".txz", "tar"),
    (".tar", "tar"),
    (".zip", "zip"),
    (".gz", "gzip"),
    (".bz2", "bz2"),
    (".xz", "xz"),
    (".7z", "7z"),
    (".rar", "rar"),
)

# Container file extensions treated as compressed archives across modules
# (roms_handler for hashing decisions, rahasher for skipping disc-platform
# buffer-hash attempts, feeds for PKGi passthrough).
COMPRESSED_FILE_EXTENSIONS: frozenset[str] = frozenset(
    suffix for suffix, _ in ARCHIVE_FORMAT_BY_SUFFIX
)

# str.endswith takes a tuple, never a set, so it is built once here.
COMPRESSED_FILE_SUFFIXES: tuple[str, ...] = tuple(COMPRESSED_FILE_EXTENSIONS)


def archive_suffix(file_name: str) -> str | None:
    """The archive extension a file name ends in, such as `.tar.gz`, or None."""
    lower = file_name.lower()
    return next(
        (suffix for suffix, _ in ARCHIVE_FORMAT_BY_SUFFIX if lower.endswith(suffix)),
        None,
    )


# tempfile.mkstemp creates files 0600, too narrow for the nginx user to read.
SERVED_FILE_MODE = 0o644

# Prefix of in-progress writes and staged conversions, renamed into place once
# complete. Scans skip dot-prefixed names, so these stay unseen.
TEMP_FILE_PREFIX = ".romm_tmp_"


def iter_files(path: str, recursive: bool = False) -> Iterator[tuple[Path, str]]:
    """List files in a directory.

    Yields tuples where the first element is the path to the directory where the file is located,
    and the second element is the name of the file.
    """
    for root, _, files in os.walk(path, topdown=True):
        # Files in one folder share a single Path, to save memory when a caller keeps the listing.
        root_path = Path(root)
        for file in files:
            yield root_path, file
        if not recursive:
            break


def iter_directories(path: str, recursive: bool = False) -> Iterator[tuple[Path, str]]:
    """List directories in a directory.

    Yields tuples where the first element is the path to the directory where the directory is located,
    and the second element is the name of the directory.
    """
    for root, dirs, _ in os.walk(path, topdown=True):
        for directory in dirs:
            yield Path(root), directory
        if not recursive:
            break


# errno values that mean "hardlink not possible here, fall back to copy".
# EXDEV: cross-device link. EPERM: filesystem doesn't permit/support hardlinks
# (e.g. FAT32, exFAT, some network mounts). EOPNOTSUPP/ENOTSUP: same, on BSD/macOS.
# EMLINK: source already has the maximum number of hardlinks for the filesystem.
LINK_FALLBACK_ERRNOS: frozenset[int] = frozenset(
    e
    for e in (
        getattr(errno, "EXDEV", None),
        getattr(errno, "EPERM", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EMLINK", None),
        getattr(errno, "EACCES", None),
    )
    if e is not None
)


def rel_platform_folder(fs_path: str, platform_fs_path: str) -> str:
    """The part of a rom's folder that sits below its platform folder.

    Args:
        fs_path: The rom's folder.
        platform_fs_path: The platform folder holding the metadata export files.
    Returns:
        `Disks/Set A` for a rom nested by a custom library structure, empty for one
        sitting directly in the platform folder.
    """
    rel = fs_path.removeprefix(f"{platform_fs_path}/")
    return "" if rel in (fs_path, platform_fs_path) else rel


def platform_folder_key(fs_slug: str) -> str:
    """What two platform rows have in common when they name the same library folder."""
    # The scan matches folder names without case too.
    return posixpath.normpath(fs_slug.strip()).lower()


def join_rel_path(*parts: str) -> str:
    """Join the non-empty parts of a path written into an export file."""
    return "/".join(part for part in parts if part)


def link_or_copy_file(source: Path, dest: Path) -> None:
    """Place ``source`` at ``dest`` via hardlink (preferred) or copy (fallback),
    atomically replacing ``dest`` if it already exists. Caller is responsible
    for creating ``dest.parent``.

    Hardlinking is preferred because it's instantaneous and uses no extra disk
    space, but only works within a single filesystem. If linking isn't possible,
    we transparently fall back to ``shutil.copy2`` (preserving metadata).

    Overwriting is atomic: we link/copy to a tempfile in dest's directory, then
    rename it onto dest, which mirrors shutil.copy2's overwrite-on-exists
    behavior.
    """
    tmp_path = dest.parent / f".romm_link_tmp_{os.urandom(8).hex()}"
    try:
        try:
            os.link(source, tmp_path)
        except OSError as exc:
            if exc.errno not in LINK_FALLBACK_ERRNOS:
                raise
            shutil.copy2(source, tmp_path)
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def path_within(path: Path, root: Path) -> str | None:
    """`path` relative to `root` in POSIX form, or None when it lies outside `root`."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


# FAT keeps mtimes to two seconds, the coarsest of the filesystems a library is on.
_COPY_MTIME_TOLERANCE_SECONDS: Final = 2


def _same_file_content(source: Path, dest: Path) -> bool:
    """Whether two paths are one hard-linked file, or hold the same content."""
    source_stat, dest_stat = source.stat(), dest.stat()
    if os.path.samestat(source_stat, dest_stat):
        return True
    if source_stat.st_size != dest_stat.st_size:
        return False
    # A copy keeps its source's mtime, rounded to what its filesystem stores, so
    # an unchanged export compares by stat alone.
    if abs(source_stat.st_mtime - dest_stat.st_mtime) <= _COPY_MTIME_TOLERANCE_SECONDS:
        return True
    return filecmp.cmp(source, dest, shallow=False)


def place_export_asset(source: Path, dest: Path, *, overwrite: bool = False) -> bool:
    """Link or copy an exported asset to ``dest``.

    Args:
        source: The file to export.
        dest: Where the export file expects it.
        overwrite: Replace a file already at ``dest`` that differs from ``source``,
            instead of keeping it.
    Returns:
        Whether ``dest`` holds a file afterwards.
    """
    if dest.exists() and not overwrite:
        return True

    # Metadata scanned before unfetched media paths were cleared can still
    # point at files that were never downloaded.
    if not source.is_file():
        log.debug(f"Skipping asset {source}: source file is missing")
        return dest.exists()

    dest.parent.mkdir(parents=True, exist_ok=True)

    try:
        if not (dest.exists() and _same_file_content(source, dest)):
            link_or_copy_file(source, dest)
        return True
    except OSError as e:
        log.warning(f"Failed to copy {source} -> {dest}: {e}")
        return dest.exists()


INVALID_CHARS_HYPHENS = re.compile(r"[\\/:|]")
INVALID_CHARS_EMPTY = re.compile(r'[*?"<>]')

# C0 controls plus DEL. Illegal on most filesystems, and a line feed in a name
# that reaches a line-oriented protocol (the nginx mod_zip manifest) would split
# the record it sits in.
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# NAME_MAX on ext4, XFS, Btrfs and ZFS. The limit is in bytes, so a CJK name
# reaches it at about 85 characters.
FILE_NAME_MAX_BYTES = 255


def check_plain_text(value: str) -> None:
    """Raise ValueError if `value` holds a control character or can't be stored as UTF-8."""
    if CONTROL_CHARS.search(value):
        raise ValueError("Control characters are not allowed")
    try:
        value.encode()
    except UnicodeEncodeError as exc:
        raise ValueError("Not valid Unicode text") from exc


def check_filename_length(filename: str) -> None:
    """Raise ValueError if `filename` is too long for the filesystem to create."""
    if len(filename.encode()) > FILE_NAME_MAX_BYTES:
        raise ValueError(
            f"Filename exceeds the filesystem limit of {FILE_NAME_MAX_BYTES} bytes"
        )


def check_folder_name(name: str) -> None:
    """Raise ValueError unless `name` is one plain folder name, not a path."""
    if not name.strip() or name in (".", "..") or "/" in name:
        raise ValueError("Not a folder name")
    check_plain_text(name)
    check_filename_length(name)


def spelled_on_disk(parent: Path, name: str, entries: Iterable[str]) -> str | None:
    """The one of `parent`'s `entries` that `name` opens, or None when it opens none.

    A filesystem can ignore case, trailing dots or Unicode composition, so one
    folder can answer to several names.
    """
    try:
        wanted = os.lstat(parent / name)
    except OSError:
        return None
    for entry in entries:
        try:
            if os.path.samestat(wanted, os.lstat(parent / entry)):
                return entry
        except OSError:
            continue
    return None


def fit_filename(name: str, tail: str) -> str:
    """`name` cut so `name + tail` fits in FILE_NAME_MAX_BYTES, never splitting
    a character."""
    room = max(FILE_NAME_MAX_BYTES - len(tail.encode()), 0)
    return name.encode()[:room].decode(errors="ignore") + tail


def sanitize_filename(filename: str) -> str:
    """
    Replace invalid characters in the filename to make it valid across common filesystems
    and prevent path-traversal attacks.

    Args:
    - filename (str): The filename to sanitize.

    Returns:
    - str: The sanitized filename (always a bare name, never a path).

    Raises:
    - ValueError: If the filename is empty or a reserved traversal name.
    """
    # Strip directory components first to neutralise path-traversal payloads
    sanitized_filename = os.path.basename(filename)

    # Replace some invalid characters with hyphen
    sanitized_filename = INVALID_CHARS_HYPHENS.sub("-", sanitized_filename)

    # Remove other invalid characters
    sanitized_filename = INVALID_CHARS_EMPTY.sub("", sanitized_filename)

    # Drop control characters, null bytes included (ZFS allows every other character)
    sanitized_filename = CONTROL_CHARS.sub("", sanitized_filename)

    # Remove leading/trailing whitespace
    sanitized_filename = sanitized_filename.strip()

    # Reject empty, current-directory, or parent-directory names
    if not sanitized_filename or sanitized_filename in (".", ".."):
        raise ValueError("Filename cannot be empty after sanitization")

    return sanitized_filename
