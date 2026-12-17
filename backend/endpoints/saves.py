import io
import os
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Final
from urllib.parse import quote

from fastapi import (
    Body,
    Depends,
    File,
    HTTPException,
)
from fastapi import Path as PathVar
from fastapi import Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse

from adapters.services.sigil import SigilService
from adapters.services.sigil_restore import (
    ContainerMismatch,
    RefusalCode,
    RestoredFiles,
    SaveRestoreError,
    SharedContainerRequired,
    SigilRefusal,
    restore_layouts,
)
from config import MAX_AUTOCLEANUP_LIMIT, MAX_SAVES_PER_SLOT
from decorators.auth import protected_route
from endpoints.responses.assets import (
    SaveLayoutSchema,
    SaveSchema,
    SaveSummarySchema,
    SlotSummarySchema,
)
from endpoints.responses.device import DeviceSyncSchema
from endpoints.roms import refresh_affected_smart_collections
from handler.assets.store import (
    assert_backup,
    assert_backups,
    prune_save_slot,
    remove_save,
    rename_asset,
    reserve_version_name,
    store_screenshot,
)
from handler.auth.constants import Scope
from handler.auth.dependencies import (
    get_rom_visibility_filter,
    owned_rom_asset_or_404,
    readable_rom_asset_or_404,
    visible_platform_or_404,
    visible_rom_or_404,
)
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_device_handler,
    db_device_save_sync_handler,
    db_rom_handler,
    db_save_handler,
    db_screenshot_handler,
    db_sync_session_handler,
    db_user_identity_handler,
)
from handler.filesystem import fs_asset_handler
from handler.filesystem.assets_handler import check_upload_archive, leaves_save_folder
from handler.scan_handler import scan_save
from islands.snapshots.content.restore import (
    ConversionUnavailable,
    NotConvertible,
    convertible_rom,
    restore_for_core,
    restore_platform,
)
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.legacy.bridge import hold_legacy_upload
from islands.streaming.sync.saves import keep_broker_suffix
from logger.formatter import BLUE
from logger.formatter import highlight as hl
from logger.logger import log
from models.assets import (
    EMULATOR_MAX_LENGTH,
    EMULATOR_VERSION_MAX_LENGTH,
    SAVE_SLOT_MAX_LENGTH,
    Save,
    SaveLineage,
)
from models.base import FILE_NAME_MAX_LENGTH, FILE_PATH_MAX_LENGTH
from models.device import Device
from models.device_save_sync import DeviceSaveSync
from models.rom import Rom
from models.user_identity import UserIdentity
from utils.assets import normalize_asset_labels
from utils.auth import (
    DEVICE_READ_FORBIDDEN,
    DEVICE_WRITE_FORBIDDEN,
    resolve_device,
    token_device_id,
)
from utils.datetime import to_utc
from utils.memory_cards import MEMORY_CARD_MAX_BYTES
from utils.nginx import content_disposition
from utils.router import APIRouter, RomIdQuery
from utils.uploads import (
    check_asset_upload_size,
    check_emulator_folder_name,
    sanitize_asset_filename,
)
from utils.validation import RomIdScope, narrow_rom_id_scope


def _build_save_schema(
    save: Save,
    syncs: Sequence[tuple[DeviceSaveSync, str | None]] = (),
    device: Device | None = None,
    viewer_id: int | None = None,
) -> SaveSchema:
    """Attach one ``DeviceSyncSchema`` per device that has synced this save.

    ``syncs`` is the full list of sync rows (paired with device name) for this
    save across every device, so clients can attribute the save to its creator.
    ``device`` is the caller's device, when supplied: its entry is emitted first
    for stable ordering and old-client compatibility, and a placeholder entry is
    synthesized when the caller has not yet synced this save.
    """
    save_schema = SaveSchema.model_validate(save)

    save_updated = to_utc(save.updated_at)
    caller_present = False
    entries: list[DeviceSyncSchema] = []
    for sync, device_name in syncs:
        if device and sync.device_id == device.id:
            caller_present = True
        entries.append(
            DeviceSyncSchema(
                device_id=sync.device_id,
                device_name=device_name,
                last_synced_at=sync.last_synced_at,
                is_untracked=sync.is_untracked,
                is_current=to_utc(sync.last_synced_at) >= save_updated,
            )
        )

    if device and not caller_present:
        entries.append(
            DeviceSyncSchema(
                device_id=device.id,
                device_name=device.name,
                last_synced_at=save.updated_at,
                is_untracked=False,
                is_current=False,
            )
        )

    if device:
        entries.sort(key=lambda entry: entry.device_id != device.id)

    save_schema.device_syncs = entries
    if viewer_id is not None and save.user_id != viewer_id:
        save_schema.identity_id = None
    return save_schema


def _identity_for_save_or_404(
    request: Request, identity_id: int | None, rom: Rom
) -> UserIdentity | None:
    if identity_id is None or identity_id <= 0:
        return None
    identity = db_user_identity_handler.get_user_identity(identity_id)
    if (
        identity is None
        or identity.user_id != request.user.id
        or identity.platform_id != rom.platform_id
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Identity with ID {identity_id} not found for this ROM",
        )
    visible_platform_or_404(
        request,
        identity.platform,
        f"Identity with ID {identity_id} not found for this ROM",
    )
    return identity


def _syncs_for_save(
    save_id: int, device: Device | None
) -> list[tuple[DeviceSaveSync, str | None]]:
    """Fetch every device sync for a single save when a device is in context.

    Device attribution is only meaningful to a device-scoped caller, so callers
    without a device get an empty list and no query is issued.
    """
    if not device:
        return []
    return db_device_save_sync_handler.get_syncs_for_saves([save_id]).get(save_id, [])


def _slot_retention(autocleanup: bool, autocleanup_limit: int) -> int | None:
    """Versions to keep in a slot: the tighter of the client's ask and the server cap."""
    limits = [MAX_SAVES_PER_SLOT] if MAX_SAVES_PER_SLOT else []
    if autocleanup:
        limits.append(autocleanup_limit)
    return min(limits, default=None)


