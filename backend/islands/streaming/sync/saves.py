"""In-game save sync.

Parallel to the state sync, but for the emulator's own in-game saves (memory
cards / NAND / battery saves). The broker ships them as a single zip archive
via GET/PUT /save-file; RomM stores each pulled archive as one Save asset with
a .zip extension so the whole card set travels as a unit. A RetroArch exit
holding one battery save is the exception, filed as the bare file instead.
"""

import asyncio
import io
import os
import posixpath
import re
import secrets
import time
import urllib.error
import zipfile
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from fastapi import HTTPException

from handler.assets.store import reserve_version_name
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_rom_handler,
    db_save_handler,
    db_state_handler,
    db_user_handler,
)
from handler.filesystem import fs_asset_handler
from handler.filesystem.assets_handler import MAX_ARCHIVE_ENTRIES
from handler.redis_handler import async_cache
from handler.scan_handler import scan_save
from handler.sync.retroarch.sync_handler import add_autosave_version, served_head
from islands.streaming.config import ResolvedContainer
from islands.streaming.containers import broker, webstation
from islands.streaming.session_store import DiscSwap, delete_if_holds
from islands.streaming.sync import archive, exit_pairing, states
from logger.logger import log
from models.assets import Save, SaveLineage, State
from models.rom import Rom
from models.user import User
from utils.filesystem import check_filename_length, fit_filename, sanitize_filename

# An exit files its archive in the background, so a claim landing behind it would
# hydrate from the archive before last. The exit leaves a marker a claim waits out.
SAVE_PULL_WAIT_SECONDS = 20.0
_SAVE_PULL_KEY_PREFIX = "romm:streaming:save-pull:"
# Backstop for a backend that dies mid-pull: a marker nobody clears would cost
# every later claim on that ROM the full wait.
SAVE_PULL_TTL_SECONDS = 10 * 60
_SAVE_PULL_POLL_SECONDS = 0.25


def _save_pull_redis_key(user_id: int, rom_id: int) -> str:
    return f"{_SAVE_PULL_KEY_PREFIX}{user_id}:{rom_id}"


class SavePullMark(NamedTuple):
    """One exit's pending pull, whose token lets only that pull clear it."""

    user_id: int
    rom_id: int
    token: str


async def mark_save_pull_pending(user_id: int, rom_id: int) -> SavePullMark:
    """Hold this user's claims on this ROM until the returned mark is cleared, a
    later mark taking over so an earlier pull finishing cannot let a claim past it."""
    token = secrets.token_hex(8)
    await async_cache.set(
        _save_pull_redis_key(user_id, rom_id), token, ex=SAVE_PULL_TTL_SECONDS
    )
    return SavePullMark(user_id, rom_id, token)


async def clear_save_pull_pending(mark: SavePullMark) -> None:
    """Drop the marker, while it is still the one `mark` set."""
    await delete_if_holds(_save_pull_redis_key(mark.user_id, mark.rom_id), mark.token)


async def wait_for_save_pull(
    user_id: int, rom_id: int, budget: float = SAVE_PULL_WAIT_SECONDS
) -> bool:
    """Wait for a pull of this user's saves for this ROM to finish filing.

    Returns:
        Whether nothing is pending any more, False once `budget` runs out, since a
        claim is interactive and must not hang on a wedged pull.
    """
    key = _save_pull_redis_key(user_id, rom_id)
    deadline = time.monotonic() + budget
    while await async_cache.exists(key):
        if time.monotonic() >= deadline:
            log.warning(
                "gave up waiting for the previous session's saves, rom_id=%d", rom_id
            )
            return False
        await asyncio.sleep(_SAVE_PULL_POLL_SECONDS)
    return True


def archive_belongs_to(name: str, game_id: str) -> bool:
    """Whether a webstation export is exactly this game's `<game_id>-<unix time>.zip`."""
    # A swapped-in game's ID is `<room ID>-g<n>`, so a prefix match would take it too.
    return re.fullmatch(rf"{re.escape(game_id)}-\d+\.zip", name) is not None


