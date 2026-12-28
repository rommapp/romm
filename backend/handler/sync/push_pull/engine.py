"""Two-way save sync with a device's directories, one slot per save on the device."""

from __future__ import annotations

import asyncio
import hashlib
import json
import zipfile
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import cached_property
from tempfile import SpooledTemporaryFile
from typing import IO, Any

from redis.exceptions import RedisError

from config import MAX_SAVES_PER_SLOT
from handler.assets.store import prune_save_slot, reserve_version_name
from handler.auth.rom_visibility import RomVisibilityFilter
from handler.database import (
    db_deleted_asset_handler,
    db_device_handler,
    db_device_save_sync_handler,
    db_permission_handler,
    db_rom_handler,
    db_save_handler,
    db_sync_session_handler,
    db_user_handler,
)
from handler.filesystem import fs_asset_handler
from handler.filesystem.assets_handler import hash_save_content
from handler.redis_handler import async_cache
from handler.sync.comparison import compare_missing_server_save, compare_save_state
from handler.sync.push_pull.locations import (
    RETIRED_SUFFIX,
    STAGING_SUFFIX,
    RomIndex,
    SaveLocation,
    is_safe_name,
)
from handler.sync.push_pull.remote import (
    DEVICE_SYNC_SECONDS,
    RemoteEntry,
    RemoteFileTooLarge,
    RemoteFs,
    RemoteNotFound,
    RemoteUnreachable,
)
from handler.sync.push_pull.targets import TargetInvalid, resolve_target
from islands.snapshots.legacy.bridge import hold_legacy_upload
from logger.formatter import highlight as hl
from logger.logger import log
from models.assets import Save, SaveLineage
from models.device import Device
from models.device_save_sync import DeviceSaveSync
from models.platform import Platform
from models.rom import Rom
from models.sync_session import SyncSession, SyncSessionStatus
from models.user import User
from utils.datetime import to_utc
from utils.filesystem import check_filename_length
from utils.zip_bounds import uses_deflate64

CACHE_PREFIX = "romm:push_pull"

# A save past this spills from memory to a temporary file.
_SPOOL_MAX_BYTES = 16 * 1024 * 1024
_FINGERPRINT_TTL_SECONDS = 30 * 24 * 60 * 60
# Outlives the longest sync, so a killed job never holds it for good.
_LOCK_TTL_SECONDS = DEVICE_SYNC_SECONDS + 10 * 60
# The saves one sync takes from all of a device's directories together.
_MAX_SYNC_ENTRIES = 50_000

# A slot's versions on the server: (rom id, slot, lineage).
SlotKey = tuple[int, str, SaveLineage]


class SaveInvalid(Exception):
    """A save on the device, or a stored version of one, is not one this location takes."""


@dataclass
class SyncCounts:
    pulled: int = 0
    pushed: int = 0
    unchanged: int = 0
    conflicts: int = 0
    unmatched: int = 0
    failed: int = 0

    @property
    def completed(self) -> int:
        return self.pulled + self.pushed


def _fingerprint(location: SaveLocation, files: list[RemoteEntry]) -> str:
    """What changes whenever the device rewrites a save."""
    if location.unit == "file":
        # Staged under another name, so a pushed file keeps its fingerprint.
        files = [replace(f, name="") for f in files]
    listing = sorted(
        (f.name, f.size, f.modified.isoformat() if f.modified else "") for f in files
    )
    return hashlib.sha256(json.dumps(listing).encode()).hexdigest()


class _HashingSink:
    """A zip entry being written, and the md5 of what went into it."""

    def __init__(self, entry: IO[bytes]) -> None:
        self._entry = entry
        self.md5 = hashlib.md5(usedforsecurity=False)

    def write(self, chunk: bytes) -> None:
        self.md5.update(chunk)
        self._entry.write(chunk)


@dataclass
class _Download:
    """A save as it is stored, and its content hash."""

    content: SpooledTemporaryFile[bytes]
    content_hash: str

    @property
    def size(self) -> int:
        return self.content.seek(0, 2)


