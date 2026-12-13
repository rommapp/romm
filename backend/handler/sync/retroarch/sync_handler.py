"""Maps RetroArch Cloud Sync's ``<root>/<core>/<file>`` namespace onto RomM's
per-ROM asset storage, and back again for the ``manifest.server`` it diffs."""

from __future__ import annotations

import asyncio
import os
import re
from collections import defaultdict
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Hashable,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Literal, NamedTuple

from fastapi import UploadFile

from config import MAX_SAVES_PER_SLOT
from handler.assets.store import prune_save_slot, reserve_version_name
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_rom_handler,
    db_save_handler,
    db_screenshot_handler,
    db_state_handler,
)
from handler.filesystem import fs_asset_handler, fs_retroarch_sync_handler
from handler.filesystem.assets_handler import hash_save_content
from handler.redis_handler import async_cache
from handler.scan_handler import scan_save
from handler.sync.retroarch import psp
from handler.sync.retroarch.emulator_names import (
    core_platforms,
    retroarch_aliases,
    to_retroarch_dir_name,
    to_romm_emulator,
)
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.legacy.bridge import hold_legacy_upload
from islands.snapshots.legacy.slots import may_load
from logger.logger import log
from models.assets import (
    AUTOSAVE_SLOT,
    EMULATOR_MAX_LENGTH,
    Save,
    SaveLineage,
    Screenshot,
    State,
)
from models.rom import Rom
from models.user import User
from utils.filesystem import check_filename_length
from utils.uploads import apply_datetime_tag, strip_datetime_tag

AssetKind = Literal["saves", "states"]

MANIFEST_FILE_NAME = "manifest.server"

ASSET_ROOTS: tuple[AssetKind, ...] = ("saves", "states")

# RetroArch's config/thumbnails/system sync categories belong to no ROM, so
# they're kept as opaque per-user blobs.
BLOB_CATEGORIES = ("config", "thumbnails", "system")

# `<game>.state`, `<game>.state3`, `<game>.state.auto`: the auto suffix makes
# this a two-segment extension, which splitext alone gets wrong.
STATE_SUFFIX_PATTERN = re.compile(r"\.state\d*(?:\.auto)?$", re.IGNORECASE)

# Rehashing every asset on each manifest fetch would read gigabytes. Keys carry
# size and mtime, so a changed file misses the cache instead of going stale.
HASH_CACHE_TTL_SECONDS = 60 * 60 * 24
HASH_CONCURRENCY = 8


@dataclass(frozen=True)
class RetroArchSyncPath:
    """A parsed client-side path, e.g. ``saves/Snes9x/Super Mario World.srm``."""

    kind: AssetKind
    emulator: str | None
    file_name: str

    @property
    def is_state_screenshot(self) -> bool:
        return self.kind == "states" and is_state_screenshot_path(self.file_name)


def split_segments(path: str) -> list[str] | None:
    """A client path's non-empty segments, or None if any is `.`, `..` or holds a NUL."""
    segments = [segment for segment in path.strip("/").split("/") if segment]
    if any(
        segment in (os.curdir, os.pardir) or "\x00" in segment for segment in segments
    ):
        return None
    return segments


def emulator_from_dir_name(dir_name: str) -> str | None:
    """RomM's `emulator` for a core folder name, or None if too long to store."""
    emulator = to_romm_emulator(dir_name)
    return emulator if len(emulator) <= EMULATOR_MAX_LENGTH else None


def parse_retroarch_sync_path(path: str) -> RetroArchSyncPath | None:
    """Parse a ``<root>/[<core>/]<file>`` client path, or None if unsupported."""
    segments = split_segments(path)
    if segments is None or not 2 <= len(segments) <= 3:
        return None

    if segments[0] not in ASSET_ROOTS:
        return None
    kind = segments[0]

    emulator = None
    if len(segments) == 3:
        emulator = emulator_from_dir_name(segments[1])
        if emulator is None:
            return None

    return RetroArchSyncPath(kind=kind, emulator=emulator, file_name=segments[-1])


# RetroArch stamps a backup with the client's local `%y%m%d-%H%M%S`.
_BACKUP_PATH = re.compile(r"deleted/(.+)-([0-9]{6}-[0-9]{6})")


@dataclass(frozen=True)
class RetroArchBackupPath:
    """A timestamped client backup, e.g. ``deleted/config/retroarch.cfg-261118-120000``."""

    source: str
    stamp: str


def parse_backup_path(path: str) -> RetroArchBackupPath | None:
    """A backup of a save, state or blob path, or None if it isn't one."""
    match = _BACKUP_PATH.fullmatch(path)
    if not match or "\\" in path:
        return None
    source = match[1]
    segments = split_segments(source)
    if not segments or source != "/".join(segments):
        return None
    if parse_retroarch_sync_path(source) or parse_retroarch_sync_blob_path(source):
        return RetroArchBackupPath(source, match[2])
    return None


def is_state_screenshot_path(file_name: str) -> bool:
    """Whether a `states/...` file is the `<state file name>.png` RetroArch syncs."""
    return file_name.lower().endswith(".png")


def state_name_of_screenshot(file_name: str) -> str:
    """The state file name a `<state file name>.png` screenshot belongs to."""
    return file_name[: -len(".png")]


