import asyncio
from collections import Counter
from datetime import datetime
from typing import Annotated, Final

from fastapi import BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import Field

from decorators.auth import protected_route
from endpoints.play_sessions import MAX_BATCH_SIZE, PlaySessionEntry
from endpoints.responses.base import PAGE_QUERY, BaseModel, PageParams
from endpoints.responses.play_session import (
    PlaySessionIngestResponse,
    PlaySessionIngestResult,
)
from endpoints.responses.sync import (
    SyncCompleteResponse,
    SyncNegotiateResponse,
    SyncOperationSchema,
    SyncSessionSchema,
)
from endpoints.sockets.sync import emit_sync_conflict
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions, get_rom_visibility_filter
from handler.database import (
    db_deleted_asset_handler,
    db_device_handler,
    db_device_save_sync_handler,
    db_rom_handler,
    db_save_handler,
    db_sync_session_handler,
)
from handler.jobs.push_pull import (
    MAX_ACTIVE_SYNCS_PER_USER,
    TooManySyncs,
    enqueue_push_pull,
)
from handler.play_session_handler import ingest_play_sessions
from handler.sync.comparison import (
    ChannelPosition,
    compare_missing_server_save,
    compare_on_channel,
    compare_save_state,
    roms_to_check_for_removals,
)
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.queries import SlotHead
from logger.logger import log
from models.assets import Save
from models.deleted_asset import DeletedAsset
from models.device import SyncMode
from models.sync_session import SyncSession, SyncSessionStatus
from utils.auth import (
    require_device,
    require_token_device,
    token_device_id,
    token_reaches_device,
)
from utils.datetime import to_utc
from utils.router import APIRouter
from utils.validation import MAX_ROM_IDS_PER_QUERY, RomIdScope, ValueList

from .retroarch import router as retroarch_router

router = APIRouter(
    prefix="/sync",
    tags=["sync"],
)
router.include_router(retroarch_router)

# A hung broker must not pin the background task forever.
CONFLICT_NOTIFY_TIMEOUT_S = 2.0
# Every save a full device holds, sent at once.
MAX_SAVES_PER_NEGOTIATION: Final = 10_000
SYNC_SESSION_NOT_FOUND = "The caller has no sync session with this ID that it can see."


class ClientSaveState(BaseModel):
    rom_id: int
    """ID of the ROM this save belongs to."""
    file_name: str
    """Name of the save file on the client."""
    slot: str | None = None
    """The save slot name. Client and server saves pair on (rom_id, slot), so a stable name such as `autosave` keeps a save in sync across negotiations. A null slot marks an archival, manual-upload save that never pairs with a slotted server save, so it always negotiates as an `upload`, even when the server holds an identical file in a slot."""
    emulator: str | None = None
    """Emulator that produced the save, if known."""
    content_hash: str | None = None
    """Hash of the save contents, used to detect identical saves."""
    updated_at: datetime
    """Last-modified timestamp of the save on the client."""
    file_size_bytes: int
    """Size of the save file in bytes."""


class SyncNegotiatePayload(BaseModel):
    device_id: str | None = None
    """ID of the syncing device. Optional when the request uses a device-bound client token, in which case the device is inferred from the token."""
    saves: list[ClientSaveState] = Field(max_length=MAX_SAVES_PER_NEGOTIATION)
    """Current save state on the client."""
    rom_ids: RomIdScope = Field(
        default=None,
        description=(
            "IDs of the ROMs installed on the device. When provided, downloads "
            "are offered only for these ROMs (plus any ROM the client sent a "
            "save for) instead of the user's whole save library. This is a "
            "read-only scope: omitting a ROM never deletes or unlinks its "
            f"saves. At most {MAX_ROM_IDS_PER_QUERY} IDs per request."
        ),
    )
    restore_unlisted: bool = False
    """Whether to offer every current server save the client did not list as a download, even one this device already synced. Set it on a client that never deletes saves itself, such as a browser whose storage can be evicted, where a missing save was lost and not deleted."""
    emulators: ValueList[str] | None = None
    """Emulators whose saves this client can load. When provided, only server saves written by one of them are paired or offered, so a save from another emulator in the same slot is left alone."""
    cores: ValueList[str] | None = None
    """Libretro cores whose saves this client can load. A save from a snapshot client that recorded its core is only offered to clients that list that core. Other saves are matched by emulator."""


# Its own class so the OpenAPI schema keeps the name clients generate from.
class SyncPlaySessionEntry(PlaySessionEntry):
    pass