def _stored_members(
    path: str, folder: str, location: SaveLocation
) -> list[zipfile.ZipInfo]:
    """The entries of a stored folder save, checked to be one flat folder.

    Raises:
        SaveInvalid: The zip holds anything else, or exceeds the location's limits.
    """
    try:
        with zipfile.ZipFile(path) as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
    except zipfile.BadZipFile as exc:
        raise SaveInvalid(f"{path} is not a zip") from exc
    if len(infos) > location.max_files or (
        sum(info.file_size for info in infos) > location.max_bytes
    ):
        raise SaveInvalid(f"{path} exceeds the save limits")
    names = set()
    for info in infos:
        if uses_deflate64(info):
            raise SaveInvalid(f"{path} uses Deflate64 compression")
        parent, _, name = info.filename.rpartition("/")
        if parent not in ("", folder) or not is_safe_name(name):
            raise SaveInvalid(f"{path} holds {info.filename}")
        names.add(name)
    if not location.is_complete(names):
        raise SaveInvalid(f"{path} is not a whole save")
    return infos


class _PushPullSync:
    def __init__(
        self,
        device: Device,
        remote: RemoteFs,
        locations: list[SaveLocation],
        session_id: int,
        visibility: RomVisibilityFilter,
    ) -> None:
        self.device = device
        self.remote = remote
        self.locations = locations
        self.session_id = session_id
        self.visibility = visibility
        self.counts = SyncCounts()
        self._planned = 0
        self._done = 0
        self._roms: dict[int, RomIndex] = {}
        # Each slot's versions, newest first.
        self._versions: dict[int, dict[SlotKey, list[Save]]] = {}

    async def run(self) -> SyncCounts:
        listed: list[tuple[SaveLocation, list[RemoteEntry]]] = []
        total = 0
        for location in self.locations:
            try:
                await self._recover_interrupted_pushes(location)
                entries = await self.remote.list(location.path)
            except RemoteNotFound:
                log.warning(
                    f"Push-pull: {location.path} is missing on device {self.device.id}"
                )
                continue
            held = [e for e in entries if location.holds(e)]
            total += len(held)
            if total > _MAX_SYNC_ENTRIES:
                raise RemoteFileTooLarge(
                    f"The device holds over {_MAX_SYNC_ENTRIES} saves"
                )
            listed.append((location, held))

        self._plan(sum(len(entries) for _, entries in listed))
        for location, entries in listed:
            for entry in entries:
                try:
                    await self._sync_unit(location, entry)
                except RemoteUnreachable:
                    raise
                except Exception:
                    log.error(
                        f"Push-pull: failed to sync {hl(entry.name)} "
                        f"on device {self.device.id}",
                        exc_info=True,
                    )
                    self.counts.failed += 1
                await self._advance(entry.name)
            if location.portable:
                await self._push_missing(location, {e.name for e in entries})
        return self.counts

    def _plan(self, more: int) -> None:
        self._planned += more
        db_sync_session_handler.update_session(
            session_id=self.session_id,
            data={
                "status": SyncSessionStatus.IN_PROGRESS,
                "operations_planned": self._planned,
            },
        )

    async def _advance(self, current_file: str) -> None:
        from endpoints.sockets.sync import emit_sync_progress

        self._done += 1
        await emit_sync_progress(
            user_id=self.device.user_id,
            device_id=self.device.id,
            session_id=self.session_id,
            operations_completed=self._done,
            operations_planned=self._planned,
            current_file=current_file,
        )

    @cached_property
    def _user(self) -> User:
        user = db_user_handler.get_user(self.device.user_id)
        if user is None:
            raise LookupError(f"Device {self.device.id} has no user")
        return user

    def _roms_of(self, platform: Platform) -> RomIndex:
        if platform.id not in self._roms:
            self._roms[platform.id] = RomIndex(
                list(
                    db_rom_handler.get_roms_scalar(
                        platform_ids=[platform.id], visibility=self.visibility
                    )
                )
            )
        return self._roms[platform.id]

    def _versions_of(self, platform: Platform) -> dict[SlotKey, list[Save]]:
        """Every slot's versions of the owner's saves on `platform`."""
        if platform.id not in self._versions:
            versions: dict[SlotKey, list[Save]] = {}
            for save in db_save_handler.get_saves(
                user_id=self.device.user_id,
                platform_id=platform.id,
                slot_not_null=True,
                order_by="updated_at",
                visibility=self.visibility,
            ):
                if save.slot and save.rom_id:
                    key = (
                        save.rom_id,
                        save.slot,
                        SaveLineage.of(save.emulator, save.file_name),
                    )
                    versions.setdefault(key, []).append(save)
            self._versions[platform.id] = versions
        return self._versions[platform.id]

    def _loadable(self, location: SaveLocation, versions: list[Save]) -> list[Save]:
        """The versions this device can load: all of them, or only its own when saves are not portable."""
        if location.portable:
            return versions
        return [v for v in versions if v.origin_device_id == self.device.id]

    def _baseline(self, versions: list[Save]) -> DeviceSaveSync | None:
        """The latest sync of any version, so a newer one reads as a server change."""
        syncs = db_device_save_sync_handler.get_syncs_for_device_and_saves(
            device_id=self.device.id, save_ids=[v.id for v in versions]
        )
        return max(syncs, key=lambda s: to_utc(s.last_synced_at), default=None)

    async def _remove(self, location: SaveLocation, path: str) -> None:
        if location.unit == "folder":
            await self.remote.remove_tree(path)
        else:
            await self.remote.remove(path)

    async def _recover_interrupted_pushes(self, location: SaveLocation) -> None:
        """Finish or undo a push a dropped connection left half done."""
        entries = {e.name for e in await self.remote.list(location.path)}
        for name in entries:
            path = location.unit_path(name)
            if name.endswith(RETIRED_SUFFIX):
                original = name.removesuffix(RETIRED_SUFFIX)
                if original in entries:
                    await self._remove(location, path)
                else:
                    await self.remote.rename(path, location.unit_path(original))
                log.warning(f"Push-pull: recovered an interrupted push of {original}")
            elif name.endswith(STAGING_SUFFIX):
                await self._remove(location, path)

    def _fingerprint_key(self, location: SaveLocation, name: str) -> str:
        return f"{CACHE_PREFIX}:{self.device.id}:{location.unit_path(name)}"

    async def _known_hash(
        self, location: SaveLocation, name: str, fingerprint: str
    ) -> str | None:
        """The save's content hash when its files are as last seen."""
        try:
            raw = await async_cache.get(self._fingerprint_key(location, name))
        except RedisError:
            return None
        if not raw:
            return None
        known = json.loads(raw)
        return known["hash"] if known.get("fingerprint") == fingerprint else None

    async def _remember_hash(
        self, location: SaveLocation, name: str, fingerprint: str, content_hash: str
    ) -> None:
        value = json.dumps({"fingerprint": fingerprint, "hash": content_hash})
        try:
            await async_cache.set(
                self._fingerprint_key(location, name),
                value,
                ex=_FINGERPRINT_TTL_SECONDS,
            )
        except RedisError as exc:
            log.debug(f"Push-pull: could not remember {name}'s hash: {exc}")

    async def _list_folder(
        self, location: SaveLocation, name: str
    ) -> list[RemoteEntry]:
        files = await self.remote.list(location.unit_path(name))
        if any(f.is_dir for f in files):
            raise SaveInvalid(f"{name} holds a subfolder")
        if len(files) > location.max_files or sum(f.size for f in files) > (
            location.max_bytes
        ):
            raise SaveInvalid(f"{name} exceeds the save limits")
        return files

    async def _files_of(
        self, location: SaveLocation, entry: RemoteEntry
    ) -> list[RemoteEntry]:
        """The files a save is made of: itself, or a folder's contents."""
        if location.unit == "folder":
            return await self._list_folder(location, entry.name)
        if entry.size > location.max_bytes:
            raise SaveInvalid(f"{entry.name} exceeds the save limits")
        return [entry]

    async def _fingerprint_now(self, location: SaveLocation, name: str) -> str | None:
        """The save's fingerprint as it stands, or None when it is gone."""
        if location.unit == "file":
            entry = await self.remote.stat(location.unit_path(name))
            if entry is None or entry.is_dir:
                return None
            return _fingerprint(location, [entry])
        try:
            return _fingerprint(location, await self._list_folder(location, name))
        except RemoteNotFound:
            return None

    async def _download(
        self, location: SaveLocation, name: str, files: list[RemoteEntry]
    ) -> _Download | None:
        """The save as stored, or None when the device rewrote it meanwhile."""
        content: SpooledTemporaryFile[bytes] = SpooledTemporaryFile(
            max_size=_SPOOL_MAX_BYTES
        )
        try:
            if location.unit == "folder":
                content_hash = await self._zip_folder(location, name, files, content)
            else:
                await self.remote.download(
                    location.unit_path(name), content.write, location.max_bytes
                )
                file_hash = await asyncio.to_thread(hash_save_content, content)
                if file_hash is None:
                    raise SaveInvalid(f"{name} could not be hashed")
                content_hash = file_hash
            # Files read across a save are from two moments, so a change voids it.
            if await self._fingerprint_now(location, name) != _fingerprint(
                location, files
            ):
                log.info(
                    f"Push-pull: {hl(name)} changed while read, left for next sync"
                )
                content.close()
                return None
        except BaseException:
            content.close()
            raise
        return _Download(content=content, content_hash=content_hash)

    async def _zip_folder(
        self,
        location: SaveLocation,
        folder: str,
        files: list[RemoteEntry],
        content: IO[bytes],
    ) -> str:
        """Zip a folder into `content`, returning the hash `hash_zip_contents` gives it."""
        budget = location.max_bytes
        entry_hashes = []
        with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED) as zf:
            for file in sorted(files, key=lambda f: f.name):
                if not is_safe_name(file.name):
                    raise SaveInvalid(f"{folder} holds {file.name!r}")
                member = f"{folder}/{file.name}"
                with zf.open(member, "w", force_zip64=True) as entry:
                    sink = _HashingSink(entry)
                    budget -= await self.remote.download(
                        f"{location.unit_path(folder)}/{file.name}", sink.write, budget
                    )
                entry_hashes.append(f"{member}:{sink.md5.hexdigest()}")
        return hashlib.md5(
            "\n".join(entry_hashes).encode(), usedforsecurity=False
        ).hexdigest()

    async def _sync_unit(self, location: SaveLocation, entry: RemoteEntry) -> None:
        name = entry.name
        files = await self._files_of(location, entry)
        if not files:
            return
        names = {f.name for f in files}
        # A game mid-save leaves part of a save, which must not become a version.
        if not location.is_complete(names):
            log.info(f"Push-pull: {hl(name)} is not a whole save, left for next sync")
            return

        rom = await location.match_rom(
            self.remote, name, names, self._roms_of(location.platform)
        )
        if rom is None:
            self.counts.unmatched += 1
            log.debug(f"Push-pull: no ROM in the library matches {hl(name)}")
            return

        fingerprint = _fingerprint(location, files)
        download: _Download | None = None
        try:
            device_hash = await self._known_hash(location, name, fingerprint)
            if device_hash is None:
                download = await self._download(location, name, files)
                if download is None:
                    return
                device_hash = download.content_hash
                await self._remember_hash(location, name, fingerprint, device_hash)
            await self._reconcile(
                location, rom, name, files, fingerprint, device_hash, download
            )
        finally:
            if download:
                download.content.close()

    async def _reconcile(
        self,
        location: SaveLocation,
        rom: Rom,
        slot: str,
        files: list[RemoteEntry],
        fingerprint: str,
        device_hash: str,
        download: _Download | None,
    ) -> None:
        key = (rom.id, slot, location.lineage(slot))
        versions = self._loadable(
            location, self._versions_of(location.platform).get(key, [])
        )
        written_at = max(
            (f.modified for f in files if f.modified),
            default=datetime.now(timezone.utc),
        )
        if not versions:
            missing = compare_missing_server_save(
                device_hash,
                written_at,
                db_deleted_asset_handler.removal_times(
                    self.device.user_id, rom.id, slot
                ),
            )
            if missing.action == "delete":
                # Deleted on the server: not pulled back, and left on the device.
                self.counts.unchanged += 1
                return
            await self._pull(location, rom, slot, files, download, device_hash)
            return
        head = versions[0]

        device_sync = self._baseline(versions)
        if device_sync and device_sync.is_untracked:
            self.counts.unchanged += 1
            return
        changed_on_device = bool(
            device_sync
            and device_sync.last_sync_hash
            and device_sync.last_sync_hash != device_hash
        )
        result = compare_save_state(
            client_hash=device_hash,
            # A hash past the baseline was written after that sync, whatever
            # the device's clock says.
            client_updated_at=(
                datetime.now(timezone.utc) if changed_on_device else written_at
            ),
            server_hash=head.content_hash,
            server_updated_at=head.updated_at,
            device_last_synced_at=device_sync.last_synced_at if device_sync else None,
            device_last_sync_hash=device_sync.last_sync_hash if device_sync else None,
            device_last_sync_server_hash=(
                device_sync.last_sync_server_hash if device_sync else None
            ),
            removed_at=(
                db_deleted_asset_handler.removal_times(
                    self.device.user_id, rom.id, slot
                )
                if device_hash != head.content_hash
                else None
            ),
        )

        if result.action == "no_op":
            # Only identical content is a baseline; recording a timestamp-only
            # no-op would hide the difference from the next comparison.
            if device_hash == head.content_hash:
                db_device_save_sync_handler.upsert_sync(
                    device_id=self.device.id,
                    save_id=head.id,
                    last_sync_hash=device_hash,
                    last_sync_server_hash=device_hash,
                )
            self.counts.unchanged += 1
        elif result.action == "upload":
            await self._pull(location, rom, slot, files, download, device_hash)
        elif result.action == "download":
            if await self._push(location, head, slot, expected=fingerprint):
                self.counts.pushed += 1
            else:
                self.counts.unchanged += 1
        elif result.action == "conflict":
            await self._report_conflict(rom, slot, result.reason)

    async def _pull(
        self,
        location: SaveLocation,
        rom: Rom,
        slot: str,
        files: list[RemoteEntry],
        download: _Download | None,
        content_hash: str,
    ) -> None:
        """File the device's save as the slot's newest version."""
        user = self._user
        lineage = location.lineage(slot)
        existing = db_save_handler.get_save_by_content_hash(
            user_id=user.id, rom_id=rom.id, content_hash=content_hash, slot=slot
        )
        if (
            existing
            and SaveLineage.of(existing.emulator, existing.file_name) == lineage
            and self._loadable(location, [existing])
        ):
            save = db_save_handler.promote_to_slot_head(existing)
            # A retry of the head keeps the channel where it is.
            if save.updated_at != existing.updated_at:
                await hold_legacy_upload(save, user, rom, self.device.id)
        else:
            owned = download is None
            if download is None:
                download = await self._download(location, slot, files)
                if download is None:
                    return
            try:
                save = await self._store(location, rom, slot, download)
            finally:
                if owned:
                    download.content.close()
            await hold_legacy_upload(save, user, rom, self.device.id)

        # Last, so a version the bridge just made a snapshot hold is never pruned.
        if MAX_SAVES_PER_SLOT:
            await prune_save_slot(
                user.id,
                rom.id,
                slot,
                MAX_SAVES_PER_SLOT,
                lineage=lineage,
                origin_device_id=None if location.portable else self.device.id,
            )
        db_device_save_sync_handler.upsert_sync(
            device_id=self.device.id,
            save_id=save.id,
            last_sync_hash=content_hash,
            last_sync_server_hash=content_hash,
        )
        versions = self._versions_of(location.platform).setdefault(
            (rom.id, slot, lineage), []
        )
        versions[:] = [save, *(v for v in versions if v.id != save.id)]
        self.counts.pulled += 1

    async def _store(
        self, location: SaveLocation, rom: Rom, slot: str, download: _Download
    ) -> Save:
        user = self._user
        saves_path = fs_asset_handler.build_saves_file_path(
            user=user,
            platform_fs_slug=rom.platform.fs_slug,
            rom_id=rom.id,
            emulator=location.emulator,
        )
        file_name = await reserve_version_name(
            user.id, rom.id, saves_path, location.version_name(slot)
        )
        check_filename_length(file_name)
        await fs_asset_handler.write_file(
            file=download.content, path=saves_path, filename=file_name
        )
        save = db_save_handler.add_save(
            Save(
                rom_id=rom.id,
                user_id=user.id,
                file_name=file_name,
                file_path=saves_path,
                file_size_bytes=download.size,
                content_hash=download.content_hash,
                emulator=location.emulator,
                slot=slot,
                origin_device_id=self.device.id,
            )
        )
        log.info(
            f"Push-pull: pulled {hl(slot)} for {hl(str(rom.name))} "
            f"from device {self.device.id}"
        )
        return save

    async def _upload(
        self, location: SaveLocation, save_path: str, slot: str, staging: str
    ) -> None:
        if location.unit == "file":
            source = await asyncio.to_thread(open, save_path, "rb")
            try:
                await self.remote.upload(staging, source)
            finally:
                source.close()
            return
        infos = _stored_members(save_path, slot, location)
        await self.remote.mkdir(staging)
        with zipfile.ZipFile(save_path) as zf:
            for info in infos:
                name = info.filename.rpartition("/")[2]
                with zf.open(info) as member:
                    await self.remote.upload(f"{staging}/{name}", member)

    async def _push(
        self, location: SaveLocation, save: Save, slot: str, expected: str | None
    ) -> bool:
        """Write a stored version over the save last seen as `expected`.

        Args:
            expected: The save's fingerprint when compared, or None when the
                device had no save in the slot.

        Returns:
            False when the version may not go to this device, or the device
            wrote the save since it was compared.
        """
        if not location.portable and save.origin_device_id != self.device.id:
            log.info(
                f"Push-pull: not pushing {hl(slot)} to device {self.device.id}, "
                "its newest version comes from another device"
            )
            return False

        path = str(fs_asset_handler.validate_path(save.full_path))
        if location.unit == "file" and save.file_size_bytes > location.max_bytes:
            raise SaveInvalid(f"{path} exceeds the save limits")
        target = location.unit_path(slot)
        staging = f"{target}{STAGING_SUFFIX}"
        retired = f"{target}{RETIRED_SUFFIX}"

        # Written beside the save and swapped in, so a dropped connection never
        # leaves the device a half-written save.
        await self._upload(location, path, slot, staging)
        # Taken before the swap, so a save the game writes after it reads as a change.
        if location.unit == "folder":
            staged = await self._list_folder(location, f"{slot}{STAGING_SUFFIX}")
        else:
            staged_file = await self.remote.stat(staging)
            staged = [staged_file] if staged_file else []
        current = await self._fingerprint_now(location, slot)
        if current != expected:
            await self._remove(location, staging)
            log.info(f"Push-pull: {hl(slot)} changed while pushing, left for next sync")
            return False
        replacing = current is not None
        if replacing:
            await self.remote.rename(target, retired)
        await self.remote.rename(staging, target)
        if replacing:
            await self._remove(location, retired)

        if save.content_hash and staged:
            await self._remember_hash(
                location, slot, _fingerprint(location, staged), save.content_hash
            )
        db_device_save_sync_handler.upsert_sync(
            device_id=self.device.id,
            save_id=save.id,
            last_sync_hash=save.content_hash,
            last_sync_server_hash=save.content_hash,
        )
        log.info(f"Push-pull: pushed {hl(slot)} to device {self.device.id}")
        return True

    async def _push_missing(self, location: SaveLocation, on_device: set[str]) -> None:
        """Push each slot the device lacks, as a new save of this location."""
        missing: list[tuple[str, Save]] = []
        for (_rom_id, slot, lineage), versions in self._versions_of(
            location.platform
        ).items():
            if slot in on_device or lineage != location.lineage(slot):
                continue
            entry = RemoteEntry(
                name=slot, is_dir=location.unit == "folder", size=0, modified=None
            )
            if not location.holds(entry):
                continue
            # As in sync negotiation, a slot the device dropped stays dropped
            # until the server has a version newer than the device's last sync.
            baseline = self._baseline(versions)
            if baseline and (
                baseline.is_untracked
                or to_utc(versions[0].updated_at) <= to_utc(baseline.last_synced_at)
            ):
                continue
            if not versions[0].missing_from_fs:
                missing.append((slot, versions[0]))
        if missing:
            self._plan(len(missing))

        for slot, head in missing:
            try:
                if await self._push(location, head, slot, expected=None):
                    self.counts.pushed += 1
            except RemoteUnreachable:
                raise
            except Exception:
                log.error(
                    f"Push-pull: failed to push {hl(slot)} to device {self.device.id}",
                    exc_info=True,
                )
                self.counts.failed += 1
            await self._advance(slot)

    async def _report_conflict(self, rom: Rom, slot: str, reason: str) -> None:
        from endpoints.sockets.sync import emit_sync_conflict

        log.warning(
            f"Push-pull: conflict for {hl(slot)} on device {self.device.id}: {reason}"
        )
        await emit_sync_conflict(
            user_id=self.device.user_id,
            device_id=self.device.id,
            session_id=self.session_id,
            file_name=slot,
            rom_id=rom.id,
            rom_name=rom.name or rom.fs_name,
            reason=reason,
        )
        self.counts.conflicts += 1