class SaveFetchError(Exception):
    """The broker failed to say whether the session's saves changed."""


def fetch_save_archive(
    container: ResolvedContainer, broker_session_id: str | None = None
) -> bytes | None:
    """GET the session's changed saves from the broker.

    Returns:
        The zip bytes, or None when nothing changed since the game launched.

    Raises:
        SaveFetchError: the broker failed to answer.
    """
    if container.is_webstation:
        # Exit already built the delta archive and left it on the container,
        # named after the game that produced it. The exact match keeps a stale
        # archive or a room's later game from being filed under this one.
        if not broker_session_id:
            return None
        listed = webstation.exports(container)
        if listed is None:
            raise SaveFetchError("export list")
        for export in listed:
            name = str(export.get("name", ""))
            if archive_belongs_to(name, broker_session_id):
                content = webstation.collect_export(container, name)
                if content is None:
                    raise SaveFetchError("export download")
                return content
        return None

    try:
        _headers, content = broker.get_binary(
            container,
            "/save-file",
            max_bytes=broker.SAVE_FILE_MAX_BYTES,
            timeout=broker.TRANSFER_TIMEOUT,
        )
    except urllib.error.HTTPError as exc:
        # The error is a response too, and this route is polled.
        exc.close()
        if exc.code == 404:
            return None
        log.warning("broker save-file GET failed, HTTP %d", exc.code)
        raise SaveFetchError("save-file GET") from exc
    except Exception as exc:
        log.warning("broker save-file GET failed, %s", exc)
        raise SaveFetchError("save-file GET") from exc
    return content


def push_save_archive(container: ResolvedContainer, content: bytes) -> bool:
    """PUT /save-file to the broker. Best-effort, logs but never raises."""
    return broker.put_binary(
        container,
        "/save-file",
        content,
        "save-file PUT",
        content_type="application/zip",
        timeout=broker.TRANSFER_TIMEOUT,
    )


class _FiledSave(NamedTuple):
    # The row holding the content: the new one, or the stored copy it matched.
    # None for an `autosave` version.
    save: Save | None
    new: bool


async def _store_save_file(
    user: User,
    rom: Rom,
    emulator: str,
    filename: str,
    content: bytes,
    *,
    autosave: bool = False,
) -> _FiledSave:
    """Store one pulled save file as a new Save asset, unless identical content
    is already stored for this ROM, so idle exits do not pile up copies.

    Args:
        autosave: file it as an `autosave` version, which keeps
            `MAX_SAVES_PER_SLOT`, skipping only a copy of the slot's newest.
    """
    saves_path = fs_asset_handler.build_saves_file_path(
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )
    await fs_asset_handler.write_file(file=content, path=saves_path, filename=filename)

    scanned_save = await scan_save(
        file_name=filename,
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )

    lineage = SaveLineage.of(emulator, filename)
    if scanned_save.content_hash:
        if autosave:
            # The save Cloud Sync serves, across the folder's aliases.
            head = served_head(user, rom, lineage)
            existing = (
                head
                if head and head.content_hash == scanned_save.content_hash
                else None
            )
        else:
            existing = db_save_handler.get_save_by_content_hash(
                user_id=user.id, rom_id=rom.id, content_hash=scanned_save.content_hash
            )
        if existing is not None:
            try:
                await fs_asset_handler.remove_file(f"{saves_path}/{filename}")
            except FileNotFoundError:
                pass
            return _FiledSave(None if autosave else existing, new=False)

    if autosave:
        await add_autosave_version(user, rom, scanned_save, emulator, lineage)
        return _FiledSave(None, new=True)
    scanned_save.rom_id = rom.id
    scanned_save.user_id = user.id
    scanned_save.emulator = emulator
    return _FiledSave(db_save_handler.add_save(save=scanned_save), new=True)