class SyncCompletePayload(BaseModel):
    operations_completed: int = 0
    operations_failed: int = 0
    play_sessions: list[SyncPlaySessionEntry] | None = Field(
        default=None, max_length=MAX_BATCH_SIZE
    )


async def _notify_conflicts(
    user_id: int,
    device_id: str,
    session_id: int,
    conflict_ops: list[SyncOperationSchema],
    rom_names: dict[int, str],
) -> None:
    """Emit one sync:conflict event per operation, within one deadline."""
    try:
        async with asyncio.timeout(CONFLICT_NOTIFY_TIMEOUT_S):
            for op in conflict_ops:
                await emit_sync_conflict(
                    user_id=user_id,
                    device_id=device_id,
                    session_id=session_id,
                    file_name=op.file_name,
                    rom_id=op.rom_id,
                    rom_name=rom_names[op.rom_id],
                    reason=op.reason,
                )
    except TimeoutError:
        log.warning(
            f"Gave up on {len(conflict_ops)} sync:conflict events "
            f"after {CONFLICT_NOTIFY_TIMEOUT_S}s"
        )


def _channel_positions(
    device_id: str, heads: dict[tuple[int, str | None], SlotHead]
) -> dict[tuple[int, str | None], ChannelPosition]:
    """Each channel-backed slot's history and what this device holds in it."""
    channel_ids = {head.channel_id for head in heads.values()}
    versions = db_snapshot_handler.channel_versions(channel_ids)
    bases = db_snapshot_handler.device_bases(device_id, channel_ids)
    return {
        key: ChannelPosition(
            current_id=head.snapshot_id,
            current_hash=head.save.content_hash,
            current_hashes=frozenset(versions[head.channel_id].currents),
            branch_hashes=frozenset(versions[head.channel_id].branches),
            device_base_id=bases.get(head.channel_id),
        )
        for key, head in heads.items()
    }


def _require_sync_session(request: Request, session_id: int) -> SyncSession:
    """The caller's sync session, a 404 when a bound token's other device ran it."""
    sync_session = db_sync_session_handler.get_session(
        session_id=session_id, user_id=request.user.id
    )
    if not sync_session or not token_reaches_device(request, sync_session.device_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Sync session with ID {session_id} not found",
        )
    return sync_session