def _record_device_sync(
    device_id: str, save: Save, user_id: int, client_hash: str | None = None
) -> None:
    """Mark the device as synced to the save's current version."""
    db_device_save_sync_handler.upsert_sync(
        device_id=device_id,
        save_id=save.id,
        synced_at=save.updated_at,
        last_sync_hash=client_hash,
        last_sync_server_hash=save.content_hash,
    )
    db_device_handler.update_last_seen(device_id=device_id, user_id=user_id)


def _slot_moved_on(
    device_id: str,
    user_id: int,
    rom_id: int,
    slot: str,
    emulator: str | None,
    core: str | None,
) -> bool:
    """Whether the slot moved on since the device last synced it, so an upload
    would overwrite progress the device never saw."""
    head = db_snapshot_handler.slot_heads(
        user_id, {(rom_id, slot)}, [emulator], [core]
    ).get((rom_id, slot))
    if head:
        base = db_snapshot_handler.device_bases(device_id, [head.channel_id]).get(
            head.channel_id
        )
        if base is not None:
            return base != head.snapshot_id
    if head:
        latest: Save | None = head.save
    else:
        # The caller already checked the ROM is visible.
        slot_saves = db_save_handler.get_saves(
            user_id=user_id,
            rom_ids=[rom_id],
            slot=slot,
            order_by="updated_at",
            visibility=UNRESTRICTED,
        )
        latest = slot_saves[0] if slot_saves else None
    if latest is None:
        return False
    sync = db_device_save_sync_handler.get_sync(device_id=device_id, save_id=latest.id)
    return not sync or to_utc(sync.last_synced_at) < to_utc(latest.updated_at)


def _increment_session_counter(request: Request, session_id: int) -> None:
    try:
        db_sync_session_handler.increment_operations_completed(
            session_id=session_id,
            user_id=request.user.id,
            device_id=token_device_id(request),
        )
    except Exception:
        log.warning(f"Failed to update sync session {session_id}", exc_info=True)


router = APIRouter(
    prefix="/saves",
    tags=["saves"],
)

SAVE_FILE_UPLOAD = File(..., description="Save file to upload.")
SAVE_SCREENSHOT_UPLOAD = File(
    default=None,
    description="Screenshot file associated with this save.",
)
SAVE_FILE_UPDATE = File(default=None, description="Updated save file content.")
# A converted save's path relative to the emulator's save root, percent-encoded.
SAVE_PATH_HEADER: Final = "X-Save-Path"
SAVE_SCREENSHOT_UPDATE = File(default=None, description="Updated screenshot file.")

SaveIdPath = Annotated[int, PathVar(description="The ID of the save.")]
DeviceIdReadQuery = Annotated[
    str | None,
    Query(
        description=(
            "The ID of a registered device. When set, each save lists the sync"
            " state of every device that has synced it, starting with this one."
        )
    ),
]
DeviceIdWriteQuery = Annotated[
    str | None,
    Query(
        description=(
            "The ID of a registered device. When set, the server records the"
            " device as synced to this save."
        )
    ),
]
ContentHashQuery = Annotated[
    str | None,
    Query(
        description=(
            "The hash of the device's copy of the file. When `device_id` is set"
            " and a file is uploaded, the server stores it as the hash the"
            " device last synced."
        )
    ),
]
SessionIdQuery = Annotated[
    int | None,
    Query(
        description=(
            "The ID of the sync session. When set, the session's count of"
            " completed operations increases by one."
        )
    ),
]
OptimisticQuery = Annotated[
    bool,
    Query(
        description=(
            "Whether to mark the device as having this save as soon as the"
            " download starts. Defaults to true. Set it to false to mark it"
            " later with `POST /saves/{id}/downloaded`. Requires `device_id`."
        )
    ),
]

OWNED_SAVE_NOT_FOUND = "The caller has no save with this ID that it can see."
OWNED_SAVE_OR_DEVICE_NOT_FOUND = (
    "The caller has no save with this ID that it can see, or has no device with"
    " this `device_id`."
)
SAVE_FILE_TOO_LARGE = "The save file or screenshot is larger than the server allows."
CONVERSION_UNAVAILABLE = (
    "Save conversion is not available because sigil is not installed on this server."
)