def game_name_from_file_name(kind: AssetKind, file_name: str) -> str:
    """The ROM file name (minus extension) an asset file belongs to."""
    if kind == "states":
        base = (
            state_name_of_screenshot(file_name)
            if is_state_screenshot_path(file_name)
            else file_name
        )
        stripped = STATE_SUFFIX_PATTERN.sub("", base)
        if stripped != base:
            return stripped
        return os.path.splitext(base)[0]

    return os.path.splitext(file_name)[0]


def state_slot_suffix(file_name: str) -> str:
    """The RetroArch load slot (``state``, ``state1``, ``state.auto``) a state name ends in."""
    match = STATE_SUFFIX_PATTERN.search(file_name)
    if match:
        return match.group(0)[1:].lower()
    return os.path.splitext(file_name)[1][1:].lower()


def retroarch_folder(emulator: str | None) -> str | None:
    """The core folder an `emulator` syncs through, which its aliases share."""
    return to_retroarch_dir_name(emulator) if emulator else None


def recency_key(asset: Save | State) -> tuple[datetime, int]:
    """Recency order, with `id` breaking ties on a shared timestamp."""
    return (asset.updated_at, asset.id)


def on_disk_recency_key(asset: Save | State) -> tuple[bool, datetime, int]:
    """Recency order that ranks a file on disk above any missing one."""
    return (not asset.missing_from_fs, *recency_key(asset))


def newest_per_key[A: (Save, State), K: Hashable](
    assets: Iterable[A],
    key: Callable[[A], K],
    rank: Callable[[A], tuple[object, ...]] = recency_key,
) -> dict[K, A]:
    """The highest ranked of the assets sharing each ``key``, by key."""
    latest: dict[K, A] = {}
    for asset in assets:
        current = latest.get(asset_key := key(asset))
        if current is None or rank(asset) > rank(current):
            latest[asset_key] = asset
    return latest


StateSlotKey = tuple[int, str | None, str | None, str]
# (rom id, casefolded game name) pairs whose name is one of that ROM's files.
DiscNames = frozenset[tuple[int, str]]


def state_game_name(file_name: str) -> str:
    """The game name a stored or requested state file name carries."""
    return game_name_from_file_name("states", strip_datetime_tag(file_name))


def disc_names(roms_and_names: Iterable[tuple[Rom, str]]) -> DiscNames:
    """The game names that name one of their ROM's files rather than the ROM itself."""
    names = {name for rom, name in roms_and_names if not is_rom_name(rom, name)}
    if not names:
        return frozenset()
    return frozenset(
        (rom.id, os.path.splitext(file_name)[0].casefold())
        for file_name, rom in db_rom_handler.get_roms_by_file_name_prefixes(
            f"{name}." for name in names
        )
    )


def _slot_key(
    rom_id: int, emulator: str | None, file_name: str, discs: DiscNames
) -> StateSlotKey:
    # A state named after a disc keeps a slot of its own, as RetroArch names
    # each disc's states apart; any other name shares the ROM's slot.
    folded = state_game_name(file_name).casefold()
    return (
        rom_id,
        retroarch_folder(emulator),
        folded if (rom_id, folded) in discs else None,
        state_slot_suffix(file_name),
    )


def _state_slot_key(state: State, discs: DiscNames = frozenset()) -> StateSlotKey:
    return _slot_key(state.attached_rom_id, state.emulator, state.file_name, discs)


def group_states_by_slot(
    states: Iterable[State], discs: DiscNames = frozenset()
) -> dict[StateSlotKey, State]:
    """The newest state in each (rom, core folder, disc, slot) bucket, preferring one on disk."""
    return newest_per_key(
        states, partial(_state_slot_key, discs=discs), rank=on_disk_recency_key
    )


def canonical_state_file_name(rom: Rom, slot_suffix: str) -> str:
    """The name RetroArch gives this slot, which the manifest advertises."""
    return f"{rom.fs_name_no_ext}.{slot_suffix}"


def states_in_slot(
    user: User, rom: Rom, emulator: str | None, requested_file_name: str
) -> list[State]:
    """Every state, under any alias, in the slot a requested name points at."""
    states = db_state_handler.get_states(
        user_id=user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
    )
    discs = disc_names(
        (rom, state_game_name(name))
        for name in [requested_file_name, *(state.file_name for state in states)]
    )
    key = _slot_key(rom.id, emulator, requested_file_name, discs)
    return [state for state in states if _state_slot_key(state, discs) == key]


class SlotStates(NamedTuple):
    """A slot's states: a stream capture is served while newest, but Cloud Sync
    never writes over or deletes one, as it belongs to the stream's history."""

    # What the slot serves, ranked on disk first.
    served: State | None
    # The non-captures, which a client upload or delete acts on.
    own: list[State]

    @property
    def served_capture(self) -> State | None:
        return self.served if self.served and self.served.is_stream_capture else None

    @property
    def own_head(self) -> State | None:
        """The state an upload writes over."""
        return max(self.own, key=recency_key, default=None)


def slot_states(
    user: User, rom: Rom, emulator: str | None, requested_file_name: str
) -> SlotStates:
    """The states in the slot a canonical name points at, under any alias."""
    in_slot = states_in_slot(user, rom, emulator, requested_file_name)
    return SlotStates(
        max(in_slot, key=on_disk_recency_key, default=None),
        [s for s in in_slot if not s.is_stream_capture],
    )


class StateUploadTarget(NamedTuple):
    """Where a state upload is written, and the row it rewrites."""

    slot: SlotStates
    existing: State | None
    file_path: str
    file_name: str
    emulator: str | None