@protected_route(
    router.post,
    "/negotiate",
    [Scope.ASSETS_READ, Scope.DEVICES_READ],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The payload has no `device_id` and the client token is not bound to"
                " a device, or sync is disabled for the device."
            )
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no device with this `device_id` that it can see."
        },
    },
)
def negotiate_sync(
    request: Request,
    payload: SyncNegotiatePayload,
    background_tasks: BackgroundTasks,
) -> SyncNegotiateResponse:
    """Negotiate sync operations between a client device and the server.

    The client sends its current save state, and the server returns a list of
    operations (upload, download, conflict, delete, no_op) to bring both sides
    in sync.

    A client that only holds part of the library can send `rom_ids` to scope the
    negotiation to the ROMs installed on the device, which keeps the response
    from listing downloads for ROMs it cannot play. The scope is read-only: a
    ROM left out is simply outside this negotiation, never a deletion signal.

    Saves are paired on (rom_id, slot). Clients that want a save to stay in sync
    should send a stable, non-null slot name (e.g. "autosave"). Null-slot saves
    are treated as archival, manual uploads: they are excluded from pairing, so a
    null-slot client save always negotiates as an "upload" even when an identical
    file (same content_hash) already exists on the server under a slot. This is
    intentional, since saves can be cloned across slots and null slots overlap
    with manual uploads.
    """
    device_id: str | None = payload.device_id or token_device_id(request)
    if not device_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "device_id is required (either in the request payload or "
                "implicit via a device-bound client token)"
            ),
        )

    device = require_device(request, device_id)

    if not device.sync_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sync is disabled for this device",
        )

    # A session belongs to the launch that negotiated it, not to the device,
    # which can have two games open at once. One nobody closes is left to the
    # scheduled cleanup rather than to the next negotiation.
    sync_session = db_sync_session_handler.create_session(
        device_id=device.id, user_id=request.user.id
    )

    operations: list[SyncOperationSchema] = []

    # Widen an explicit ROM scope with the ROMs the client sent saves for, so a
    # client save is never misread as an upload just because its ROM was omitted.
    rom_id_scope = (
        list({*payload.rom_ids, *(s.rom_id for s in payload.saves)})
        if payload.rom_ids is not None
        else None
    )

    # Pair on (rom_id, slot), keeping the newest row per slot: slot uploads are datetime-tagged (spec) so tagged filenames never equal the client's untagged name, and a slot accrues many rows over time. Null-slot rows stay archival-only.
    # A save on a hidden ROM negotiates as if the ROM didn't exist.
    visibility = get_rom_visibility_filter(request)
    server_saves = db_save_handler.get_saves(
        user_id=request.user.id,
        slot_not_null=True,
        rom_ids=rom_id_scope,
        visibility=visibility,
    )
    if payload.emulators is not None:
        server_saves = [s for s in server_saves if s.emulator in payload.emulators]
    hidden_rom_ids = db_rom_handler.get_hidden_rom_ids_among(
        [s.rom_id for s in payload.saves], visibility
    )
    server_save_map: dict[tuple[int, str | None], Save] = {}
    for save in server_saves:
        key = (save.attached_rom_id, save.slot)
        current = server_save_map.get(key)
        if current is None or to_utc(save.updated_at) > to_utc(current.updated_at):
            server_save_map[key] = save
    # Once a channel has a current, it is the slot's save, and its history decides.
    slot_keys = {(rom_id, slot) for rom_id, slot in server_save_map if slot}
    slot_keys |= {(s.rom_id, s.slot) for s in payload.saves if s.slot}
    slot_keys |= db_snapshot_handler.channel_slots(request.user.id, rom_id_scope)
    # A channel on a hidden ROM negotiates as if the ROM didn't exist.
    hidden_slot_rom_ids = db_rom_handler.get_hidden_rom_ids_among(
        [rom_id for rom_id, _ in slot_keys], visibility
    )
    slot_keys = {key for key in slot_keys if key[0] not in hidden_slot_rom_ids}
    heads: dict[tuple[int, str | None], SlotHead] = dict(
        db_snapshot_handler.slot_heads(
            request.user.id, slot_keys, payload.emulators, payload.cores
        ).items()
    )
    server_save_map.update({key: slot_head.save for key, slot_head in heads.items()})
    positions = _channel_positions(device.id, heads)

    deleted_map: dict[tuple[int, str | None], DeletedAsset] = {
        (record.rom_id, record.slot): record
        for record in db_deleted_asset_handler.get_deletions(
            user_id=request.user.id,
            rom_ids=roms_to_check_for_removals(payload.saves, server_save_map),
        )
        if record.rom_id not in hidden_rom_ids
    }

    # Only the newest row per slot is ever looked up, so superseded rows stay out.
    current_save_ids = [s.id for s in server_save_map.values()]
    device_syncs = db_device_save_sync_handler.get_syncs_for_device_and_saves(
        device_id=device.id, save_ids=current_save_ids
    )
    sync_by_save_id = {s.save_id: s for s in device_syncs}

    # Track which server saves were referenced by the client
    matched_server_save_ids: set[int] = set()
    # A client can list one save several times; recording it once is enough.
    recorded_save_ids: set[int] = set()

    # Process each client save
    for client_save in payload.saves:
        key = (client_save.rom_id, client_save.slot)
        server_save = server_save_map.get(key)
        # Without this the client offers a removed version back and the
        # deletion or rollback undoes itself.
        deletion = deleted_map.get(key)
        removed_at = deletion.removal_times() if deletion else {}

        if server_save is None:
            result = compare_missing_server_save(
                client_save.content_hash, client_save.updated_at, removed_at
            )
            operations.append(
                SyncOperationSchema(
                    action=result.action,
                    rom_id=client_save.rom_id,
                    save_id=None,
                    file_name=client_save.file_name,
                    slot=client_save.slot,
                    emulator=client_save.emulator,
                    reason=result.reason,
                )
            )
            continue

        matched_server_save_ids.add(server_save.id)
        device_sync = sync_by_save_id.get(server_save.id)

        # Skip untracked saves
        if device_sync and device_sync.is_untracked:
            operations.append(
                SyncOperationSchema(
                    action="no_op",
                    rom_id=server_save.attached_rom_id,
                    save_id=server_save.id,
                    file_name=server_save.file_name,
                    slot=client_save.slot,
                    emulator=server_save.emulator,
                    reason="Save is untracked on this device",
                )
            )
            continue

        head = heads.get(key)
        position = positions.get(key)
        server_updated_at = head.current_since if head else server_save.updated_at
        result = (
            compare_on_channel(
                client_hash=client_save.content_hash,
                client_updated_at=client_save.updated_at,
                position=position,
                removed_at=removed_at,
            )
            if position
            else None
        ) or compare_save_state(
            client_hash=client_save.content_hash,
            client_updated_at=client_save.updated_at,
            server_hash=server_save.content_hash,
            server_updated_at=server_save.updated_at,
            device_last_synced_at=device_sync.last_synced_at if device_sync else None,
            device_last_sync_hash=device_sync.last_sync_hash if device_sync else None,
            device_last_sync_server_hash=(
                device_sync.last_sync_server_hash if device_sync else None
            ),
            removed_at=removed_at,
        )
        if (
            result.action == "no_op"
            and client_save.content_hash == server_save.content_hash
            and server_save.id not in recorded_save_ids
        ):
            recorded_save_ids.add(server_save.id)
            db_device_save_sync_handler.record_identical_content(
                device.id,
                server_save.id,
                server_save.content_hash,
                synced_at=server_save.updated_at,
            )
            if head:
                db_snapshot_handler.record_device_base(
                    device.id, head.channel_id, head.snapshot_id
                )

        operations.append(
            SyncOperationSchema(
                action=result.action,
                rom_id=server_save.attached_rom_id,
                save_id=server_save.id,
                file_name=server_save.file_name,
                slot=client_save.slot,
                emulator=server_save.emulator,
                reason=result.reason,
                server_updated_at=server_updated_at,
                server_content_hash=server_save.content_hash,
            )
        )

    # Check for current saves the client didn't mention (superseded older rows per slot are history, not downloads)
    for key, save in server_save_map.items():
        if save.id in matched_server_save_ids:
            continue

        device_sync = sync_by_save_id.get(save.id)

        # Skip untracked saves
        if device_sync and device_sync.is_untracked:
            continue

        head = heads.get(key)
        position = positions.get(key)
        if position and position.device_base_id is not None:
            # The device held this current and no longer lists it: it deleted it.
            if position.device_holds_current and not payload.restore_unlisted:
                continue
            reason = (
                "Server save updated since last sync, not present on client"
                if not position.device_holds_current
                else "Save exists on server but not on client"
            )
        elif device_sync:
            # If device has synced this save before and the save hasn't changed,
            # the client intentionally deleted it - treat as no_op
            if (
                to_utc(save.updated_at) <= to_utc(device_sync.last_synced_at)
                and not payload.restore_unlisted
            ):
                continue
            reason = "Server save updated since last sync, not present on client"
        else:
            reason = "Save exists on server but not on client"

        operations.append(
            SyncOperationSchema(
                action="download",
                rom_id=save.attached_rom_id,
                save_id=save.id,
                file_name=save.file_name,
                slot=key[1],
                emulator=save.emulator,
                reason=reason,
                server_updated_at=head.current_since if head else save.updated_at,
                server_content_hash=save.content_hash,
            )
        )

    # Update session with operation counts
    counts = Counter(op.action for op in operations)

    db_sync_session_handler.update_session(
        session_id=sync_session.id,
        data={
            "status": SyncSessionStatus.IN_PROGRESS,
            "operations_planned": len(operations) - counts["no_op"],
        },
    )

    # Update device last_seen
    db_device_handler.update_last_seen(device_id=device.id, user_id=request.user.id)

    log.info(
        f"Sync negotiation for device {device.id}: "
        f"{counts['upload']} uploads, {counts['download']} downloads, "
        f"{counts['conflict']} conflicts, {counts['delete']} deletions, "
        f"{counts['no_op']} no-ops"
    )

    # Sent after the response on the app's loop, so a slow broker never holds
    # up the client and the shared socket manager stays on one loop.
    conflict_ops = [op for op in operations if op.action == "conflict"]
    if conflict_ops:
        background_tasks.add_task(
            _notify_conflicts,
            user_id=request.user.id,
            device_id=device.id,
            session_id=sync_session.id,
            conflict_ops=conflict_ops,
            rom_names={
                save.attached_rom_id: save.attached_rom.name
                or save.attached_rom.fs_name
                for save in server_save_map.values()
            },
        )

    return SyncNegotiateResponse(
        session_id=sync_session.id,
        operations=operations,
        total_upload=counts["upload"],
        total_download=counts["download"],
        total_conflict=counts["conflict"],
        total_no_op=counts["no_op"],
        total_delete=counts["delete"],
    )