async def sync_device(device: Device, session_id: int | None = None) -> dict[str, Any]:
    """Sync one push-pull device's saves both ways.

    Args:
        session_id: The session of a sync someone asked for. A scheduled run
            has none, and skips a device that does not answer without recording one.
    """
    from endpoints.sockets.sync import (
        emit_sync_completed,
        emit_sync_error,
        emit_sync_started,
    )

    sync_session: SyncSession | None = (
        db_sync_session_handler.get_session(
            session_id=session_id, user_id=device.user_id
        )
        if session_id
        else None
    )

    async def fail(message: str, status: str) -> dict[str, Any]:
        nonlocal sync_session
        if sync_session is None:
            sync_session = db_sync_session_handler.create_session(
                device_id=device.id, user_id=device.user_id
            )
        db_sync_session_handler.fail_session(
            session_id=sync_session.id, error_message=message
        )
        await emit_sync_error(
            user_id=device.user_id,
            device_id=device.id,
            session_id=sync_session.id,
            error_message=message,
        )
        return {"device_id": device.id, "status": status, "error": message}

    try:
        target = resolve_target(device)
    except TargetInvalid as exc:
        return await fail(str(exc), "error")
    visibility = db_permission_handler.get_user_visibilities([device.user_id]).get(
        device.user_id
    )
    if visibility is None:
        return await fail("The device's owner is missing or disabled", "error")

    lock_key = f"{CACHE_PREFIX}:lock:{target.lock_key}"
    if not await async_cache.set(lock_key, "1", nx=True, ex=_LOCK_TTL_SECONDS):
        if sync_session is None:
            return {"device_id": device.id, "status": "busy"}
        return await fail("Another sync of this device is running", "busy")

    deadline = asyncio.get_running_loop().time() + DEVICE_SYNC_SECONDS
    try:
        try:
            async with asyncio.timeout_at(deadline):
                remote = await target.connect()
        except (RemoteUnreachable, TimeoutError) as exc:
            if sync_session is None:
                log.debug(f"Push-pull: device {device.id} is not reachable: {exc}")
                return {"device_id": device.id, "status": "offline"}
            return await fail(f"Could not connect: {exc}", "connection_failed")
        except Exception as exc:
            log.error(f"Push-pull: failed to connect to device {device.id}: {exc}")
            return await fail(f"Could not connect: {exc}", "connection_failed")

        try:
            if sync_session is None:
                sync_session = db_sync_session_handler.create_session(
                    device_id=device.id, user_id=device.user_id
                )
            await emit_sync_started(
                user_id=device.user_id,
                device_id=device.id,
                session_id=sync_session.id,
                sync_mode="push_pull",
            )
            async with asyncio.timeout_at(deadline):
                counts = await _PushPullSync(
                    device, remote, target.locations, sync_session.id, visibility
                ).run()
        except TimeoutError:
            log.warning(f"Push-pull: stopped the sync of device {device.id}, too slow")
            return await fail(
                f"Stopped after {DEVICE_SYNC_SECONDS // 60} minutes."
                " The next sync continues from there.",
                "failed",
            )
        except Exception as exc:
            log.error(f"Push-pull sync failed for device {device.id}", exc_info=True)
            return await fail(str(exc), "failed")
        finally:
            await remote.close()
    finally:
        await async_cache.delete(lock_key)

    db_sync_session_handler.complete_session(
        session_id=sync_session.id,
        operations_completed=counts.completed,
        operations_failed=counts.failed,
    )
    db_device_handler.update_last_seen(device_id=device.id, user_id=device.user_id)
    await emit_sync_completed(
        user_id=device.user_id,
        device_id=device.id,
        session_id=sync_session.id,
        operations_completed=counts.completed,
        operations_failed=counts.failed,
    )
    log.info(
        f"Push-pull sync for device {device.id}: {counts.pulled} pulled, "
        f"{counts.pushed} pushed, {counts.unchanged} unchanged, "
        f"{counts.conflicts} conflicts, {counts.unmatched} unmatched, "
        f"{counts.failed} failed"
    )
    return {
        "device_id": device.id,
        "status": "completed",
        "pulled": counts.pulled,
        "pushed": counts.pushed,
        "unchanged": counts.unchanged,
        "conflicts": counts.conflicts,
        "unmatched": counts.unmatched,
        "failed": counts.failed,
    }