def state_upload_target(
    user: User, rom: Rom, parsed: RetroArchSyncPath
) -> StateUploadTarget:
    """Writes over the slot's own newest state under its name and emulator, which
    keeps its row pointing at the fresh bytes, unless a sync channel holds it."""
    slot = slot_states(user, rom, parsed.emulator, parsed.file_name)
    matched = slot.own_head
    held = matched is not None and db_snapshot_handler.is_asset_frozen(matched)
    existing = None if held else matched
    file_name = existing.file_name if existing else parsed.file_name
    emulator = existing.emulator if existing else parsed.emulator
    file_path = build_asset_file_path(user, rom, parsed.kind, emulator)
    if (
        held
        and matched
        and (matched.file_path, matched.file_name)
        == (
            file_path,
            file_name,
        )
    ):
        file_name = apply_datetime_tag(parsed.file_name)
    return StateUploadTarget(slot, existing, file_path, file_name, emulator)


def resolve_state_by_slot(
    user: User, rom: Rom, emulator: str | None, requested_file_name: str
) -> State | None:
    """The state the slot a canonical name points at serves, whatever its name."""
    return slot_states(user, rom, emulator, requested_file_name).served


class CaptureCheck(NamedTuple):
    """A state upload checked against the capture its slot serves."""

    # The upload's hash when it had to be read, for the scan to skip a re-read.
    content_hash: str | None
    # The client sent back the capture it was served, which adds nothing.
    is_copy: bool


async def check_against_capture(slot: SlotStates, body: UploadFile) -> CaptureCheck:
    """Hash the upload when the slot serves a capture on disk it could be a copy of."""
    capture = slot.served_capture
    if not (capture and capture.content_hash and not capture.missing_from_fs):
        return CaptureCheck(None, False)
    content_hash = await asyncio.to_thread(hash_save_content, body.file)
    return CaptureCheck(content_hash, content_hash == capture.content_hash)


# RetroArch's save RAM, the one save file that goes through slots. Companions
# such as `.rtc` stay single unslotted files, since a slot holds one save.
SLOTTED_SAVE_EXTENSION = "srm"


def save_lineage(rom: Rom, emulator: str | None, file_name: str) -> SaveLineage | None:
    """The `autosave` lineage a RetroArch save path maps to, or None for an unslotted file."""
    # A lineage holds one save per ROM and core, so saves named after the ROM's
    # files (one per disc) stay unslotted to keep each under its own path.
    if not is_rom_name(rom, game_name_from_file_name("saves", file_name)):
        return None
    lineage = SaveLineage.of(emulator, file_name)
    return lineage if lineage.file_extension == SLOTTED_SAVE_EXTENSION else None


def advertised_save_name(save: Save) -> str:
    """A version's name without its tag when that still names its ROM, else RetroArch's name for it."""
    name = strip_datetime_tag(save.file_name)
    rom = save.attached_rom
    if is_rom_name(rom, game_name_from_file_name("saves", name)):
        return name
    return f"{rom.fs_name_no_ext}{os.path.splitext(name)[1]}"


def _unslotted_saves_at(
    user: User, rom: Rom, emulator: str | None, file_name: str
) -> list[Save]:
    """The unslotted saves at a RetroArch path, under any of ``emulator``'s aliases."""
    saves = db_save_handler.get_saves_at_paths(
        user_id=user.id,
        rom_id=rom.id,
        file_paths=[
            build_asset_file_path(user, rom, "saves", alias)
            for alias in retroarch_aliases(emulator)
        ],
        file_name=file_name,
    )
    return [save for save in saves if save.slot is None]


def _unslotted_save_at(
    user: User, rom: Rom, emulator: str | None, file_name: str
) -> Save | None:
    # Prefers a file on disk, which is the one the manifest lists.
    return max(
        _unslotted_saves_at(user, rom, emulator, file_name),
        key=on_disk_recency_key,
        default=None,
    )


def alias_lineages(lineage: SaveLineage) -> list[SaveLineage]:
    """``lineage`` under each of its emulator's aliases."""
    return [
        lineage._replace(emulator=alias)
        for alias in retroarch_aliases(lineage.emulator)
    ]


def lineage_head(user: User, rom: Rom, lineage: SaveLineage) -> Save | None:
    """The newest `autosave` version across ``lineage``'s aliases."""
    return db_save_handler.get_lineage_head(
        user_id=user.id,
        rom_id=rom.id,
        slot=AUTOSAVE_SLOT,
        lineages=alias_lineages(lineage),
    )


def _channel_currents(user: User, rom_ids: Collection[int]) -> dict[int, Save]:
    """The native current save of each ROM's non-hardcore `autosave` channel, by ROM id."""
    # The bridge keeps RetroArch uploads out of a hardcore channel, so serving its current would undo them.
    heads = db_snapshot_handler.slot_heads(
        user.id,
        {(rom_id, AUTOSAVE_SLOT) for rom_id in rom_ids},
        include_hardcore=False,
    )
    return {rom_id: head.save for (rom_id, _slot), head in heads.items()}


def _served_version(head: Save, current: Save | None) -> Save:
    """The channel's current when the core `head` was written by may load it, else `head`."""
    if current is None or current.missing_from_fs:
        return head
    aliases = retroarch_aliases(head.emulator)
    return current if may_load(current, aliases, aliases) else head


