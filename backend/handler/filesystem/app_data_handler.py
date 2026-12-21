import asyncio
import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from anyio import Path as AnyioPath

from models.user import User
from utils.filesystem import SERVED_FILE_MODE, TEMP_FILE_PREFIX

from .assets_handler import FSAssetsHandler

# Lowercase only, so two keys never share a file on a case-insensitive disk.
APP_DATA_NAME_PATTERN: Final = r"^[a-z0-9][a-z0-9._-]*$"
APP_DATA_NAMESPACE_MAX_LENGTH: Final = 64
APP_DATA_KEY_MAX_LENGTH: Final = 128
APP_DATA_MAX_VALUE_BYTES: Final = 1024 * 1024
APP_DATA_MAX_USER_BYTES: Final = 16 * 1024 * 1024

_NAME_RE: Final = re.compile(APP_DATA_NAME_PATTERN)


class AppDataPreconditionFailed(Exception):
    """An If-Match or If-None-Match condition did not hold."""


class AppDataQuotaExceeded(Exception):
    """The write would take the user past their storage limit."""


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
    """Whether an If-Match or If-None-Match header names the current value.

    `*` matches any existing value. Weak tags compare like strong ones, since
    the tag is a hash of the bytes.
    """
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

    Writes for a user are serialized within this process only; across worker
    processes a conditional write is best effort.
    """

    def __init__(self, assets: FSAssetsHandler) -> None:
        self._assets = assets
        self._locks: dict[int, asyncio.Lock] = {}

    def _lock(self, user: User) -> asyncio.Lock:
        return self._locks.setdefault(user.id, asyncio.Lock())

    def _root(self, user: User) -> Path:
        return self._assets.validate_path(
            os.path.join(self._assets.user_folder_path(user), "appdata")
        )

    def _file(self, user: User, namespace: str, key: str) -> Path:
        if not _is_name(namespace, APP_DATA_NAMESPACE_MAX_LENGTH) or not _is_name(
            key, APP_DATA_KEY_MAX_LENGTH
        ):
            raise ValueError("Invalid namespace or key")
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

    async def list_entries(
        self, user: User, namespace: str | None = None
    ) -> list[AppDataEntry]:
        root = AnyioPath(self._root(user))
        if not await root.is_dir():
            return []
        entries: list[AppDataEntry] = []
        async for ns_dir in root.iterdir():
            if not _is_name(ns_dir.name, APP_DATA_NAMESPACE_MAX_LENGTH):
                continue
            if namespace is not None and ns_dir.name != namespace:
                continue
            # A delete removes a namespace's folder with its last key.
            try:
                files = [f async for f in ns_dir.iterdir()]
            except (FileNotFoundError, NotADirectoryError):
                continue
            for file in files:
                if not _is_name(file.name, APP_DATA_KEY_MAX_LENGTH):
                    continue
                loaded = await self._load(Path(file), ns_dir.name, file.name)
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

            used = sum(e.size_bytes for e in await self.list_entries(user))
            current_size = current[1].size_bytes if current else 0
            if used - current_size + len(data) > APP_DATA_MAX_USER_BYTES:
                raise AppDataQuotaExceeded()

            await asyncio.to_thread(self._replace, path, data)
            mtime = (await AnyioPath(path).stat()).st_mtime
            return self._entry(namespace, key, data, mtime), current is None

    @staticmethod
    def _replace(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=TEMP_FILE_PREFIX)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.chmod(temp, SERVED_FILE_MODE)
            os.replace(temp, path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    async def delete(
        self, user: User, namespace: str, key: str, if_match: str | None = None
    ) -> bool:
        """Delete a value; False if there was none.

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
        await asyncio.to_thread(shutil.rmtree, self._root(user), ignore_errors=True)