async def _store_archive(
    user: User, rom: Rom, emulator: str, content: bytes
) -> _FiledSave:
    # Timestamped, so each pull is a new row and the user keeps a history.
    ts = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
    filename = sanitize_filename(
        fit_filename(rom.fs_name_no_ext, f" [{emulator} {ts}]{BROKER_ARCHIVE_SUFFIX}")
    )
    return await _store_save_file(user, rom, emulator, filename, content)


async def store_save_asset(user: User, rom: Rom, emulator: str, content: bytes) -> bool:
    """Store a pulled save archive as a new Save asset.

    Returns:
        Whether it was new, rather than a copy of one already stored.
    """
    return (await _store_archive(user, rom, emulator, content)).new


class _ExitState(NamedTuple):
    name: str
    content: bytes
    screenshot: bytes | None
    # The broker's clock, read as UTC.
    written: datetime


class RawExit(NamedTuple):
    """A RetroArch exit archive unpacked into the files the library keeps bare."""

    core: str
    save_name: str
    save: bytes
    states: list[_ExitState]
    # RetroArch's folder name for the core; None from a broker too old to say.
    library_name: str | None = None

    @property
    def folder(self) -> str:
        """The emulator the exit's save and states are filed under."""
        return states.filed_emulator("retroarch", self.core, self.library_name)


_RAW_EXIT_KINDS = {"save", "state", "state_screenshot"}


def _fileable_state(name: str) -> bool:
    """Whether the state history takes a RetroArch state under this name: a
    slot to resume it from, and room for the capture stamp."""
    try:
        name = sanitize_filename(name)
        check_filename_length(
            states.stamped_state_filename("retroarch", name, datetime.now(timezone.utc))
        )
    except ValueError:
        return False
    return states.slot_from_state_filename("retroarch", name) is not None


def unpack_raw_exit(emulator: str, content: bytes) -> RawExit | None:
    """The one `.srm` and the states of a RetroArch exit, or None to keep the zip."""
    if emulator.lower() != "retroarch":
        return None
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        return None
    with zf:
        try:
            manifest = archive.read_manifest(zf)
        except ValueError:
            return None
        session = manifest.get("session")
        if not isinstance(session, dict):
            return None
        library_name = session.get("library_name")
        # The core is what the save is filed under when the library name
        # can't be, so it must be able to name a folder too.
        core = states.folder_name(session.get("core"))
        if core is None:
            return None
        labelled = archive.manifest_files(manifest)
        members = [
            info
            for info in zf.infolist()
            if not info.is_dir() and info.filename != archive.MANIFEST_NAME
        ]
        kinds = {
            info.filename: labelled.get(info.filename, {}).get("kind")
            for info in members
        }
        if any(
            not isinstance(kind, str) or kind not in _RAW_EXIT_KINDS
            for kind in kinds.values()
        ):
            return None
        # RetroArch's save import takes a single `.srm`.
        save_members = [info for info in members if kinds[info.filename] == "save"]
        if len(save_members) != 1 or not save_members[0].filename.lower().endswith(
            ".srm"
        ):
            return None
        if sum(info.file_size for info in members) > broker.SAVE_FILE_MAX_BYTES:
            return None

        by_name = {info.filename: info for info in members}
        exit_states = []
        # Oldest first, so the state written last heads the history.
        for info in sorted(members, key=lambda i: i.date_time):
            if kinds[info.filename] != "state":
                continue
            shot = by_name.get(f"{info.filename}.png")
            exit_states.append(
                _ExitState(
                    posixpath.basename(info.filename),
                    archive.read_member(zf, info),
                    archive.read_member(zf, shot) if shot is not None else None,
                    datetime(*info.date_time, tzinfo=timezone.utc),
                )
            )
        # Once the zip is dropped, a state the history can't file is gone.
        if not all(_fileable_state(state.name) for state in exit_states):
            return None
        return RawExit(
            core,
            posixpath.basename(save_members[0].filename),
            archive.read_member(zf, save_members[0]),
            exit_states,
            library_name if isinstance(library_name, str) else None,
        )