@protected_route(
    router.post,
    "",
    [Scope.ASSETS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The save file has no name, the save or screenshot file name is not"
                " valid, or `emulator` is not a valid folder name."
            )
        },
        status.HTTP_403_FORBIDDEN: {"description": DEVICE_WRITE_FORBIDDEN},
        status.HTTP_404_NOT_FOUND: {
            "description": (
                "No rom the caller can see has this ID, or the caller has no device"
                " with this `device_id`."
            )
        },
        status.HTTP_409_CONFLICT: {
            "description": (
                "The slot or save changed since the device last synced it and"
                " `overwrite` is false, or the upload would replace a save that"
                " belongs to a sync channel."
            )
        },
        status.HTTP_413_CONTENT_TOO_LARGE: {"description": SAVE_FILE_TOO_LARGE},
    },
)
async def add_save(
    request: Request,
    rom_id: RomIdQuery,
    emulator: Annotated[
        str | None,
        Query(
            max_length=EMULATOR_MAX_LENGTH,
            description="The emulator that wrote the save, such as `mednafen_psx_hw`. A slot keeps a separate history for each emulator and core.",
        ),
    ] = None,
    emulator_version: Annotated[
        str | None,
        Query(
            max_length=EMULATOR_VERSION_MAX_LENGTH,
        ),
    ] = None,
    core: Annotated[
        str | None,
        Query(
            max_length=EMULATOR_MAX_LENGTH,
            description="The libretro core that wrote the save, when one did.",
        ),
    ] = None,
    core_version: Annotated[
        str | None,
        Query(
            max_length=EMULATOR_VERSION_MAX_LENGTH,
        ),
    ] = None,
    slot: Annotated[
        str | None,
        Query(
            max_length=SAVE_SLOT_MAX_LENGTH,
            description=(
                "The slot to save into, such as `autosave`. New content adds a"
                " version to the slot. Content the slot already holds is not"
                " stored again."
            ),
        ),
    ] = None,
    device_id: DeviceIdWriteQuery = None,
    identity_id: Annotated[
        int | None,
        Query(
            description="Optional user identity to associate with this save; 0 clears it."
        ),
    ] = None,
    # Over-long hashes are stored as unknown by upsert_sync.
    content_hash: ContentHashQuery = None,
    session_id: SessionIdQuery = None,
    overwrite: Annotated[
        bool,
        Query(
            description=(
                "Whether to replace the stored save even if it changed since the"
                " device last synced. Otherwise, a device with an outdated copy gets a 409."
            )
        ),
    ] = False,
    autocleanup: Annotated[
        bool,
        Query(
            description=(
                "Whether to delete older versions in the slot after the upload."
                " It keeps `autocleanup_limit` versions, or fewer if the"
                " server's limit is lower."
            )
        ),
    ] = False,
    autocleanup_limit: Annotated[
        int,
        Query(
            description=(
                "The number of versions to keep when `autocleanup` is true. The"
                " server clamps it to between 1 and its own maximum."
            )
        ),
    ] = 10,
    saveFile: UploadFile = SAVE_FILE_UPLOAD,
    screenshotFile: UploadFile | None = SAVE_SCREENSHOT_UPLOAD,
) -> SaveSchema:
    """Upload a save file for a ROM."""
    check_asset_upload_size(saveFile, "Save file")
    check_asset_upload_size(screenshotFile, "Screenshot file")
    check_upload_archive(saveFile, "Save file")

    # Keep at least the save just uploaded, and cap what a client can retain
    autocleanup_limit = max(1, min(autocleanup_limit, MAX_AUTOCLEANUP_LIMIT))
    keep = _slot_retention(autocleanup, autocleanup_limit)

    device = resolve_device(request, device_id, Scope.DEVICES_WRITE)

    rom = visible_rom_or_404(request, db_rom_handler.get_rom(rom_id), rom_id)
    identity = _identity_for_save_or_404(request, identity_id, rom)

    if not saveFile.filename:
        log.error("Save file has no filename")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Save file has no filename"
        )

    check_emulator_folder_name(emulator)

    saves_path = fs_asset_handler.build_saves_file_path(
        user=request.user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )

    actual_filename = sanitize_asset_filename(saveFile.filename, "save")
    if slot:
        # Checked again because the tag adds 26 bytes.
        actual_filename = sanitize_asset_filename(
            await reserve_version_name(
                request.user.id, rom.id, saves_path, actual_filename
            ),
            "save",
        )
    # From the stored name: the tag moves a dotted name's inner suffix into the stem.
    lineage = SaveLineage.of(emulator, actual_filename)

    sanitized_screenshot_filename = ""
    if screenshotFile and screenshotFile.filename:
        sanitized_screenshot_filename = sanitize_asset_filename(
            screenshotFile.filename, "screenshot"
        )
        # Save.screenshot is matched by stem, so a slotted upload names the
        # screenshot after the tagged save whatever the client called it.
        if slot:
            save_stem, _ = os.path.splitext(actual_filename)
            _, screenshot_ext = os.path.splitext(sanitized_screenshot_filename)
            sanitized_screenshot_filename = sanitize_asset_filename(
                f"{save_stem}{screenshot_ext}", "screenshot"
            )

    db_save = db_save_handler.get_save_by_filename(
        user_id=request.user.id,
        rom_id=rom.id,
        file_name=actual_filename,
        emulator=emulator,
        slot=slot,
    )

    if device and slot and not overwrite:
        if _slot_moved_on(device.id, request.user.id, rom.id, slot, emulator, core):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Slot has a newer save since your last sync",
            )
    elif device and db_save and not overwrite:
        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=db_save.id
        )
        if sync and to_utc(sync.last_synced_at) < to_utc(db_save.updated_at):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Save has been updated since your last sync",
            )

    log.info(
        f"Uploading save {hl(actual_filename)} for {hl(str(rom.name), color=BLUE)}"
    )

    # Looked up before the write, which replaces a colliding save's bytes.
    colliding_save = (
        None
        if db_save
        else db_save_handler.get_save_by_path(
            user_id=request.user.id,
            rom_id=rom.id,
            file_path=saves_path,
            file_name=actual_filename,
        )
    )
    replaced = db_save or colliding_save
    if replaced:
        assert_backup(replaced)
    replaced_hash = (
        await fs_asset_handler.unrecorded_hash(replaced) if replaced else None
    )
    await fs_asset_handler.write_file(
        file=saveFile, path=saves_path, filename=actual_filename
    )

    scanned_save = await scan_save(
        file_name=actual_filename,
        user=request.user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom_id,
        emulator=emulator,
    )

    if slot and scanned_save.content_hash and not overwrite:
        existing_by_hash = db_save_handler.get_save_by_content_hash(
            user_id=request.user.id,
            rom_id=rom.id,
            content_hash=scanned_save.content_hash,
            slot=slot,
        )
        if existing_by_hash:
            try:
                await fs_asset_handler.remove_file(f"{saves_path}/{actual_filename}")
            except FileNotFoundError:
                pass
            # The device's upload is the slot's newest; a retry of the head
            # keeps its timestamp so other devices don't go stale.
            promoted = db_save_handler.promote_to_slot_head(existing_by_hash)
            # A promoted version moves the channel too; a retry of the head leaves it.
            if promoted.updated_at != existing_by_hash.updated_at:
                await hold_legacy_upload(
                    promoted, request.user, rom, device.id if device else None
                )
                promoted = (
                    db_save_handler.get_save(user_id=request.user.id, id=promoted.id)
                    or promoted
                )
            existing_by_hash = promoted
            # A retry still counts as an upload to the slot, so the cap applies.
            if keep is not None:
                await prune_save_slot(
                    request.user.id, rom.id, slot, keep, lineage=lineage
                )
            if identity_id is not None and db_save_handler.get_save(
                user_id=request.user.id, id=existing_by_hash.id
            ):
                existing_by_hash = db_save_handler.update_save(
                    existing_by_hash.id,
                    {"identity_id": identity.id if identity else None},
                    touch=False,
                )
            # Pruning can drop the matched version when it is not among the newest.
            if device and db_save_handler.get_save(
                user_id=request.user.id, id=existing_by_hash.id
            ):
                _record_device_sync(
                    device.id, existing_by_hash, request.user.id, content_hash
                )
            return _build_save_schema(
                existing_by_hash,
                _syncs_for_save(existing_by_hash.id, device),
                device,
                request.user.id,
            )

    # Refresh hash if the file already exists to avoid mismatched metadata.
    if colliding_save and colliding_save.content_hash != scanned_save.content_hash:
        db_save = colliding_save

    if db_save:
        # Track file path and emulator to prevent hash-content drift.
        stale_full_path = db_save.full_path
        update_data: dict[str, Any] = {
            "file_size_bytes": scanned_save.file_size_bytes,
            "content_hash": scanned_save.content_hash,
            "file_path": scanned_save.file_path,
            "emulator": emulator,
        }
        reported = {
            "emulator_version": emulator_version,
            "core": core,
            "core_version": core_version,
        }
        update_data |= {k: v for k, v in reported.items() if v is not None}
        if identity_id is not None:
            update_data["identity_id"] = identity.id if identity else None
        if slot is not None:
            update_data["slot"] = slot
        db_save = db_save_handler.update_save(
            db_save.id, update_data, replaced_hash=replaced_hash
        )

        # Delete orphaned bytes only if no other row references the old path.
        if stale_full_path != db_save.full_path:
            still_referenced = any(
                other.id != db_save.id and other.full_path == stale_full_path
                for other in db_save_handler.get_saves(
                    user_id=request.user.id, rom_ids=[rom.id], visibility=UNRESTRICTED
                )
            )
            if not still_referenced:
                try:
                    await fs_asset_handler.remove_file(stale_full_path)
                except FileNotFoundError:
                    pass
    else:
        scanned_save.rom_id = rom.id
        scanned_save.user_id = request.user.id
        scanned_save.emulator = emulator
        scanned_save.emulator_version = emulator_version
        scanned_save.core = core
        scanned_save.core_version = core_version
        scanned_save.slot = slot
        scanned_save.origin_device_id = device.id if device else None
        scanned_save.identity_id = identity.id if identity else None
        db_save = db_save_handler.add_save(save=scanned_save)

    if device:
        _record_device_sync(device.id, db_save, request.user.id, content_hash)

    if session_id:
        _increment_session_counter(request, session_id)

    if screenshotFile and sanitized_screenshot_filename:
        await store_screenshot(
            request.user,
            rom,
            screenshotFile,
            sanitized_screenshot_filename,
            is_public=db_save.is_public,
        )

    # After the screenshot, so the snapshot it may write can show it.
    if slot:
        await hold_legacy_upload(
            db_save, request.user, rom, device.id if device else None
        )
        db_save = db_save_handler.get_save(user_id=request.user.id, id=db_save.id)
        assert db_save is not None

    # Last, so a version the bridge just made a snapshot hold is never pruned.
    if slot and keep is not None:
        await prune_save_slot(request.user.id, rom.id, slot, keep, lineage=lineage)

    rom_user = db_rom_handler.get_rom_user(rom_id=rom.id, user_id=request.user.id)
    if not rom_user:
        rom_user = db_rom_handler.add_rom_user(rom_id=rom.id, user_id=request.user.id)
    db_rom_handler.update_rom_user(
        rom_user.id, {"last_played": datetime.now(timezone.utc)}
    )

    refresh_affected_smart_collections([rom.id], membership_only=True)

    return _build_save_schema(
        db_save, _syncs_for_save(db_save.id, device), device, request.user.id
    )


