import asyncio
import hashlib
import os
import re
from collections.abc import AsyncIterator, Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from stat import S_ISREG
from typing import Final

from anyio import Path as AnyioPath

from config import APPDATA_MAX_USER_BYTES, MAX_ASSET_UPLOAD_SIZE_BYTES
from models.user import User

from .assets_handler import FSAssetsHandler

# Lowercase only, so two keys never share a file on a case-insensitive disk.
APP_DATA_NAME_PATTERN: Final = r"^[a-z0-9][a-z0-9._-]*$"
# The MD5 that the listing reports as `content_hash`, without the ETag's quotes.
APP_DATA_HASH_PATTERN: Final = r"^[0-9a-f]{32}$"
APP_DATA_NAMESPACE_MAX_LENGTH: Final = 64
APP_DATA_KEY_MAX_LENGTH: Final = 128
# Caps the files a user can create, since an empty value costs no bytes.
APP_DATA_MAX_USER_ENTRIES: Final = 1000
# At most 1 MiB, or the asset upload limit if lower, since values are read whole and hashed on every listing.
APP_DATA_MAX_VALUE_BYTES: Final = min(
    1024 * 1024, MAX_ASSET_UPLOAD_SIZE_BYTES or 1024 * 1024
)

_NAME_RE: Final = re.compile(APP_DATA_NAME_PATTERN)
_HASH_RE: Final = re.compile(APP_DATA_HASH_PATTERN)


class AppDataPreconditionFailed(Exception):
    """An If-Match or If-None-Match condition did not hold."""


class AppDataQuotaExceeded(Exception):
    """The write would take the user past their byte or entry limit."""


@dataclass(frozen=True)
class AppDataEntry:
    namespace: str
    key: str
    size_bytes: int
    content_hash: str
    updated_at: datetime


def _md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _is_name(name: str, max_length: int) -> bool:
    return len(name) <= max_length and bool(_NAME_RE.fullmatch(name))


def etag_matches(header: str, content_hash: str | None) -> bool:
    """Whether an If-Match or If-None-Match header names the current value, where `*` matches any."""
    if content_hash is None:
        return False
    for tag in header.split(","):
        tag = tag.strip()
        if tag == "*":
            return True
        if tag.removeprefix("W/").strip('"') == content_hash:
            return True
    return False