def _importable_raw_exit(
    container: ResolvedContainer, content: bytes
) -> RawExit | None:
    """The exit unpacked, where the save import can take it back, or None to keep it."""
    try:
        raw = unpack_raw_exit(container.emulator, content)
    except Exception:
        # An archive that won't unpack is still a save.
        log.exception("could not unpack the exit archive, keeping it whole")
        return None
    if raw is None:
        return None
    spec = webstation.import_spec(container, container.emulator, container.platform)
    return raw if spec is not None and spec.accepts("save") else None


def _capture_times(copies: list[State | None]) -> list[datetime | None]:
    """When to file each new exit state: under the next one stored, or now (None)."""
    times: list[datetime | None] = []
    ceiling: datetime | None = None
    for copy in reversed(copies):
        if copy is not None:
            ceiling = copy.created_at
            if ceiling.tzinfo is None:
                ceiling = ceiling.replace(tzinfo=timezone.utc)
        elif ceiling is not None:
            ceiling -= timedelta(seconds=1)
        times.append(ceiling if copy is None else None)
    return times[::-1]


def _capture_disc(
    written: datetime, swaps: Sequence[DiscSwap], disc_file_id: int | None
) -> int | None:
    """The disc in the tray when a state was written, None for the playlist's first."""
    # One disc all session needs no clock, so a skewed broker can't misfile it.
    if len({swap.file_id for swap in swaps}) <= 1:
        return disc_file_id
    mounted = None
    for swap in swaps:
        if swap.at > written:
            break
        mounted = swap.file_id
    return mounted


# Stands in for the version tag, so the stem leaves it room.
_VERSION_TAG_ROOM = " [0000-00-00_00-00-00-000]"


async def _store_raw_exit(
    user: User,
    rom: Rom,
    emulator: str,
    raw: RawExit,
    content: bytes,
    disc_file_id: int | None,
    disc_swaps: Sequence[DiscSwap],
) -> bool:
    """File the exit's states, and its save as a new `autosave` version in the
    core's folder, where every client reads it.

    Returns:
        Whether any of them was new.
    """
    extension = os.path.splitext(raw.save_name)[1]
    tail = f"{_VERSION_TAG_ROOM}{extension}"
    stem = fit_filename(rom.fs_name_no_ext, tail).removesuffix(tail)
    saves_path = fs_asset_handler.build_saves_file_path(
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=raw.folder,
    )
    filename = await reserve_version_name(
        user.id, rom.id, saves_path, sanitize_filename(f"{stem}{extension}")
    )
    stored = (
        await _store_save_file(user, rom, raw.folder, filename, raw.save, autosave=True)
    ).new

    lost_state = False
    # A state the session already filed (the exit's own, or one saved from
    # RomM mid-session) is in the history under a stamped name.
    checked: list[tuple[_ExitState, State | None]] = []
    for state in raw.states:
        try:
            copy = await states.stored_copy(user.id, rom.id, emulator, state.content)
        except Exception:
            log.exception("failed to check exit state %s", state.name)
            lost_state = True
            continue
        checked.append((state, copy))
    captured = _capture_times([copy for _state, copy in checked])
    for (state, copy), when in zip(checked, captured, strict=True):
        if copy is not None:
            continue
        try:
            await states.store_state_asset(
                user,
                rom,
                emulator,
                sanitize_filename(state.name),
                state.content,
                screenshot=state.screenshot,
                disc_file_id=_capture_disc(state.written, disc_swaps, disc_file_id),
                core=raw.core,
                captured_at=when,
                library_name=raw.library_name,
            )
            stored = True
        except Exception:
            log.exception("failed to store exit state %s", state.name)
            lost_state = True
    # The zip is the state's only other copy, so it stays when one didn't file.
    if lost_state:
        stored = await store_save_asset(user, rom, emulator, content) or stored
    return stored