@protected_route(
    router.get,
    "",
    [Scope.ASSETS_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {"description": DEVICE_READ_FORBIDDEN},
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no device with this `device_id`."
        },
    },
)
def get_saves(
    request: Request,
    rom_id: int | None = None,
    rom_ids: Annotated[
        RomIdScope,
        Query(
            description=(
                "ROM IDs to scope the results to, for clients syncing a known "
                "set of ROMs. Multiple values are allowed by repeating the "
                "parameter. Combined with `rom_id` when both are given."
            ),
        ),
    ] = None,
    platform_id: int | None = None,
    device_id: DeviceIdReadQuery = None,
    slot: str | None = None,
) -> list[SaveSchema]:
    """Retrieve saves for the current user."""
    device = resolve_device(request, device_id, Scope.DEVICES_READ)

    saves = db_save_handler.get_saves(
        user_id=request.user.id,
        rom_ids=narrow_rom_id_scope(rom_id, rom_ids),
        platform_id=platform_id,
        slot=slot,
        visibility=get_rom_visibility_filter(request),
    )

    if not device:
        return [_build_save_schema(save, viewer_id=request.user.id) for save in saves]

    syncs_by_save_id = db_device_save_sync_handler.get_syncs_for_saves(
        [s.id for s in saves]
    )

    return [
        _build_save_schema(
            save, syncs_by_save_id.get(save.id, []), device, request.user.id
        )
        for save in saves
    ]


@protected_route(router.get, "/identifiers", [Scope.ASSETS_READ])
def get_save_identifiers(request: Request) -> list[int]:
    """Retrieve save identifiers."""
    return db_save_handler.get_save_ids(
        user_id=request.user.id, visibility=get_rom_visibility_filter(request)
    )