@protected_route(
    router.post,
    "/sessions/{session_id}/complete",
    [Scope.DEVICES_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The sync session is already completed, cancelled or failed."
            )
        },
        status.HTTP_403_FORBIDDEN: {
            "description": (
                "The payload has play sessions, and the caller lacks the"
                " `roms.user.write` scope."
            )
        },
        status.HTTP_404_NOT_FOUND: {"description": SYNC_SESSION_NOT_FOUND},
    },
)
def complete_sync_session(
    request: Request,
    session_id: int,
    payload: SyncCompletePayload,
) -> SyncCompleteResponse:
    """Mark a sync session as completed, optionally ingesting play sessions."""
    if payload.play_sessions:
        if Scope.ROMS_USER_WRITE not in request.auth.scopes:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden"
            )

    sync_session = _require_sync_session(request, session_id)

    # A session the cleanup expired can still be completed: its counts and the
    # play sessions the client carries are worth more than the guess that
    # nobody would ever report them. One closed on purpose is refused.
    completed = db_sync_session_handler.complete_session(
        session_id=session_id,
        operations_completed=payload.operations_completed,
        operations_failed=payload.operations_failed,
    )
    if completed is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Session is already {sync_session.status}",
        )

    log.info(
        f"Sync session {session_id} completed: "
        f"{payload.operations_completed} succeeded, {payload.operations_failed} failed"
    )

    play_session_ingest = None
    if payload.play_sessions:
        summary = ingest_play_sessions(
            user_id=request.user.id,
            username=request.user.username,
            perms=get_permissions(request),
            entries=[
                {
                    "rom_id": s.rom_id,
                    "save_slot": s.save_slot,
                    "start_time": s.start_time,
                    "end_time": s.end_time,
                    "duration_ms": s.duration_ms,
                }
                for s in payload.play_sessions
            ],
            device_id=sync_session.device_id,
        )
        play_session_ingest = PlaySessionIngestResponse(
            results=[
                PlaySessionIngestResult(
                    index=r["index"],
                    status=r["status"],
                    id=r.get("id"),
                    detail=r.get("detail"),
                )
                for r in summary["results"]
            ],
            created_count=summary["created_count"],
            skipped_count=summary["skipped_count"],
        )

    return SyncCompleteResponse(
        session=SyncSessionSchema.model_validate(completed),
        play_session_ingest=play_session_ingest,
    )