def _own_archive(
    user_id: int, rom_id: int, emulator: str, save_id: int | None
) -> Save | None:
    """The user's archive of this ROM under `save_id`, when this emulator restores it."""
    if save_id is None:
        return None
    save = db_save_handler.get_save(user_id=user_id, id=save_id)
    if save is None or save.rom_id != rom_id or not _is_restorable(save, emulator):
        return None
    return save


def _unchanged_base(
    user_id: int,
    rom_id: int,
    emulator: str,
    base_save_id: int | None,
    base_save_hash: str | None,
) -> Save | None:
    """The archive a session restored, while it still holds what was restored."""
    base = _own_archive(user_id, rom_id, emulator, base_save_id)
    if base is None or base.content_hash != base_save_hash:
        return None
    return base


async def _over_restored_archive(
    user: User,
    rom: Rom,
    emulator: str,
    base_save_id: int | None,
    base_save_hash: str | None,
    base_without_state: bool,
    content: bytes,
) -> bytes:
    """Lay the exit delta, which holds only what changed since launch, over the restored archive."""
    if base_save_id is None:
        return content
    # The export is already gone from the container, so any failure files the delta.
    try:
        base = _unchanged_base(user.id, rom.id, emulator, base_save_id, base_save_hash)
        if base is None:
            return content
        stored = await read_restorable_archive(base)
        if stored is None:
            return content
        return await asyncio.to_thread(
            archive.overlay,
            stored[1],
            content,
            broker.SAVE_FILE_MAX_BYTES,
            MAX_ARCHIVE_ENTRIES,
            base_without_state,
        )
    except Exception:
        log.exception("could not merge the exit archive over save %s", base_save_id)
        return content


async def pull_saves_to_library(
    user_id: int,
    rom_id: int,
    container: ResolvedContainer,
    broker_session_id: str | None = None,
    *,
    settled: bool = False,
    disc_file_id: int | None = None,
    disc_swaps: Sequence[DiscSwap] = (),
    base_save_id: int | None = None,
    base_save_hash: str | None = None,
    base_without_state: bool = False,
) -> bool:
    """Background task: pull in-game saves from the broker and store them.

    Best-effort by design, a sync failure must never surface to the player,
    the save still exists inside the container.

    Args:
        settled: the emulator is done writing, so one attempt is final where the
            retries would wait out one still writing.
        disc_file_id: the disc the session swapped to, for the states it files.
        disc_swaps: the session's swaps, to file each state on its own disc.
        base_save_id: the archive the session restored. An exit filed as a
            zip is merged over it.
        base_save_hash: that archive's content hash at launch; a mismatch skips
            the merge.
        base_without_state: the launch restored that archive without its
            states, so the merge leaves them out too.
    """
    user = db_user_handler.get_user(user_id)
    rom = db_rom_handler.get_rom(rom_id)
    if user is None or rom is None:
        return False
    emulator = container.emulator

    fetch_failed = False
    for attempt in range(1 if settled else broker.PULL_ATTEMPTS):
        if attempt > 0:
            await asyncio.sleep(broker.PULL_RETRY_DELAY)
        try:
            content = await asyncio.to_thread(
                fetch_save_archive, container, broker_session_id
            )
        except SaveFetchError:
            fetch_failed = True
            continue
        fetch_failed = False
        if content is None:
            continue
        try:
            raw = await asyncio.to_thread(_importable_raw_exit, container, content)
            if raw is not None:
                stored = await _store_raw_exit(
                    user, rom, emulator, raw, content, disc_file_id, disc_swaps
                )
            else:
                filed = await _store_archive(
                    user,
                    rom,
                    emulator,
                    await _over_restored_archive(
                        user,
                        rom,
                        emulator,
                        base_save_id,
                        base_save_hash,
                        base_without_state,
                        content,
                    ),
                )
                stored = filed.new
                if filed.save is not None:
                    await exit_pairing.save_filed(broker_session_id, filed.save.id)
        except Exception:
            log.exception("failed to store pulled saves, rom=%s", rom.name)
            return False
        if stored:
            log.info("saves synced to library, rom=%s", rom.name)
        else:
            log.info("pulled saves unchanged, rom=%s", rom.name)
        return True

    if fetch_failed:
        log.warning("could not pull saves, rom_id=%d", rom_id)
        return False
    log.info("no save changes to pull, rom_id=%d", rom_id)
    # Nothing changed since launch, so the archive the session restored still holds its saves.
    if broker_session_id:
        base = _unchanged_base(user.id, rom.id, emulator, base_save_id, base_save_hash)
        if base is not None:
            await exit_pairing.save_filed(broker_session_id, base.id)
    return False