@protected_route(router.get, "/summary", [Scope.ASSETS_READ])
def get_saves_summary(request: Request, rom_id: RomIdQuery) -> SaveSummarySchema:
    """Retrieve saves summary grouped by slot."""
    if db_rom_handler.get_hidden_rom_ids_among(
        [rom_id], get_rom_visibility_filter(request)
    ):
        return SaveSummarySchema(total_count=0, slots=[])

    summary_data = db_save_handler.get_saves_summary(
        user_id=request.user.id, rom_id=rom_id
    )

    slots = [
        SlotSummarySchema(
            slot=slot_data["slot"],
            count=slot_data["count"],
            latest=_build_save_schema(slot_data["latest"], viewer_id=request.user.id),
        )
        for slot_data in summary_data["slots"]
    ]

    return SaveSummarySchema(total_count=summary_data["total_count"], slots=slots)


@protected_route(
    router.get,
    "/layouts",
    [Scope.ASSETS_READ],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "Saves for this platform cannot be converted for an emulator."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": CONVERSION_UNAVAILABLE},
    },
)
def get_save_layouts(
    request: Request,
    platform: Annotated[str, Query(description="A RomM platform slug.")],
) -> list[SaveLayoutSchema]:
    """List the layouts a save converts to for a platform, the libretro default first."""
    try:
        sigil_platform = restore_platform(platform)
    except NotConvertible as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    if not SigilService.is_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(ConversionUnavailable()),
        )
    return [
        SaveLayoutSchema.model_validate(row) for row in restore_layouts(sigil_platform)
    ]


@protected_route(
    router.get,
    "/{id}",
    [Scope.ASSETS_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {"description": DEVICE_READ_FORBIDDEN},
        status.HTTP_404_NOT_FOUND: {"description": OWNED_SAVE_OR_DEVICE_NOT_FOUND},
    },
)
def get_save(
    request: Request, id: SaveIdPath, device_id: DeviceIdReadQuery = None
) -> SaveSchema:
    """Retrieve a save by ID."""
    device = resolve_device(request, device_id, Scope.DEVICES_READ)

    save = owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )

    return _build_save_schema(
        save, _syncs_for_save(save.id, device), device, request.user.id
    )


def _readable_save_or_404(request: Request, id: int) -> Save:
    return readable_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )


def _stored_save_path(save: Save) -> Path:
    try:
        file_path = fs_asset_handler.validate_path(save.full_path)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Save file not found",
        ) from None

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Save file not found on disk",
        )
    return file_path


def _record_download(
    request: Request,
    save: Save,
    device: Device | None,
    session_id: int | None,
    optimistic: bool,
) -> None:
    # Sync bookkeeping only makes sense for the owner's own saves.
    if device and optimistic and save.user_id == request.user.id:
        # The device has no bytes yet, so only the server half is known.
        _record_device_sync(device.id, save, request.user.id)
        db_snapshot_handler.record_device_holds_save(device.id, save)

    if session_id:
        _increment_session_counter(request, session_id)


def _is_path_segment(value: str) -> bool:
    return value not in (".", "..") and not any(c in value for c in "/\\\x00")


@dataclass(frozen=True)
class ConversionParams:
    """The emulator a save is converted for."""

    core: str | None
    options: dict[str, str]
    profile: str | None
    companions: list[int]


def conversion_params(
    core: Annotated[
        str | None,
        Query(
            max_length=EMULATOR_MAX_LENGTH,
            description=(
                "A sigil layout id (libretro core name or emulator id). The save "
                "comes back as the files that emulator reads."
            ),
        ),
    ] = None,
    option: Annotated[
        list[str] | None,
        Query(
            description="An emulator option that changes the save's shape, as key:value. Repeatable."
        ),
    ] = None,
    profile: Annotated[
        str | None,
        Query(
            max_length=FILE_NAME_MAX_LENGTH,
            description="The user profile whose account save to write.",
        ),
    ] = None,
    companion: Annotated[
        list[int] | None,
        Query(description="A save whose game this game reads saves of. Repeatable."),
    ] = None,
) -> ConversionParams:
    options: dict[str, str] = {}
    for item in option or []:
        key, separator, value = item.partition(":")
        if not separator or not key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Option {item!r} isn't in the form key:value",
            )
        options[key] = value
    # Sigil builds save paths from these, and doesn't confine its reads to the save root.
    for named in (profile, *options.values()):
        if named is not None and not _is_path_segment(named):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{named!r} is not a valid profile or option value",
            )
    return ConversionParams(core, options, profile, companion or [])


# Each companion is read whole, so one request can't pull in an unbounded number.
MAX_COMPANIONS: Final = 8


def _companions(
    request: Request, companion_ids: Sequence[int]
) -> list[tuple[Save, Path]]:
    """Each companion save with its stored file, under the same read rules as a download."""
    unique_ids = list(dict.fromkeys(companion_ids))
    if len(unique_ids) > MAX_COMPANIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"At most {MAX_COMPANIONS} companion saves",
        )
    companions: list[tuple[Save, Path]] = []
    for companion_id in unique_ids:
        save = _readable_save_or_404(request, companion_id)
        companions.append((save, _stored_save_path(save)))
    return companions


# Every other refusal is content sigil can't restore, a 422.
_REFUSAL_STATUS: Final[dict[RefusalCode, int]] = {
    RefusalCode.CONFLICT: status.HTTP_409_CONFLICT,
    RefusalCode.UNCOLLECTED: status.HTTP_409_CONFLICT,
    RefusalCode.NO_TARGET: status.HTTP_400_BAD_REQUEST,
    RefusalCode.AMBIGUOUS: status.HTTP_400_BAD_REQUEST,
    RefusalCode.INVALID_ARG: status.HTTP_400_BAD_REQUEST,
    RefusalCode.IO: status.HTTP_500_INTERNAL_SERVER_ERROR,
    RefusalCode.OTHER: status.HTTP_500_INTERNAL_SERVER_ERROR,
}