def served_head(user: User, rom: Rom, lineage: SaveLineage) -> Save | None:
    """The save RetroArch reads for ``lineage``: its channel's current or newest version."""
    head = lineage_head(user, rom, lineage)
    if head is None:
        return None
    return _served_version(head, _channel_currents(user, [rom.id]).get(rom.id))


async def add_autosave_version(
    user: User, rom: Rom, save: Save, emulator: str | None, lineage: SaveLineage
) -> None:
    """Record `save` as `lineage`'s newest `autosave` version and its channel's
    next snapshot, keeping `MAX_SAVES_PER_SLOT`."""
    save.rom_id = rom.id
    save.user_id = user.id
    save.emulator = emulator
    save.slot = AUTOSAVE_SLOT
    db_save = await asyncio.to_thread(db_save_handler.add_save, save=save)
    await hold_legacy_upload(db_save, user, rom, None)
    # After the bridge, so a version it just made a snapshot hold is never pruned.
    if MAX_SAVES_PER_SLOT:
        await prune_save_slot(
            user.id, rom.id, AUTOSAVE_SLOT, MAX_SAVES_PER_SLOT, lineage=lineage
        )


def resolve_save(
    user: User, rom: Rom, emulator: str | None, requested_file_name: str
) -> Save | None:
    """The save a RetroArch path serves: its channel's current or newest `autosave`
    version, or else the unslotted save there."""
    lineage = save_lineage(rom, emulator, requested_file_name)
    head = served_head(user, rom, lineage) if lineage else None
    return head or _unslotted_save_at(user, rom, emulator, requested_file_name)


def saves_at_path(
    user: User, rom: Rom, emulator: str | None, requested_file_name: str
) -> list[Save]:
    """Every save a RetroArch path covers, so deleting it leaves nothing to resurface."""
    lineage = save_lineage(rom, emulator, requested_file_name)
    if not lineage:
        return _unslotted_saves_at(user, rom, emulator, requested_file_name)

    folded = requested_file_name.casefold()
    return [
        save
        for save in db_save_handler.get_saves(
            user_id=user.id,
            rom_ids=[rom.id],
            slot=AUTOSAVE_SLOT,
            with_unslotted=True,
            lineages=alias_lineages(lineage),
            visibility=UNRESTRICTED,
        )
        # The manifest hides unslotted ones behind the head, so whatever their
        # case they would resurface once the versions go.
        if save.slot is not None or save.file_name.casefold() == folded
    ]


SaveUpload = Literal["created", "updated", "unchanged"]


class SaveHeld(Exception):
    """The upload would rewrite a save a sync channel holds."""


async def store_save(
    user: User,
    rom: Rom,
    emulator: str | None,
    requested_file_name: str,
    body: UploadFile,
) -> SaveUpload:
    """File an upload as a new `autosave` version, or over the unslotted file it names.

    Raises:
        ValueError: The timestamped version name is too long.
        SaveHeld: The unslotted file it names belongs to a sync channel.
    """
    lineage = save_lineage(rom, emulator, requested_file_name)
    if not lineage:
        return await _store_unslotted_save(
            user, rom, emulator, requested_file_name, body
        )

    served = await asyncio.to_thread(served_head, user, rom, lineage)
    # A re-sent file adds no version, so it can't push real history past the cap.
    content_hash = await asyncio.to_thread(hash_save_content, body.file)
    if served and content_hash and content_hash == served.content_hash:
        return "unchanged"

    asset_path = build_asset_file_path(user, rom, "saves", emulator)
    version_name = await reserve_version_name(
        user.id, rom.id, asset_path, requested_file_name
    )
    check_filename_length(version_name)
    await fs_asset_handler.write_file(file=body, path=asset_path, filename=version_name)
    scanned = await scan_save(
        file_name=version_name,
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )
    await add_autosave_version(user, rom, scanned, emulator, lineage)
    return "created"


class SaveUploadTarget(NamedTuple):
    """Where an unslotted save upload is written, and the row it rewrites."""

    existing: Save | None
    file_path: str
    file_name: str
    emulator: str | None


def unslotted_upload_target(
    user: User, rom: Rom, emulator: str | None, file_name: str
) -> SaveUploadTarget:
    existing = _unslotted_save_at(user, rom, emulator, file_name)
    # Written where the existing row points, so it keeps tracking the bytes even
    # when the lookup matched it under a different case.
    if existing:
        emulator = existing.emulator
        file_name = existing.file_name
    file_path = build_asset_file_path(user, rom, "saves", emulator)
    return SaveUploadTarget(existing, file_path, file_name, emulator)


async def _store_unslotted_save(
    user: User,
    rom: Rom,
    emulator: str | None,
    file_name: str,
    body: UploadFile,
) -> SaveUpload:
    existing, asset_path, file_name, emulator = await asyncio.to_thread(
        unslotted_upload_target, user, rom, emulator, file_name
    )
    replaced_hash = None
    if existing:
        if await asyncio.to_thread(db_snapshot_handler.is_asset_frozen, existing):
            raise SaveHeld(existing.file_name)
        replaced_hash = await fs_asset_handler.unrecorded_hash(existing)
    await fs_asset_handler.write_file(file=body, path=asset_path, filename=file_name)
    scanned = await scan_save(
        file_name=file_name,
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )
    if existing:
        await asyncio.to_thread(
            db_save_handler.update_save,
            existing.id,
            {
                "file_size_bytes": scanned.file_size_bytes,
                "content_hash": scanned.content_hash,
                "missing_from_fs": False,
            },
            replaced_hash=replaced_hash,
        )
        return "updated"

    scanned.rom_id = rom.id
    scanned.user_id = user.id
    scanned.emulator = emulator
    await asyncio.to_thread(db_save_handler.add_save, save=scanned)
    return "created"


