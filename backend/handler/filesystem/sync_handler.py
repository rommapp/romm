import errno
import functools
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, BinaryIO, Final
from uuid import uuid4

from config import SYNC_BASE_PATH
from logger.formatter import highlight as hl
from logger.logger import log
from utils.filesystem import TEMP_FILE_PREFIX

from .base_handler import FSHandler

_FOLDER_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC


def _is_regular(file_stat: os.stat_result, path: str | Path) -> bool:
    if stat.S_ISLNK(file_stat.st_mode):
        log.warning(f"Folder sync: ignoring the link {hl(str(path))}")
    return stat.S_ISREG(file_stat.st_mode)


class FSSyncHandler(FSHandler):
    """Filesystem handler for sync folder operations (File Transfer mode).

    Whatever fills a device's folder can also put links in it, so everything below
    that folder is reached through directory handles that refuse to follow one.
    """

    def __init__(self) -> None:
        super().__init__(base_path=SYNC_BASE_PATH)

    def build_incoming_path(
        self, device_id: str, platform_slug: str | None = None
    ) -> str:
        parts = [device_id, "incoming"]
        if platform_slug:
            parts.append(platform_slug)
        return os.path.join(*parts)

    def build_outgoing_path(
        self, device_id: str, platform_slug: str | None = None
    ) -> str:
        parts = [device_id, "outgoing"]
        if platform_slug:
            parts.append(platform_slug)
        return os.path.join(*parts)

    def build_conflicts_path(
        self, device_id: str, platform_slug: str | None = None
    ) -> str:
        parts = [device_id, "conflicts"]
        if platform_slug:
            parts.append(platform_slug)
        return os.path.join(*parts)

    @contextmanager
    def _open_folder(
        self, device_id: str, *folders: str, create: bool = False
    ) -> Iterator[int]:
        """A directory handle on a folder inside the device's own.

        Raises:
            OSError: A folder is missing, or a link stands in its place.
            ValueError: A name would leave its parent folder.
        """
        for name in (device_id, *folders):
            if name in ("", ".", "..") or "/" in name:
                raise ValueError(f"Invalid sync folder name {name!r}")
        # Only an admin can reach the device's folder itself, so that may be a link.
        device_folder = self.base_path / device_id
        if create:
            device_folder.mkdir(parents=True, exist_ok=True)
        handle = os.open(device_folder, _FOLDER_FLAGS)
        try:
            for name in folders:
                if create:
                    with suppress(FileExistsError):
                        os.mkdir(name, dir_fd=handle)
                child = os.open(name, _FOLDER_FLAGS | os.O_NOFOLLOW, dir_fd=handle)
                os.close(handle)
                handle = child
            yield handle
        finally:
            os.close(handle)

    @contextmanager
    def _open_parent(self, full_path: str) -> Iterator[tuple[int, str]]:
        """A handle on the folder holding a device's file, and the file's name.

        Raises:
            ValueError: The path is outside the sync folder.
        """
        try:
            relative = Path(full_path).relative_to(self.base_path)
        except ValueError as exc:
            raise ValueError(
                f"Path {full_path} is outside the sync base directory"
            ) from exc
        if len(relative.parts) < 2:
            raise ValueError(f"Path {full_path} is not in a device's folder")
        device_id, *folders, name = relative.parts
        with self._open_folder(device_id, *folders) as folder:
            yield folder, name

    def ensure_device_directories(self, device_id: str) -> None:
        for path in (
            self.build_incoming_path(device_id),
            self.build_outgoing_path(device_id),
        ):
            with self._open_folder(*Path(path).parts, create=True):
                pass

        log.info(f"Ensured sync directories for device {device_id}")

    def list_incoming_files(self, device_id: str) -> list[dict[str, Any]]:
        """List all files in a device's incoming directory.

        Returns list of dicts with keys: platform_slug, file_name, full_path, file_size, mtime
        """
        incoming_dir = self.base_path / self.build_incoming_path(device_id)
        results = []
        try:
            with self._open_folder(
                *Path(self.build_incoming_path(device_id)).parts
            ) as (incoming):
                for root, _, names, folder in os.fwalk(".", dir_fd=incoming):
                    relative_root = Path(root)
                    # A file straight under incoming/ names no platform.
                    if not relative_root.parts:
                        continue
                    for name in names:
                        relative_path = relative_root / name
                        full_path = incoming_dir / relative_path
                        try:
                            file_stat = os.stat(
                                name, dir_fd=folder, follow_symlinks=False
                            )
                        except FileNotFoundError:
                            continue
                        if not _is_regular(file_stat, full_path):
                            continue
                        results.append(
                            {
                                "platform_slug": relative_root.parts[0],
                                "file_name": name,
                                "full_path": str(full_path),
                                "relative_path": str(relative_path),
                                "file_size": file_stat.st_size,
                                "mtime": file_stat.st_mtime,
                            }
                        )
        except FileNotFoundError:
            return []
        except NotADirectoryError:
            log.warning(f"Folder sync: {hl(str(incoming_dir))} is not a folder")
            return []

        return results

    def is_incoming_file(self, full_path: str) -> bool:
        """Whether a regular file is at the path, with no link on the way to it."""
        try:
            with self._open_parent(full_path) as (folder, name):
                return _is_regular(
                    os.stat(name, dir_fd=folder, follow_symlinks=False), full_path
                )
        except (OSError, ValueError):
            return False

    @contextmanager
    def open_incoming_file(self, full_path: str) -> Iterator[BinaryIO]:
        """Open a device's file for reading.

        Raises:
            OSError: The path holds no regular file, or goes through a link.
        """
        with self._open_parent(full_path) as (folder, name):
            # Non-blocking, so opening a pipe returns instead of waiting for a writer.
            handle = os.open(
                name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=folder,
            )
        with open(handle, "rb") as file:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise OSError(errno.EINVAL, "Not a regular file", full_path)
            yield file

    def _write(self, folder: int, name: str, data: bytes) -> None:
        # Renamed into place, which replaces a link of that name instead of following it.
        staged = f"{TEMP_FILE_PREFIX}{uuid4().hex}"
        handle = os.open(
            staged,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o666,
            dir_fd=folder,
        )
        try:
            with open(handle, "wb") as file:
                file.write(data)
            os.rename(staged, name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            with suppress(OSError):
                os.unlink(staged, dir_fd=folder)
            raise

    def write_outgoing_file(
        self, device_id: str, platform_slug: str, file_name: str, data: bytes
    ) -> str:
        """Write a file to a device's outgoing directory."""
        path = self.build_outgoing_path(device_id, platform_slug)
        with self._open_folder(*Path(path).parts, create=True) as folder:
            self._write(folder, file_name, data)
        return str(self.base_path / path / file_name)

    def move_to_conflicts(
        self, device_id: str, platform_slug: str, full_path: str
    ) -> str:
        """Move an incoming file to the device's conflicts directory."""
        path = self.build_conflicts_path(device_id, platform_slug)
        with (
            self._open_parent(full_path) as (source, name),
            self._open_folder(*Path(path).parts, create=True) as target,
        ):
            try:
                os.rename(name, name, src_dir_fd=source, dst_dir_fd=target)
            except OSError as exc:
                # The two folders can be separate mounts.
                if exc.errno != errno.EXDEV:
                    raise
                with self.open_incoming_file(full_path) as file:
                    self._write(target, name, file.read())
                os.unlink(name, dir_fd=source)
        return str(self.base_path / path / name)

    def remove_incoming_file(self, full_path: str) -> None:
        """Remove a processed file from the incoming directory."""
        with (
            suppress(FileNotFoundError),
            self._open_parent(full_path) as (
                folder,
                name,
            ),
        ):
            os.unlink(name, dir_fd=folder)


@functools.cache
def get_fs_sync_handler() -> FSSyncHandler:
    """Lazily instantiate the sync folder handler on first use."""
    return FSSyncHandler()