def _restore_error(exc: Exception) -> HTTPException:
    if isinstance(exc, NotConvertible):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if isinstance(exc, ConversionUnavailable):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        )
    if isinstance(exc, SigilRefusal):
        return HTTPException(
            status_code=_REFUSAL_STATUS.get(
                exc.code, status.HTTP_422_UNPROCESSABLE_CONTENT
            ),
            detail={
                "error": exc.code.value,
                "message": str(exc),
                "problem": exc.problem,
                "profiles": [
                    {"id": profile.id, "name": profile.name} for profile in exc.profiles
                ],
            },
        )
    if isinstance(exc, SharedContainerRequired):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "SHARED_CONTAINER",
                "message": str(exc),
                "container_path": exc.container_path,
            },
        )
    if isinstance(exc, ContainerMismatch):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "CONTAINER_MISMATCH",
                "message": str(exc),
                "container_path": exc.container_path,
                "written": list(exc.written),
                "options": exc.options,
            },
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
    )


def _convertible_rom_or_400(save: Save) -> Rom | None:
    try:
        return convertible_rom(save)
    except NotConvertible as exc:
        raise _restore_error(exc) from exc


async def _restore_for_core(
    request: Request,
    save: Save,
    rom: Rom,
    file_path: Path,
    core: str,
    conversion: ConversionParams,
    container: tuple[str, bytes] | None = None,
) -> RestoredFiles:
    companions = _companions(request, conversion.companions)
    try:
        return await restore_for_core(
            save,
            rom,
            file_path,
            core=core,
            options=conversion.options,
            profile=conversion.profile,
            companions=companions,
            container=container,
        )
    except (NotConvertible, ConversionUnavailable, SaveRestoreError) as exc:
        raise _restore_error(exc) from exc


def _restored_response(restored: RestoredFiles, save: Save) -> Response:
    """One file raw, named by `X-Save-Path`; several as a zip of save-root paths."""
    if len(restored) == 1:
        ((path, data),) = restored.items()
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": content_disposition(PurePosixPath(path).name),
                SAVE_PATH_HEADER: quote(path),
            },
        )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, data in sorted(restored.items()):
            zf.writestr(path, data)
    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": content_disposition(
                f"{PurePosixPath(save.file_name).stem}.zip"
            )
        },
    )


_CONVERSION_400 = (
    f"An `option` or `profile` is malformed, or more than {MAX_COMPANIONS}"
    " companions are given. Also returned when the save or a companion cannot be"
    " converted for the emulator, or when sigil finds no single valid target for"
    " the emulator, options and profile."
)

_DOWNLOAD_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    status.HTTP_400_BAD_REQUEST: {
        "description": (
            f"{_CONVERSION_400} Also returned when the target is a card or volume"
            " that every game shares, which the client must restore with"
            " `POST /saves/{id}/content` instead."
        )
    },
    status.HTTP_403_FORBIDDEN: {"description": DEVICE_READ_FORBIDDEN},
    status.HTTP_404_NOT_FOUND: {
        "description": (
            "No save the caller can read has this ID or an ID in `companion`, a save's"
            " file is missing, or the caller has no device with this `device_id`."
        )
    },
    status.HTTP_409_CONFLICT: {
        "description": "Sigil refuses the conversion because of a conflict in the save."
    },
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "description": (
            "Sigil cannot convert the save's content for this emulator, or the"
            " request is not valid."
        )
    },
    status.HTTP_500_INTERNAL_SERVER_ERROR: {
        "description": "The conversion fails with a file error or an unexpected error."
    },
    status.HTTP_503_SERVICE_UNAVAILABLE: {"description": CONVERSION_UNAVAILABLE},
}


@protected_route(
    router.get,
    "/{id}/content",
    [Scope.ASSETS_READ],
    responses=_DOWNLOAD_RESPONSES,
)
async def download_save(
    request: Request,
    id: SaveIdPath,
    conversion: Annotated[ConversionParams, Depends(conversion_params)],
    device_id: DeviceIdWriteQuery = None,
    session_id: SessionIdQuery = None,
    optimistic: OptimisticQuery = True,
) -> Response:
    """Download a save, or with `core` the files that emulator reads for a per-game target, one raw with its path in `X-Save-Path` or several zipped."""
    device = resolve_device(request, device_id, Scope.DEVICES_READ)
    save = _readable_save_or_404(request, id)
    file_path = _stored_save_path(save)

    core = conversion.core
    rom = _convertible_rom_or_400(save) if core is not None else None
    response: Response
    if core is None or rom is None:
        response = FileResponse(path=str(file_path), filename=save.file_name)
    else:
        restored = await _restore_for_core(
            request, save, rom, file_path, core, conversion
        )
        response = _restored_response(restored, save)

    _record_download(request, save, device, session_id, optimistic)
    return response


@protected_route(
    router.post,
    "/{id}/content",
    [Scope.ASSETS_READ],
    responses={
        **_DOWNLOAD_RESPONSES,
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                f"{_CONVERSION_400} Also returned when `container_path` leaves the"
                " save root, or when the conversion writes somewhere other than"
                " `container_path`."
            )
        },
        status.HTTP_413_CONTENT_TOO_LARGE: {
            "description": "The container is larger than a memory card can be."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "The request names no `core`, sigil cannot convert the save's"
                " content for this emulator, or the request is not valid."
            )
        },
    },
)
async def merge_save_into_container(
    request: Request,
    id: SaveIdPath,
    conversion: Annotated[ConversionParams, Depends(conversion_params)],
    container_path: Annotated[
        str,
        Query(
            max_length=FILE_PATH_MAX_LENGTH,
            description="Where the container sits, relative to the save root.",
        ),
    ],
    container: Annotated[
        UploadFile,
        File(description="The client's current card or volume at container_path."),
    ],
    device_id: DeviceIdWriteQuery = None,
    session_id: SessionIdQuery = None,
    optimistic: OptimisticQuery = True,
) -> Response:
    """Merge a save into the card or volume the client sent, changing only that game's saves, and return it."""
    if conversion.core is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A merge names the core it is for",
        )
    if not container_path or leaves_save_folder(container_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"container_path {container_path!r} leaves the save root",
        )
    content = await container.read(MEMORY_CARD_MAX_BYTES + 1)
    if len(content) > MEMORY_CARD_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"The container exceeds {MEMORY_CARD_MAX_BYTES} bytes",
        )

    device = resolve_device(request, device_id, Scope.DEVICES_READ)
    save = _readable_save_or_404(request, id)
    file_path = _stored_save_path(save)
    rom = _convertible_rom_or_400(save)
    if rom is None:
        _record_download(request, save, device, session_id, optimistic)
        return FileResponse(path=str(file_path), filename=save.file_name)

    restored = await _restore_for_core(
        request,
        save,
        rom,
        file_path,
        conversion.core,
        conversion,
        (container_path, content),
    )

    _record_download(request, save, device, session_id, optimistic)
    return _restored_response(restored, save)