def state_screenshot_dir(user: User, rom: Rom, emulator: str | None) -> str:
    """Per core, so same-named states under two cores keep separate screenshots."""
    return fs_asset_handler.build_screenshots_file_path(
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )


def _match_state_screenshot(
    user: User, state: State, screenshots: Iterable[Screenshot]
) -> Screenshot | None:
    own_dir = state_screenshot_dir(user, state.attached_rom, state.emulator)
    rom_dir = state_screenshot_dir(user, state.attached_rom, None)
    candidates = [
        s
        for s in screenshots
        if s.file_path == own_dir or not s.file_path.startswith(f"{rom_dir}/")
    ]
    exact_name = f"{state.file_name}.png"
    exact = [s for s in candidates if s.file_name == exact_name]
    if exact:
        return min(exact, key=lambda s: (s.file_path != own_dir, -s.id))

    # `State.screenshot` matches on the name stem, which a RetroArch slot name
    # (`<rom>.state1`) shares with every other slot's and gallery shot.
    if state.file_name_no_ext == state.attached_rom.fs_name_no_ext:
        return None

    names = {state.file_name, state.file_name_no_ext}
    stem_matches = [
        s for s in candidates if s.file_name in names or s.file_name_no_ext in names
    ]
    if not stem_matches:
        return None
    best = min(
        stem_matches, key=lambda s: (s.file_name_no_ext != state.file_name, -s.id)
    )
    return None if best.is_gallery else best


def state_screenshots(user: User, states: Collection[State]) -> dict[int, Screenshot]:
    """The screenshot synced alongside each of these states, by state id."""
    if not states:
        return {}

    by_rom: defaultdict[int, list[Screenshot]] = defaultdict(list)
    for screenshot in db_screenshot_handler.get_screenshots(
        user_id=user.id, rom_ids={state.attached_rom_id for state in states}
    ):
        by_rom[screenshot.rom_id].append(screenshot)

    matches = {
        state.id: _match_state_screenshot(user, state, by_rom[state.attached_rom_id])
        for state in states
    }
    return {state_id: shot for state_id, shot in matches.items() if shot}


def _state_screenshot(user: User, state: State | None) -> Screenshot | None:
    return state_screenshots(user, [state]).get(state.id) if state else None


def slot_screenshot(
    user: User, rom: Rom, emulator: str | None, requested_file_name: str
) -> tuple[State | None, Screenshot | None]:
    """The state a ``<slot>.png`` name resolves to, and that state's screenshot."""
    state = resolve_state_by_slot(
        user, rom, emulator, state_name_of_screenshot(requested_file_name)
    )
    return state, _state_screenshot(user, state)


def resolve_state_screenshot_by_slot(
    user: User, rom: Rom, emulator: str | None, requested_file_name: str
) -> Screenshot | None:
    """The screenshot of the state a ``<slot>.png`` name resolves to."""
    return slot_screenshot(user, rom, emulator, requested_file_name)[1]


class ScreenshotUpload(NamedTuple):
    """Where a ``<slot>.png`` upload goes."""

    file_name: str
    emulator: str | None
    # The screenshot of the capture the slot serves, which a re-sent copy of
    # leaves alone.
    served: Screenshot | None


def screenshot_upload_target(
    user: User, rom: Rom, emulator: str | None, requested_file_name: str
) -> ScreenshotUpload:
    """Files a ``<slot>.png`` with the state the slot's next state upload writes
    to, so a screenshot sent ahead of its state lands with it."""
    slot = slot_states(
        user, rom, emulator, state_name_of_screenshot(requested_file_name)
    )
    capture = slot.served_capture
    head = slot.own_head if capture else slot.served
    served = _state_screenshot(user, capture)
    if head is None:
        return ScreenshotUpload(requested_file_name, emulator, served)
    return ScreenshotUpload(f"{head.file_name}.png", head.emulator, served)


async def screenshot_sent_back(served: Screenshot, body: UploadFile) -> bool:
    """Whether the upload is a copy of the served capture's screenshot on disk."""
    if served.missing_from_fs:
        return False
    body_hash, stored_hash = await asyncio.gather(
        asyncio.to_thread(hash_save_content, body.file),
        fs_asset_handler.compute_content_hash(served.full_path),
    )
    return body_hash is not None and body_hash == stored_hash


def build_retroarch_sync_path(
    kind: AssetKind, emulator: str | None, file_name: str
) -> str:
    folder = retroarch_folder(emulator)
    return f"{kind}/{folder}/{file_name}" if folder else f"{kind}/{file_name}"


def build_asset_file_path(
    user: User, rom: Rom, kind: AssetKind, emulator: str | None
) -> str:
    build_path = (
        fs_asset_handler.build_saves_file_path
        if kind == "saves"
        else fs_asset_handler.build_states_file_path
    )
    return build_path(
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )


