import asyncio
import fcntl
import hashlib
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from stat import S_ISREG
from typing import Final

from anyio import Path as AnyioPath

from config import (
    APPDATA_MAX_REVISION_BYTES,
    APPDATA_MAX_USER_BYTES,
    MAX_ASSET_UPLOAD_SIZE_BYTES,
)
from logger.logger import log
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
# Room for every current value and an equal number of archived values, including empty ones.
APP_DATA_MAX_REVISIONS: Final = APP_DATA_MAX_USER_ENTRIES * 2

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


@dataclass(frozen=True)
class AppDataRevision:
    path: AnyioPath
    namespace: str
    key: str
    content_hash: str
    size_bytes: int
    mtime: float


def _md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _is_name(name: str, max_length: int) -> bool:
    return len(name) <= max_length and bool(_NAME_RE.fullmatch(name))


def _is_hash(value: str) -> bool:
    return bool(_HASH_RE.fullmatch(value))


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
    """Per-user app data, one current file per key plus immutable revisions."""

    def __init__(self, assets: FSAssetsHandler) -> None:
        self._assets = assets
        self._locks: dict[int, asyncio.Lock] = {}

    def _lock(self, user: User) -> asyncio.Lock:
        return self._locks.setdefault(user.id, asyncio.Lock())

    @asynccontextmanager
    async def _user_lock(self, user: User) -> AsyncIterator[None]:
        """Hold a per-user lock across threads and worker processes."""
        async with self._lock(user):
            folder = self._root(user).parent
            await AnyioPath(folder).mkdir(parents=True, exist_ok=True)
            lock_path = folder / ".appdata.lock"
            fd = await asyncio.to_thread(
                os.open, lock_path, os.O_RDWR | os.O_CREAT, 0o600
            )
            try:
                await asyncio.to_thread(fcntl.flock, fd, fcntl.LOCK_EX)
                yield
            finally:
                await asyncio.to_thread(os.close, fd)

    def _root_path(self, user: User) -> str:
        return os.path.join(self._assets.user_folder_path(user), "appdata")

    def _root(self, user: User) -> Path:
        return self._assets.validate_path(self._root_path(user))

    def _revision_root_path(self, user: User) -> str:
        return os.path.join(self._assets.user_folder_path(user), "appdata_revisions")

    def _revision_root(self, user: User) -> Path:
        return self._assets.validate_path(self._revision_root_path(user))

    def _file(self, user: User, namespace: str, key: str) -> Path:
        if not _is_name(namespace, APP_DATA_NAMESPACE_MAX_LENGTH) or not _is_name(
            key, APP_DATA_KEY_MAX_LENGTH
        ):
            raise ValueError("The namespace or key is not a valid name.")
        return self._root(user) / namespace / key

    def _revision_file(
        self, user: User, namespace: str, key: str, content_hash: str
    ) -> Path:
        if not _is_hash(content_hash):
            raise ValueError("The revision hash is not a valid MD5.")
        return self._revision_root(user) / namespace / key / content_hash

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

    async def _revision_files(self, user: User) -> AsyncIterator[AppDataRevision]:
        root = AnyioPath(self._revision_root(user))
        if not await root.is_dir():
            return
        async for ns_dir in root.iterdir():
            if not _is_name(ns_dir.name, APP_DATA_NAMESPACE_MAX_LENGTH):
                continue
            try:
                key_dirs = [k async for k in ns_dir.iterdir()]
            except (FileNotFoundError, NotADirectoryError):
                continue
            for key_dir in key_dirs:
                if not _is_name(key_dir.name, APP_DATA_KEY_MAX_LENGTH):
                    continue
                try:
                    files = [f async for f in key_dir.iterdir()]
                except (FileNotFoundError, NotADirectoryError):
                    continue
                for file in files:
                    if not _is_hash(file.name):
                        continue
                    try:
                        info = await file.stat()
                    except FileNotFoundError:
                        continue
                    if S_ISREG(info.st_mode):
                        yield AppDataRevision(
                            path=file,
                            namespace=ns_dir.name,
                            key=key_dir.name,
                            content_hash=file.name,
                            size_bytes=info.st_size,
                            mtime=info.st_mtime,
                        )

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

    async def read_revision(
        self, user: User, namespace: str, key: str, content_hash: str
    ) -> tuple[bytes, AppDataEntry] | None:
        return await self._load(
            self._revision_file(user, namespace, key, content_hash), namespace, key
        )

    async def _store_revision(
        self, user: User, namespace: str, key: str, data: bytes, content_hash: str
    ) -> bool:
        path = self._revision_file(user, namespace, key, content_hash)
        existing = await self._load(path, namespace, key)
        if existing:
            if existing[1].content_hash == content_hash:
                return False
            raise AppDataPreconditionFailed()
        await self._assets.write_file(
            data,
            os.path.join(self._revision_root_path(user), namespace, key),
            content_hash,
        )
        return True

    async def _referenced_revisions(
        self,
        user: User,
        namespace: str,
        key: str,
        pending_hash: str,
        replaced_hash: str | None,
    ) -> tuple[set[tuple[str, str, str]], set[str]]:
        current_references = {
            (entry.namespace, entry.key, entry.content_hash)
            for entry in await self.list_entries(user)
        }
        from handler.database import db_save_handler

        save_hashes = db_save_handler.get_appdata_hashes(user.id)
        current_references.add((namespace, key, pending_hash))
        if replaced_hash is not None and replaced_hash != pending_hash:
            current_references.discard((namespace, key, replaced_hash))
        return current_references, save_hashes

    @staticmethod
    def _prune_candidates(
        revisions: list[AppDataRevision],
        current_references: set[tuple[str, str, str]],
        save_hashes: set[str],
    ) -> tuple[list[AppDataRevision], int, int]:
        total = sum(r.size_bytes for r in revisions)
        count = len(revisions)
        to_prune: list[AppDataRevision] = []
        for revision in sorted(revisions, key=lambda r: (r.mtime, str(r.path))):
            if total <= APPDATA_MAX_REVISION_BYTES and count <= APP_DATA_MAX_REVISIONS:
                break
            reference = (revision.namespace, revision.key, revision.content_hash)
            if reference in current_references or revision.content_hash in save_hashes:
                continue
            to_prune.append(revision)
            total -= revision.size_bytes
            count -= 1
        return to_prune, total, count

    async def _check_revision_budget(
        self,
        user: User,
        namespace: str,
        key: str,
        data: bytes,
        content_hash: str,
        current_hash: str | None,
    ) -> None:
        pending_path = AnyioPath(
            self._revision_file(user, namespace, key, content_hash)
        )
        revisions = [
            revision
            async for revision in self._revision_files(user)
            if not (
                revision.namespace == namespace
                and revision.key == key
                and revision.content_hash == content_hash
            )
        ]
        revisions.append(
            AppDataRevision(
                path=pending_path,
                namespace=namespace,
                key=key,
                content_hash=content_hash,
                size_bytes=len(data),
                mtime=datetime.now(UTC).timestamp(),
            )
        )
        current_references, save_hashes = await self._referenced_revisions(
            user, namespace, key, content_hash, current_hash
        )
        _, total, count = self._prune_candidates(
            revisions, current_references, save_hashes
        )
        if total > APPDATA_MAX_REVISION_BYTES or count > APP_DATA_MAX_REVISIONS:
            raise AppDataQuotaExceeded()

    @staticmethod
    async def _remove_empty_revision_dirs(path: AnyioPath) -> None:
        for directory in (path.parent, path.parent.parent):
            with suppress(OSError):
                await directory.rmdir()

    async def _remove_revision(
        self, user: User, namespace: str, key: str, content_hash: str
    ) -> None:
        path = AnyioPath(self._revision_file(user, namespace, key, content_hash))
        with suppress(OSError):
            await path.unlink()
        await self._remove_empty_revision_dirs(path)

    async def _prune_revisions(
        self, user: User, namespace: str, key: str, pending_hash: str
    ) -> None:
        """Prune unreferenced revisions after a current value has been committed."""
        try:
            revisions = [r async for r in self._revision_files(user)]
            current_references, save_hashes = await self._referenced_revisions(
                user, namespace, key, pending_hash, None
            )
            to_prune, _, _ = self._prune_candidates(
                revisions, current_references, save_hashes
            )
            for revision in to_prune:
                with suppress(OSError):
                    await revision.path.unlink()
                await self._remove_empty_revision_dirs(revision.path)
        except Exception:
            log.warning(
                f"Failed to prune app-data revisions for user {user.id}", exc_info=True
            )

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
        async with self._user_lock(user):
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

            content_hash = _md5(data)
            await self._check_revision_budget(
                user, namespace, key, data, content_hash, current_hash
            )
            created_revision = await self._store_revision(
                user, namespace, key, data, content_hash
            )
            try:
                await self._assets.write_file(
                    data, os.path.join(self._root_path(user), namespace), key
                )
            except BaseException:
                if created_revision:
                    await self._remove_revision(user, namespace, key, content_hash)
                raise

            mtime = (await AnyioPath(path).stat()).st_mtime
            entry = self._entry(namespace, key, data, mtime)
            await self._prune_revisions(user, namespace, key, content_hash)
            return entry, current is None

    async def delete(
        self, user: User, namespace: str, key: str, if_match: str | None = None
    ) -> bool:
        """Delete a value and return False if there was none.

        Raises:
            AppDataPreconditionFailed: If-Match did not name the current value.
        """
        path = self._file(user, namespace, key)
        async with self._user_lock(user):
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
        async with self._user_lock(user):
            with suppress(FileNotFoundError):
                await self._assets.remove_directory(self._root_path(user))
            with suppress(FileNotFoundError):
                await self._assets.remove_directory(self._revision_root_path(user))
        self._locks.pop(user.id, None)