def _written_by(save: Save, emulator: str) -> bool:
    """An archive another emulator wrote lays its members out somewhere this
    one never reads."""
    return (save.emulator or "").lower() == emulator


BROKER_ARCHIVE_SUFFIX = ".saves.zip"


def _is_archive(save: Save) -> bool:
    """Whether a broker pulled this save, so it is laid out the way the broker restores."""
    # A device client's zip under the same emulator name is rooted where that
    # client keeps saves, which the broker refuses.
    return save.file_name.lower().endswith(BROKER_ARCHIVE_SUFFIX)


def keep_broker_suffix(old_name: str, new_name: str) -> str:
    """Keep a broker archive's suffix when a rename to another `.zip` drops it."""
    lowered = new_name.lower()
    if (
        not old_name.lower().endswith(BROKER_ARCHIVE_SUFFIX)
        or lowered.endswith(BROKER_ARCHIVE_SUFFIX)
        or not lowered.endswith(".zip")
    ):
        return new_name
    return new_name[: -len(".zip")] + BROKER_ARCHIVE_SUFFIX


def _is_restorable(save: Save, emulator: str) -> bool:
    """Whether the broker can put this stored save back on the container."""
    return _written_by(save, emulator) and _is_archive(save)


def _newest(saves: Iterable[Save]) -> Save | None:
    # updated_at, as the web player writes into its existing row; id breaks
    # same-second ties. A row whose file vanished can't boot.
    return max(
        (s for s in saves if not s.missing_from_fs),
        key=lambda s: (s.updated_at, s.id),
        default=None,
    )


def newest_restorable(user_id: int, rom_id: int, emulator: str) -> Save | None:
    """The user's most recent restorable archive for this emulator."""
    return _newest(
        [
            save
            for save in db_save_handler.get_saves(
                user_id=user_id, rom_ids=[rom_id], visibility=UNRESTRICTED
            )
            if _is_restorable(save, emulator)
        ]
    )


def paired_save(
    user_id: int, rom_id: int, container: ResolvedContainer, state: State
) -> Save | None:
    """The archive filed at the same exit as `state`, when this container restores it."""
    # An archive-resume container already resumes from the archive's own state,
    # and one that keeps its own newer files would ignore an older archive.
    if not container.supports_save_picker or container.resumes_from_archive:
        return None
    # Read again: the last exit's save pull may have paired it since the caller loaded it.
    current = db_state_handler.get_state_by_id(state.id)
    if current is None:
        return None
    save = _own_archive(user_id, rom_id, container.emulator, current.save_id)
    if save is None or save.missing_from_fs:
        return None
    return save


def default_save(
    user_id: int,
    rom_id: int,
    container: ResolvedContainer,
    resume_state: State | None = None,
) -> tuple[Save | None, bool]:
    """The save a launch with no pick restores, and whether it is foreign.

    Returns:
        A resumed state's paired archive, otherwise the newest, with its foreign flag.

    Raises:
        HTTPException: 503 when the broker can't say whether a newer `.srm` imports.
    """
    if resume_state is not None:
        paired = paired_save(user_id, rom_id, container, resume_state)
        if paired is not None:
            return paired, False
    stored = db_save_handler.get_saves(
        user_id=user_id, rom_ids=[rom_id], visibility=UNRESTRICTED
    )
    native = _newest([s for s in stored if _is_restorable(s, container.emulator)])
    if container.emulator.lower() != "retroarch":
        return native, False
    raw = _newest([s for s in stored if s.file_name.lower().endswith(".srm")])
    if raw is None or _newest([s for s in (raw, native) if s]) is not raw:
        return native, False
    spec = webstation.require_import_spec(
        container, container.emulator, container.platform
    )
    if spec is None or not spec.accepts("save"):
        return native, False
    return raw, True