def parse_retroarch_sync_blob_path(path: str) -> str | None:
    """A blob-category client path as ``category/...``, or None if it isn't one."""
    segments = split_segments(path)
    if segments is None or len(segments) < 2:
        return None

    if segments[0] not in BLOB_CATEGORIES:
        return None

    return "/".join(segments)


def user_blob_path(user: User, blob_path: str) -> str:
    """Where a parsed blob path lives under the assets root, namespaced by user."""
    return f"{fs_asset_handler.user_folder_path(user)}/retroarch/{blob_path}"


def user_backup_path(user: User, rom: Rom | None, backup: RetroArchBackupPath) -> str:
    """Where `user`'s backup is stored, namespaced by the ROM its source belongs to."""
    namespace = f"roms/{rom.id}" if rom else "blobs"
    return user_blob_path(user, f"backups/{namespace}/{backup.source}/{backup.stamp}")


async def publish_backup(
    user: User,
    rom: Rom | None,
    backup: RetroArchBackupPath,
    source: Path,
    *,
    overwrite: bool,
) -> bool | None:
    """Store `source` as `backup`, keeping `MAX_SAVES_PER_SLOT` per source.

    Returns:
        Whether an existing backup was replaced, or None if `source` is gone.

    Raises:
        FileExistsError: The backup exists and `overwrite` is false.
    """
    return await fs_retroarch_sync_handler.publish_backup(
        source,
        user_backup_path(user, rom, backup),
        overwrite=overwrite,
        keep=MAX_SAVES_PER_SLOT,
    )


def upload_target_path(user: User, rom: Rom, parsed: RetroArchSyncPath) -> str | None:
    """The stored file an upload to `parsed` writes over, or None if it adds a version."""
    if parsed.is_state_screenshot:
        screenshot = screenshot_upload_target(
            user, rom, parsed.emulator, parsed.file_name
        )
        return os.path.join(
            state_screenshot_dir(user, rom, screenshot.emulator), screenshot.file_name
        )
    if parsed.kind == "states":
        state = state_upload_target(user, rom, parsed)
        return os.path.join(state.file_path, state.file_name)
    if save_lineage(rom, parsed.emulator, parsed.file_name):
        return None
    save = unslotted_upload_target(user, rom, parsed.emulator, parsed.file_name)
    return os.path.join(save.file_path, save.file_name)


def _decoded(value: str | bytes | None) -> str | None:
    if isinstance(value, bytes):
        return value.decode()
    return value or None


async def cached_hashes(
    jobs: Sequence[tuple[str, Callable[[], Awaitable[str | None]]]],
) -> list[str | None]:
    """Each `(cache key, compute)` job's hash, read in one MGET with misses written back in one pipeline."""
    if not jobs:
        return []

    digests = [
        _decoded(value) for value in await async_cache.mget([k for k, _ in jobs])
    ]
    misses = [i for i, digest in enumerate(digests) if digest is None]
    semaphore = asyncio.Semaphore(HASH_CONCURRENCY)

    async def compute(index: int) -> str | None:
        async with semaphore:
            return await jobs[index][1]()

    computed = await asyncio.gather(*(compute(i) for i in misses))
    fresh = {i: digest for i, digest in zip(misses, computed, strict=True) if digest}
    if fresh:
        async with async_cache.pipeline() as pipe:
            for i, digest in fresh.items():
                await pipe.set(jobs[i][0], digest, ex=HASH_CACHE_TTL_SECONDS)
            await pipe.execute()
        for i, digest in fresh.items():
            digests[i] = digest

    return digests


async def _blob_md5(disk_path: str) -> str | None:
    try:
        return await fs_retroarch_sync_handler.compute_file_md5(disk_path)
    except (ValueError, OSError):
        return None


async def build_blob_manifest_entries(user: User) -> list[dict[str, str]]:
    blob_paths: list[str] = []
    jobs: list[tuple[str, Callable[[], Awaitable[str | None]]]] = []
    for category in BLOB_CATEGORIES:
        prefix = user_blob_path(user, category)
        for blob in await fs_retroarch_sync_handler.list_blob_files(prefix):
            blob_path = f"{category}/{blob.relative_path}"
            blob_paths.append(blob_path)
            jobs.append(
                (
                    f"romm:retroarch_sync:blob_md5:{user.id}:{blob_path}:{blob.size}:{blob.mtime}",
                    partial(_blob_md5, f"{prefix}/{blob.relative_path}"),
                )
            )

    digests = await cached_hashes(jobs)
    return [
        {"path": blob_path, "hash": digest}
        for blob_path, digest in zip(blob_paths, digests, strict=True)
        if digest
    ]


def _match_names(
    names: Collection[str],
    candidates: Iterable[tuple[str, Rom]],
    platforms: Collection[str],
) -> dict[str, Rom]:
    """Each name's ROM: one on `platforms` first, then the client's exact spelling, then the first offered."""
    names_by_folded: defaultdict[str, list[str]] = defaultdict(list)
    for name in names:
        names_by_folded[name.casefold()].append(name)

    best: dict[str, tuple[tuple[bool, bool], Rom]] = {}
    for candidate_name, rom in candidates:
        for name in names_by_folded.get(candidate_name.casefold(), ()):
            rank = (rom.platform_slug not in platforms, candidate_name != name)
            if name not in best or rank < best[name][0]:
                best[name] = (rank, rom)
    return {name: rom for name, (_, rom) in best.items()}