@protected_route(
    router.get,
    "/sessions",
    [Scope.DEVICES_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The client token is bound to a device other than `device_id`."
        }
    },
)
def get_sync_sessions(
    request: Request,
    page: Annotated[PageParams, Depends(PAGE_QUERY)],
    device_id: str | None = None,
) -> list[SyncSessionSchema]:
    """List sync sessions for the current user, or only its device's for a device-bound client token."""
    if device_id is not None:
        require_token_device(request, device_id)
    sessions = db_sync_session_handler.get_sessions(
        user_id=request.user.id,
        device_id=device_id or token_device_id(request),
        limit=page.limit,
        offset=page.offset,
    )
    return [SyncSessionSchema.model_validate(s) for s in sessions]


@protected_route(
    router.get,
    "/sessions/{session_id}",
    [Scope.DEVICES_READ],
    responses={status.HTTP_404_NOT_FOUND: {"description": SYNC_SESSION_NOT_FOUND}},
)
def get_sync_session(
    request: Request,
    session_id: int,
) -> SyncSessionSchema:
    """Get a specific sync session."""
    return SyncSessionSchema.model_validate(_require_sync_session(request, session_id))


# --- Push-Pull Mode Endpoints ---


@protected_route(
    router.post,
    "/devices/{device_id}/push-pull",
    [Scope.DEVICES_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The device is not in `push_pull` sync mode, or sync is disabled for"
                " it."
            )
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no device with this ID that it can see."
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "description": "The caller has too many syncs of other devices open."
        },
    },
)
async def trigger_push_pull(
    request: Request,
    device_id: str,
) -> SyncSessionSchema:
    """Manually trigger a push-pull sync for a specific device.

    While a sync of the device is waiting or running, its session is returned.
    """
    device = require_device(request, device_id)

    if device.sync_mode != SyncMode.PUSH_PULL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Device is not in push_pull sync mode",
        )

    if not device.sync_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sync is disabled for this device",
        )

    try:
        sync_session = await enqueue_push_pull(device)
    except TooManySyncs as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Only {MAX_ACTIVE_SYNCS_PER_USER} syncs can be open at once."
                " Try again when one of them ends."
            ),
        ) from exc
    return SyncSessionSchema.model_validate(sync_session)