@protected_route(
    router.post,
    "/{id}/downloaded",
    [Scope.DEVICES_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {"description": OWNED_SAVE_OR_DEVICE_NOT_FOUND}
    },
)
def confirm_download(
    request: Request,
    id: SaveIdPath,
    device_id: str = Body(..., embed=True),
    content_hash: str | None = Body(
        default=None,
        embed=True,
    ),
) -> SaveSchema:
    """Confirm a save was downloaded successfully."""
    save = owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )

    device = resolve_device(request, device_id)
    synced_at, server_hash = save.updated_at, save.content_hash
    served = db_device_save_sync_handler.get_sync(device_id=device_id, save_id=save.id)
    if served and served.last_sync_server_hash and not served.last_sync_hash:
        # The download recorded the version it served; the server may have moved since.
        synced_at, server_hash = served.last_synced_at, served.last_sync_server_hash
    elif content_hash != server_hash:
        # Without the served version, only a hash equal to the server's proves what the device holds.
        content_hash = server_hash = None
    db_device_save_sync_handler.upsert_sync(
        device_id=device_id,
        save_id=save.id,
        synced_at=synced_at,
        last_sync_hash=content_hash,
        last_sync_server_hash=server_hash,
    )
    db_device_handler.update_last_seen(device_id=device_id, user_id=request.user.id)

    return _build_save_schema(
        save, _syncs_for_save(save.id, device), device, request.user.id
    )


@protected_route(
    router.put,
    "/{id}",
    [Scope.ASSETS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The screenshot file name is not valid."
        },
        status.HTTP_403_FORBIDDEN: {"description": DEVICE_WRITE_FORBIDDEN},
        status.HTTP_404_NOT_FOUND: {"description": OWNED_SAVE_OR_DEVICE_NOT_FOUND},
        status.HTTP_409_CONFLICT: {
            "description": (
                "The request uploads a save file, and the save belongs to a sync"
                " channel."
            )
        },
        status.HTTP_413_CONTENT_TOO_LARGE: {"description": SAVE_FILE_TOO_LARGE},
    },
)
async def update_save(
    request: Request,
    id: SaveIdPath,
    device_id: DeviceIdWriteQuery = None,
    content_hash: ContentHashQuery = None,
    identity_id: Annotated[
        int | None,
        Query(
            description="Optional user identity to associate with this save; 0 clears it."
        ),
    ] = None,
    saveFile: UploadFile | None = SAVE_FILE_UPDATE,
    screenshotFile: UploadFile | None = SAVE_SCREENSHOT_UPDATE,
) -> SaveSchema:
    """Update a save file."""

    check_asset_upload_size(saveFile, "Save file")
    check_asset_upload_size(screenshotFile, "Screenshot file")
    check_upload_archive(saveFile, "Save file")

    device = resolve_device(request, device_id, Scope.DEVICES_WRITE)

    db_save = owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )

    sanitized_screenshot_filename = (
        sanitize_asset_filename(screenshotFile.filename, "screenshot")
        if screenshotFile and screenshotFile.filename
        else ""
    )

    rom = db_save.attached_rom
    identity = _identity_for_save_or_404(request, identity_id, rom)
    update_data: dict[str, Any] = {}
    if identity_id is not None:
        update_data["identity_id"] = identity.id if identity else None
    if saveFile:
        assert_backup(db_save)
        replaced_hash = await fs_asset_handler.unrecorded_hash(db_save)
        await fs_asset_handler.write_file(
            file=saveFile, path=db_save.file_path, filename=db_save.file_name
        )
        scanned_save = await scan_save(
            file_name=db_save.file_name,
            user=request.user,
            platform_fs_slug=rom.platform_fs_slug,
            rom_id=rom.id,
            emulator=db_save.emulator,
        )
        update_data["file_size_bytes"] = scanned_save.file_size_bytes
        update_data["content_hash"] = scanned_save.content_hash
        db_save = db_save_handler.update_save(
            db_save.id, update_data, replaced_hash=replaced_hash
        )
    elif update_data:
        db_save = db_save_handler.update_save(db_save.id, update_data, touch=False)

    if screenshotFile and sanitized_screenshot_filename:
        await store_screenshot(
            request.user,
            rom,
            screenshotFile,
            sanitized_screenshot_filename,
            is_public=db_save.is_public,
        )

    # Set the last played time for the current user
    rom_user = db_rom_handler.get_rom_user(rom.id, request.user.id)
    if not rom_user:
        rom_user = db_rom_handler.add_rom_user(rom.id, request.user.id)
    db_rom_handler.update_rom_user(
        rom_user.id, {"last_played": datetime.now(timezone.utc)}
    )

    if device:
        # A client hash is only a baseline when the save bytes came with it.
        client_hash = content_hash if saveFile else None
        _record_device_sync(device.id, db_save, request.user.id, client_hash)

    return _build_save_schema(
        db_save, _syncs_for_save(db_save.id, device), device, request.user.id
    )