def resolve_roms(
    names_by_platforms: Mapping[frozenset[str], Collection[str]],
    can_see: Callable[[Rom], bool],
    *,
    by_file_name: bool = False,
) -> dict[frozenset[str], dict[str, Rom]]:
    """The ROM each game name belongs to, one on its core's platforms first, then the first visible one by id.

    Args:
        names_by_platforms: Game names keyed by what the client's core runs,
            from `core_platforms`. Every group shares one fetch.
        by_file_name: Also resolve a name no ROM on its platforms carries to the
            ROM owning a file of that name, such as one disc in a multi-disc
            game folder.
    """
    all_names = set().union(*names_by_platforms.values())
    by_name = [
        (rom.fs_name_no_ext, rom)
        for rom in db_rom_handler.get_roms_by_fs_names_no_ext(all_names)
        if can_see(rom)
    ]
    resolved = {
        platforms: _match_names(names, by_name, platforms)
        for platforms, names in names_by_platforms.items()
    }
    off_core = {
        platforms: {
            name
            for name in names
            if name not in resolved[platforms]
            or (platforms and resolved[platforms][name].platform_slug not in platforms)
        }
        for platforms, names in names_by_platforms.items()
    }
    pending = set().union(*off_core.values())
    if not (by_file_name and pending):
        return resolved

    folded = {name.casefold() for name in pending}
    by_file = [
        (stem, rom)
        for file_name, rom in db_rom_handler.get_roms_by_file_name_prefixes(
            f"{name}." for name in pending
        )
        # The prefix also matches longer names such as `<name>.v2.bin`.
        if (stem := os.path.splitext(file_name)[0]).casefold() in folded
        and can_see(rom)
    ]
    for platforms, names in off_core.items():
        matched = resolved[platforms]
        matched |= {
            name: rom
            for name, rom in _match_names(names, by_file, platforms).items()
            if name not in matched or rom.platform_slug in platforms
        }
    return resolved


def resolve_rom(
    game_name: str,
    can_see: Callable[[Rom], bool],
    *,
    emulator: str | None = None,
    by_file_name: bool = False,
) -> Rom | None:
    """`game_name`'s ROM, preferring one on a platform `emulator`'s core runs."""
    platforms = core_platforms(emulator)
    return resolve_roms({platforms: [game_name]}, can_see, by_file_name=by_file_name)[
        platforms
    ].get(game_name)


def is_rom_name(rom: Rom, game_name: str) -> bool:
    """Whether `game_name` is the ROM's own name rather than one of its files'."""
    return game_name.casefold() == rom.fs_name_no_ext.casefold()


def _mark_missing_from_fs(asset: Save | State | Screenshot) -> None:
    update = {"missing_from_fs": True}
    # Not a write, so updated_at keeps ranking the asset.
    if isinstance(asset, Save):
        db_save_handler.update_save(asset.id, update, touch=False)
    elif isinstance(asset, State):
        db_state_handler.update_state(asset.id, update, touch=False)
    else:
        db_screenshot_handler.update_screenshot(asset.id, update)
    asset.missing_from_fs = True


def flag_if_missing(asset: Save | State | Screenshot) -> bool:
    """Flag ``asset`` `missing_from_fs` when its file is gone.

    Returns:
        Whether it was gone.
    """
    try:
        if fs_asset_handler.validate_path(asset.full_path).is_file():
            return False
    except ValueError:
        return False
    _mark_missing_from_fs(asset)
    return True


async def _asset_md5(asset: Save | State | Screenshot) -> str | None:
    try:
        return await fs_asset_handler.compute_file_md5(asset.full_path)
    except FileNotFoundError:
        _mark_missing_from_fs(asset)
    except OSError as exc:
        log.debug(f"Failed to compute MD5 for {asset.full_path}: {exc}")
    return None


async def asset_md5s(
    assets: Sequence[Save | State | Screenshot],
) -> list[str | None]:
    """Each asset's MD5, or None when unreadable; a vanished file flags its row."""
    return await cached_hashes(
        [
            (
                f"romm:retroarch_sync:md5:{asset.full_path}"
                f":{asset.file_size_bytes}:{asset.updated_at.timestamp()}",
                partial(_asset_md5, asset),
            )
            for asset in assets
        ]
    )


class ManifestAsset(NamedTuple):
    path: str
    asset: Save | State | Screenshot