def resolve_save_archive(
    user_id: int, rom: Rom, container: ResolvedContainer, save_id: int
) -> tuple[Save, bool]:
    """Validate a launch-screen save pick and return (save, is_foreign).

    Raises 404 for a save that is not the claiming user's own on this ROM,
    400 for one neither restorable here nor accepted as an import, and 503
    when the broker couldn't be asked whether it imports one.
    """
    save = db_save_handler.get_save(user_id=user_id, id=save_id)
    # Same 404 for another user's save and another ROM's, so neither leaks.
    if save is None or save.rom_id != rom.id:
        raise HTTPException(status_code=404, detail="Save not found")

    if not container.supports_save_picker:
        raise HTTPException(
            status_code=400,
            detail="This emulator always restores the newest save",
        )
    if _is_restorable(save, container.emulator):
        return save, False

    spec = webstation.require_import_spec(
        container, container.emulator, container.platform
    )
    if spec is not None and spec.accepts("save"):
        return save, True

    if not _is_archive(save):
        raise HTTPException(
            status_code=400,
            detail="Save is not a restorable archive",
        )
    raise HTTPException(
        status_code=400,
        detail="Save was made by a different emulator",
    )


async def read_restorable_archive(save: Save) -> tuple[str, bytes] | None:
    """The archive's (file name, content), or None when it is gone off disk."""
    try:
        content = await fs_asset_handler.read_file(f"{save.file_path}/{save.file_name}")
    except FileNotFoundError:
        log.warning("stored save missing on disk, %s", save.file_name)
        return None
    return save.file_name, content


async def hydrate_saves_to_broker(
    user_id: int, rom_id: int, container: ResolvedContainer
) -> bool:
    """Push the user's newest stored save archive down to the freshly claimed
    container BEFORE the game launches. Games read saves at boot, so this must
    happen synchronously ahead of the launch (unlike states, read lazily).
    """
    rom = db_rom_handler.get_rom(rom_id)
    if db_user_handler.get_user(user_id) is None or rom is None:
        return False

    newest = newest_restorable(user_id, rom_id, container.emulator)
    if newest is None:
        return False
    stored = await read_restorable_archive(newest)
    if stored is None:
        return False
    file_name, content = stored

    ok = await asyncio.to_thread(push_save_archive, container, content)
    if ok:
        log.info("hydrated saves to container, rom=%s file=%s", rom.name, file_name)
    return ok


def restorable_for(
    user_id: int, rom_id: int, container: ResolvedContainer, save: Save | None
) -> Save | None:
    """The archive `hydrate_saves_to_webstation` restores: the player's pick, or else the newest."""
    return save or newest_restorable(user_id, rom_id, container.emulator)


def restored_ref(save: Save | None, path: str | None) -> tuple[int | None, str | None]:
    """The id and content hash of `save` when its upload to `path` went through."""
    if save is None or not path:
        return None, None
    return save.id, save.content_hash


async def hydrate_saves_to_webstation(
    rom_id: int, container: ResolvedContainer, save: Save | None
) -> str | None:
    """Upload `save`, from `restorable_for`, and return its container path.

    The webstation broker restores as part of activate, so hydration only gets
    the bytes into place.
    """
    if save is None:
        return None
    stored = await read_restorable_archive(save)
    if stored is None:
        return None
    file_name, content = stored

    path = await asyncio.to_thread(
        webstation.upload_archive, container, f"rom-{rom_id}.zip", content
    )
    if path:
        log.info("uploaded saves to container, file=%s path=%s", file_name, path)
    return path