class FSAppDataHandler:
    """Per-user app data, one file per key under the user's assets folder.

    A value whose hash a save records is also kept as a pinned copy named by that hash.
    """

    def __init__(self, assets: FSAssetsHandler) -> None:
        self._assets = assets
        self._locks: dict[int, asyncio.Lock] = {}
        self._pin_locks: dict[int, asyncio.Lock] = {}

    # Serializes a user's writes within this process only; across workers they are best effort.
    def _lock(self, user: User) -> asyncio.Lock:
        return self._locks.setdefault(user.id, asyncio.Lock())

    # Serializes a user's pins and releases, within this process only like writes.
    def pin_lock(self, user: User) -> asyncio.Lock:
        return self._pin_locks.setdefault(user.id, asyncio.Lock())

    def _root_path(self, user: User) -> str:
        return os.path.join(self._assets.user_folder_path(user), "appdata")

    def _root(self, user: User) -> Path:
        return self._assets.validate_path(self._root_path(user))

    def _pinned_root_path(self, user: User) -> str:
        return os.path.join(self._assets.user_folder_path(user), "appdata_pinned")

    def _pinned_root(self, user: User) -> AnyioPath:
        return AnyioPath(self._assets.validate_path(self._pinned_root_path(user)))

    def _pinned_file(self, user: User, content_hash: str) -> AnyioPath:
        if not _HASH_RE.fullmatch(content_hash):
            raise ValueError("The content hash is not an MD5.")
        return self._pinned_root(user) / content_hash

    def _file(self, user: User, namespace: str, key: str) -> Path:
        if not _is_name(namespace, APP_DATA_NAMESPACE_MAX_LENGTH) or not _is_name(
            key, APP_DATA_KEY_MAX_LENGTH
        ):
            raise ValueError("The namespace or key is not a valid name.")
        return self._root(user) / namespace / key

    @staticmethod
    def _entry(namespace: str, key: str, data: bytes, mtime: float) -> AppDataEntry:
        return AppDataEntry(
            namespace=namespace,
            key=key,
            size_bytes=len(data),
            content_hash=_md5(data),
            updated_at=datetime.fromtimestamp(mtime, tz=UTC),
        )

    async def _load(
        self, path: Path, namespace: str, key: str
    ) -> tuple[bytes, AppDataEntry] | None:
        file = AnyioPath(path)
        try:
            data = await file.read_bytes()
            mtime = (await file.stat()).st_mtime
        except (FileNotFoundError, IsADirectoryError):
            return None
        return data, self._entry(namespace, key, data, mtime)

    async def _files(self, user: User) -> AsyncIterator[AnyioPath]:
        root = AnyioPath(self._root(user))
        if not await root.is_dir():
            return
        async for ns_dir in root.iterdir():
            if not _is_name(ns_dir.name, APP_DATA_NAMESPACE_MAX_LENGTH):
                continue
            # A delete removes a namespace's folder with its last key.
            try:
                files = [f async for f in ns_dir.iterdir()]
            except (FileNotFoundError, NotADirectoryError):
                continue
            for file in files:
                if _is_name(file.name, APP_DATA_KEY_MAX_LENGTH):
                    yield file

    async def _usage(self, user: User) -> tuple[int, int]:
        """Return the bytes and the number of values the user has stored."""
        total, count = 0, 0
        async for file in self._files(user):
            with suppress(FileNotFoundError):
                info = await file.stat()
                if S_ISREG(info.st_mode):
                    total += info.st_size
                    count += 1
        return total, count

    async def list_entries(self, user: User) -> list[AppDataEntry]:
        entries: list[AppDataEntry] = []
        async for file in self._files(user):
            loaded = await self._load(Path(file), file.parent.name, file.name)
            if loaded:
                entries.append(loaded[1])
        return sorted(entries, key=lambda e: (e.namespace, e.key))

    async def read(
        self, user: User, namespace: str, key: str
    ) -> tuple[bytes, AppDataEntry] | None:
        return await self._load(self._file(user, namespace, key), namespace, key)

    async def write(
        self,
        user: User,
        namespace: str,
        key: str,
        data: bytes,
        if_match: str | None = None,
        if_none_match: str | None = None,
    ) -> tuple[AppDataEntry, bool]:
        """Store a value and return its entry and whether the key is new.

        Raises:
            AppDataPreconditionFailed: A condition header did not hold.
            AppDataQuotaExceeded: The user's total would pass the limit.
        """
        path = self._file(user, namespace, key)
        async with self._lock(user):
            current = await self._load(path, namespace, key)
            current_hash = current[1].content_hash if current else None
            if if_match is not None and not etag_matches(if_match, current_hash):
                raise AppDataPreconditionFailed()
            if if_none_match is not None and etag_matches(if_none_match, current_hash):
                raise AppDataPreconditionFailed()

            used, count = await self._usage(user)
            current_size = current[1].size_bytes if current else 0
            if used - current_size + len(data) > APPDATA_MAX_USER_BYTES:
                raise AppDataQuotaExceeded()
            if current is None and count >= APP_DATA_MAX_USER_ENTRIES:
                raise AppDataQuotaExceeded()

            await self._assets.write_file(
                data, os.path.join(self._root_path(user), namespace), key
            )
            mtime = (await AnyioPath(path).stat()).st_mtime
            return self._entry(namespace, key, data, mtime), current is None

    async def delete(
        self, user: User, namespace: str, key: str, if_match: str | None = None
    ) -> bool:
        """Delete a value and return False if there was none.

        Raises:
            AppDataPreconditionFailed: If-Match did not name the current value.
        """
        path = self._file(user, namespace, key)
        async with self._lock(user):
            current = await self._load(path, namespace, key)
            if current is None:
                return False
            if if_match is not None and not etag_matches(
                if_match, current[1].content_hash
            ):
                raise AppDataPreconditionFailed()
            await AnyioPath(path).unlink(missing_ok=True)
            try:
                await AnyioPath(path.parent).rmdir()
            except OSError:
                pass  # The namespace still holds other keys.
            return True

    async def delete_all(self, user: User) -> None:
        # Under the lock, so a write already in progress can't recreate the folder.
        async with self._lock(user):
            with suppress(FileNotFoundError):
                await self._assets.remove_directory(self._root_path(user))
        async with self.pin_lock(user):
            with suppress(FileNotFoundError):
                await self._assets.remove_directory(self._pinned_root_path(user))
        self._locks.pop(user.id, None)
        self._pin_locks.pop(user.id, None)

    async def pinned_sizes(self, user: User) -> dict[str, int]:
        """Return the size in bytes of each pinned copy, keyed by content hash."""
        root = self._pinned_root(user)
        sizes: dict[str, int] = {}
        if not await root.is_dir():
            return sizes
        async for file in root.iterdir():
            if _HASH_RE.fullmatch(file.name):
                with suppress(FileNotFoundError):
                    sizes[file.name] = (await file.stat()).st_size
        return sizes

    async def is_pinned(self, user: User, content_hash: str) -> bool:
        return await self._pinned_file(user, content_hash).is_file()

    async def read_pinned(self, user: User, content_hash: str) -> bytes | None:
        try:
            return await self._pinned_file(user, content_hash).read_bytes()
        except (FileNotFoundError, IsADirectoryError):
            return None

    async def pin(self, user: User, content_hash: str) -> bool:
        """Copy the current value with this hash, and return whether a copy is kept."""
        pinned = await self.pinned_sizes(user)
        if content_hash in pinned:
            return True
        # Pinned copies get the same limits as current values, counted separately.
        if len(pinned) >= APP_DATA_MAX_USER_ENTRIES:
            return False
        async for file in self._files(user):
            loaded = await self._load(Path(file), file.parent.name, file.name)
            if loaded and loaded[1].content_hash == content_hash:
                data = loaded[0]
                break
        else:
            return False
        if sum(pinned.values()) + len(data) > APPDATA_MAX_USER_BYTES:
            return False
        await self._assets.write_file(data, self._pinned_root_path(user), content_hash)
        return True

    async def unpin(self, user: User, content_hashes: Iterable[str]) -> None:
        for content_hash in content_hashes:
            await self._pinned_file(user, content_hash).unlink(missing_ok=True)