def _manifest_assets(
    user: User, can_see: Callable[[Rom], bool], tree: AssetKind | None = None
) -> tuple[list[ManifestAsset], Sequence[Save]]:
    """The manifest's saves and states (only `tree`'s when given), plus the unslotted saves its PSP bundles come from."""
    saves: Sequence[Save] = []
    heads: Sequence[Save] = []
    if tree != "states":
        saves = db_save_handler.get_saves(
            user_id=user.id, slot_is_null=True, visibility=UNRESTRICTED
        )
        heads = db_save_handler.get_lineage_heads(
            user_id=user.id, slot=AUTOSAVE_SLOT, file_extension=SLOTTED_SAVE_EXTENSION
        )
    # Aliases of one core share its folder, so only the newest of them is listed.
    head_by_folder = newest_per_key(
        heads, lambda head: (head.attached_rom_id, retroarch_folder(head.emulator))
    )
    unslotted = newest_per_key(
        (
            save
            for save in saves
            if not save.missing_from_fs
            and not psp.is_psp_bundle_file_name(save.file_name)
            and not (
                save_lineage(save.attached_rom, save.emulator, save.file_name)
                and (save.attached_rom_id, retroarch_folder(save.emulator))
                in head_by_folder
            )
        ),
        lambda save: (
            save.attached_rom_id,
            retroarch_folder(save.emulator),
            save.file_name,
        ),
    )
    currents = _channel_currents(user, {rom_id for rom_id, _ in head_by_folder})
    # A channel's current is listed under its head's path and core folder.
    listed_saves = [
        (
            advertised_save_name(head),
            head.emulator,
            _served_version(head, currents.get(head.attached_rom_id)),
        )
        for head in head_by_folder.values()
        if can_see(head.attached_rom)
    ] + [
        (save.file_name, save.emulator, save)
        for save in unslotted.values()
        if can_see(save.attached_rom)
    ]
    all_states = (
        [
            state
            for state in db_state_handler.get_states(
                user_id=user.id, visibility=UNRESTRICTED
            )
            if not state.missing_from_fs and can_see(state.attached_rom)
        ]
        if tree != "saves"
        else []
    )
    discs = disc_names(
        (state.attached_rom, state_game_name(state.file_name)) for state in all_states
    )
    # A disc's slot is listed under that disc's name, any other under the ROM's.
    listed_states = [
        (
            state.emulator,
            (
                f"{state_game_name(state.file_name)}.{slot_suffix}"
                if disc
                else canonical_state_file_name(state.attached_rom, slot_suffix)
            ),
            state,
        )
        for (_rom_id, _folder, disc, slot_suffix), state in group_states_by_slot(
            all_states, discs
        ).items()
    ]

    # A path carries no platform, so only the ROM that GET/PUT/DELETE would
    # resolve it to may claim it; a same-named ROM elsewhere would shadow it.
    def resolve_owners(
        kind: AssetKind, paths: Iterable[tuple[str | None, str]]
    ) -> dict[frozenset[str], dict[str, Rom]]:
        # Cores running the same platforms resolve alike, so they share a group.
        names_by_core: defaultdict[frozenset[str], set[str]] = defaultdict(set)
        for emulator, file_name in paths:
            names_by_core[core_platforms(emulator)].add(
                game_name_from_file_name(kind, file_name)
            )
        return resolve_roms(names_by_core, can_see, by_file_name=True)

    owners: dict[AssetKind, dict[frozenset[str], dict[str, Rom]]] = {
        "saves": resolve_owners(
            "saves", ((emulator, name) for name, emulator, _ in listed_saves)
        ),
        "states": resolve_owners(
            "states", ((emulator, name) for emulator, name, _ in listed_states)
        ),
    }

    def is_addressable(
        rom: Rom, kind: AssetKind, emulator: str | None, file_name: str
    ) -> bool:
        owner = (
            owners[kind]
            .get(core_platforms(emulator), {})
            .get(game_name_from_file_name(kind, file_name))
        )
        return owner is not None and owner.id == rom.id

    assets = [
        ManifestAsset(build_retroarch_sync_path("saves", emulator, name), save)
        for name, emulator, save in listed_saves
        if is_addressable(save.attached_rom, "saves", emulator, name)
    ]

    addressable_states = [
        (emulator, file_name, state)
        for emulator, file_name, state in listed_states
        if is_addressable(state.attached_rom, "states", emulator, file_name)
    ]
    screenshots = state_screenshots(user, [state for _, _, state in addressable_states])
    for emulator, file_name, state in addressable_states:
        state_path = build_retroarch_sync_path("states", emulator, file_name)
        assets.append(ManifestAsset(state_path, state))

        screenshot = screenshots.get(state.id)
        if screenshot and not screenshot.missing_from_fs:
            assets.append(ManifestAsset(f"{state_path}.png", screenshot))

    return assets, saves


async def list_manifest_paths(
    user: User, can_see: Callable[[Rom], bool], tree: AssetKind
) -> list[str]:
    """`tree`'s manifest paths, sorted, without hashing or listing blobs."""
    assets, saves = await asyncio.to_thread(_manifest_assets, user, can_see, tree)
    paths = [entry.path for entry in assets]
    paths += await psp.list_psp_member_paths(saves, can_see)
    return sorted(paths)


async def build_manifest(
    user: User, can_see: Callable[[Rom], bool]
) -> list[dict[str, str]]:
    """The server manifest RetroArch diffs against, sorted by path."""
    # Off the event loop: on a large library the queries run for seconds and
    # would stall every other request the worker is serving.
    while True:
        assets, saves = await asyncio.to_thread(_manifest_assets, user, can_see)
        digests = await asset_md5s([entry.asset for entry in assets])
        # Hashing flags a vanished file, which can unhide an older asset at its path.
        if not any(entry.asset.missing_from_fs for entry in assets):
            break
    hashed = [
        (entry, digest) for entry, digest in zip(assets, digests, strict=True) if digest
    ]
    hashed_paths = {entry.path for entry, _ in hashed}

    entries = [
        {"path": entry.path, "hash": digest}
        for entry, digest in hashed
        # A state screenshot is listed only alongside its state.
        if not isinstance(entry.asset, Screenshot)
        or entry.path.removesuffix(".png") in hashed_paths
    ]
    entries += await build_blob_manifest_entries(user)
    entries += await psp.build_psp_manifest_entries(saves, can_see)

    entries.sort(key=lambda entry: entry["path"])
    return entries