@protected_route(
    router.put,
    "/{id}/visibility",
    [Scope.ASSETS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {"description": OWNED_SAVE_NOT_FOUND},
        status.HTTP_409_CONFLICT: {
            "description": "The save belongs to a sync channel."
        },
    },
)
def update_save_visibility(
    request: Request,
    id: SaveIdPath,
    is_public: Annotated[
        bool,
        Body(embed=True),
    ],
) -> SaveSchema:
    """Toggle a save's public/private visibility (owner only). A save a channel
    holds is shared with the channel."""
    save = owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )
    assert_backup(save)

    updated = db_save_handler.update_save(id, {"is_public": is_public}, touch=False)

    # Keep the auto-captured thumbnail's visibility in sync so a shared save
    # still renders its preview for other users.
    if save.screenshot:
        db_screenshot_handler.update_screenshot(
            save.screenshot.id, {"is_public": is_public}
        )

    # Sharing a save exposes it to every other user's `has_saves` filter.
    if save.rom_id is not None:
        refresh_affected_smart_collections([save.rom_id], membership_only=True)

    return _build_save_schema(updated, viewer_id=request.user.id)


@protected_route(
    router.put,
    "/{id}/favorite",
    [Scope.ASSETS_WRITE],
    responses={status.HTTP_404_NOT_FOUND: {"description": OWNED_SAVE_NOT_FOUND}},
)
def update_save_favorite(
    request: Request,
    id: SaveIdPath,
    is_favorite: Annotated[
        bool,
        Body(embed=True),
    ],
) -> SaveSchema:
    """Favorite a save, sorting it ahead of the rest (owner only)."""
    owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )

    return _build_save_schema(
        db_save_handler.update_save(id, {"is_favorite": is_favorite}, touch=False),
        viewer_id=request.user.id,
    )


@protected_route(
    router.put,
    "/{id}/labels",
    [Scope.ASSETS_WRITE],
    responses={status.HTTP_404_NOT_FOUND: {"description": OWNED_SAVE_NOT_FOUND}},
)
def update_save_labels(
    request: Request,
    id: SaveIdPath,
    labels: Annotated[
        list[str],
        Body(
            embed=True,
            description="The new list of labels. It replaces the existing labels.",
        ),
    ],
) -> SaveSchema:
    """Replace a save's free-text labels (owner only)."""
    owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )

    return _build_save_schema(
        db_save_handler.update_save(
            id, {"labels": normalize_asset_labels(labels)}, touch=False
        ),
        viewer_id=request.user.id,
    )


@protected_route(
    router.put,
    "/{id}/file-name",
    [Scope.ASSETS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "The new file name is not valid or has no name before the extension."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": (
                "The caller has no save with this ID that it can see, or the save's"
                " file is missing."
            )
        },
        status.HTTP_409_CONFLICT: {
            "description": (
                "Another save of the rom, or a screenshot that is not this save's,"
                " already has the new name."
            )
        },
    },
)
async def rename_save(
    request: Request,
    id: SaveIdPath,
    file_name: Annotated[
        str,
        Body(
            embed=True,
            max_length=FILE_NAME_MAX_LENGTH,
        ),
    ],
) -> SaveSchema:
    """Rename a save's file, its screenshot following along (owner only)."""
    save = owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )

    file_name = keep_broker_suffix(save.file_name, file_name)
    return _build_save_schema(
        await rename_asset(save, file_name), viewer_id=request.user.id
    )


@protected_route(
    router.post,
    "/delete",
    [Scope.ASSETS_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "The list of saves is empty."},
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no save that it can see with one of the given IDs."
        },
        status.HTTP_409_CONFLICT: {
            "description": "One of the saves belongs to a sync channel."
        },
    },
)
async def delete_saves(
    request: Request,
    saves: Annotated[
        list[int],
        Body(
            description="List of save ids to delete from database.",
            embed=True,
        ),
    ],
) -> list[int]:
    """Delete saves."""
    if not saves:
        error = "No saves were provided"
        log.error(error)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error)

    affected_rom_ids: set[int] = set()
    # Resolved up front, so a bad id fails the batch before anything is removed.
    owned = [
        owned_rom_asset_or_404(
            request,
            db_save_handler.get_save_by_id(save_id),
            f"Save with ID {save_id} not found",
        )
        for save_id in saves
    ]
    assert_backups(owned)
    for save in owned:
        affected_rom_ids.add(save.attached_rom_id)
        log.info(
            f"Deleting save {hl(save.file_name)} [{save.attached_rom.platform_slug}] from filesystem"
        )
        await remove_save(save)

    refresh_affected_smart_collections(list(affected_rom_ids), membership_only=True)

    return saves


@protected_route(
    router.post,
    "/{id}/track",
    [Scope.DEVICES_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {"description": OWNED_SAVE_OR_DEVICE_NOT_FOUND}
    },
)
def track_save(
    request: Request,
    id: SaveIdPath,
    device_id: str = Body(..., embed=True),
) -> SaveSchema:
    """Re-enable sync tracking for a save on a device."""
    save = owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )

    device = resolve_device(request, device_id)
    db_device_save_sync_handler.set_untracked(
        device_id=device_id, save_id=id, untracked=False
    )

    return _build_save_schema(
        save, _syncs_for_save(save.id, device), device, request.user.id
    )


@protected_route(
    router.post,
    "/{id}/untrack",
    [Scope.DEVICES_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {"description": OWNED_SAVE_OR_DEVICE_NOT_FOUND}
    },
)
def untrack_save(
    request: Request,
    id: SaveIdPath,
    device_id: str = Body(
        ...,
        embed=True,
    ),
) -> SaveSchema:
    """Disable sync tracking for a save on a device."""
    save = owned_rom_asset_or_404(
        request, db_save_handler.get_save_by_id(id), f"Save with ID {id} not found"
    )

    device = resolve_device(request, device_id)
    db_device_save_sync_handler.set_untracked(
        device_id=device_id, save_id=id, untracked=True
    )

    return _build_save_schema(
        save, _syncs_for_save(save.id, device), device, request.user.id
    )
