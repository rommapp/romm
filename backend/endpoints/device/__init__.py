import uuid
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import HTTPException, Request, Response, status
from pydantic import (
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)

from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from endpoints.responses.device import (
    ConsoleProbeResponse,
    DeviceCreateResponse,
    DeviceSchema,
)
from handler.auth.constants import Scope
from handler.auth.dependencies import assert_can_delete_own
from handler.database import (
    db_client_token_handler,
    db_device_handler,
    db_device_save_sync_handler,
)
from handler.device_install import device_install_handler
from handler.filesystem import get_fs_sync_handler
from handler.socket_handler import close_client_token_sockets
from handler.sync.push_pull.config import validated_sync_config
from handler.sync.push_pull.consoles import (
    CONSOLE_PROFILES,
    ConsoleClient,
    check_console_move,
    console_sync_config,
    is_console_address,
    probe_console,
    profile_of_client,
)
from logger.logger import log
from models.audit_event import AuditAction
from models.device import (
    DEVICE_IP_ADDRESS_MAX_LENGTH,
    DEVICE_LABEL_MAX_LENGTH,
    DEVICE_MAC_ADDRESS_MAX_LENGTH,
    DEVICE_NAME_MAX_LENGTH,
    Device,
    SyncMode,
)
from models.permission import PermEntity
from utils.auth import require_device, token_reaches_device
from utils.client_tokens import record_token_event
from utils.router import APIRouter

from .install import router as install_router

router = APIRouter(
    prefix="/devices",
    tags=["devices"],
)

router.include_router(install_router)

INVALID_SYNC_CONFIG = (
    "The device is in `push_pull` sync mode and its `sync_config` is missing or"
    " invalid, or it is a console (`client` of `ps3` or `ps4`) whose `ip_address`"
    " is not allowed or whose `sync_config` is not valid for it, or the request"
    " changes the `client` or `user_id` of a console that has synced saves."
)

DeviceName = Annotated[str, StringConstraints(max_length=DEVICE_NAME_MAX_LENGTH)]
DeviceLabel = Annotated[str, StringConstraints(max_length=DEVICE_LABEL_MAX_LENGTH)]
DeviceIpAddress = Annotated[
    str, StringConstraints(max_length=DEVICE_IP_ADDRESS_MAX_LENGTH)
]
DeviceMacAddress = Annotated[
    str, StringConstraints(max_length=DEVICE_MAC_ADDRESS_MAX_LENGTH)
]

# Flags a device reports about itself, such as {"remote_install": true}.
DeviceCapabilities = Annotated[
    dict[Annotated[str, StringConstraints(min_length=1, max_length=64)], StrictBool],
    Field(max_length=32),
]

# Changing any of these re-checks a push-pull device's settings.
_SYNC_FIELDS = frozenset({"client", "ip_address", "sync_mode", "sync_config"})


def _checked_sync_settings(
    client: str | None,
    ip_address: str | None,
    sync_mode: SyncMode | None,
    sync_config: dict[str, Any] | None,
) -> tuple[SyncMode | None, dict[str, Any] | None]:
    """The sync mode and `sync_config` a device is stored with (a console always push-pull), or a 400."""
    try:
        if console := profile_of_client(client):
            return SyncMode.PUSH_PULL, console_sync_config(
                console, ip_address, sync_config
            )
        if sync_mode == SyncMode.PUSH_PULL:
            return sync_mode, validated_sync_config(sync_config)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return sync_mode, sync_config


class DeviceCreatePayload(BaseModel):
    name: DeviceName | None = None
    platform: DeviceLabel | None = None
    client: DeviceLabel | None = None
    client_version: DeviceLabel | None = None
    ip_address: DeviceIpAddress | None = None
    mac_address: DeviceMacAddress | None = None
    hostname: DeviceName | None = None
    sync_mode: SyncMode | None = None
    sync_config: dict[str, Any] | None = None
    capabilities: DeviceCapabilities | None = None
    allow_existing: bool = True
    allow_duplicate: bool = False
    reset_syncs: bool = False

    @model_validator(mode="after")
    def _duplicate_disables_existing(self) -> "DeviceCreatePayload":
        if self.allow_duplicate:
            self.allow_existing = False
        return self


class DeviceUpdatePayload(BaseModel):
    name: DeviceName | None = None
    platform: DeviceLabel | None = None
    client: DeviceLabel | None = None
    client_version: DeviceLabel | None = None
    ip_address: DeviceIpAddress | None = None
    mac_address: DeviceMacAddress | None = None
    hostname: DeviceName | None = None
    sync_enabled: bool | None = None
    sync_mode: SyncMode | None = None
    sync_config: dict[str, Any] | None = None
    capabilities: DeviceCapabilities | None = None


@protected_route(
    router.post,
    "",
    [Scope.DEVICES_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": INVALID_SYNC_CONFIG},
        status.HTTP_409_CONFLICT: {
            "description": (
                "The caller already has a device with the same MAC address,"
                " hostname and platform, and neither `allow_existing` nor"
                " `allow_duplicate` is set."
            )
        },
    },
)
def register_device(
    request: Request,
    response: Response,
    payload: DeviceCreatePayload,
) -> DeviceCreateResponse:
    """Register a device and return its ID."""
    existing_device = None
    if not payload.allow_duplicate:
        existing_device = db_device_handler.get_device_by_fingerprint(
            user_id=request.user.id,
            mac_address=payload.mac_address,
            hostname=payload.hostname,
            platform=payload.platform,
        )
        if existing_device and not token_reaches_device(request, existing_device.id):
            existing_device = None

    if existing_device:
        if not payload.allow_existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": "device_exists",
                    "message": "A device with this fingerprint already exists",
                    "device_id": existing_device.id,
                },
            )

        if payload.reset_syncs:
            db_device_save_sync_handler.delete_syncs_for_device(
                device_id=existing_device.id
            )

        db_device_handler.update_last_seen(
            device_id=existing_device.id, user_id=request.user.id
        )
        if payload.capabilities is not None:
            db_device_handler.update_device(
                device_id=existing_device.id,
                user_id=request.user.id,
                data={"capabilities": payload.capabilities},
            )
        log.info(
            f"Returned existing device {existing_device.id} for user {request.user.username}"
        )

        response.status_code = status.HTTP_200_OK
        return DeviceCreateResponse(
            device_id=existing_device.id,
            name=existing_device.name,
            created_at=existing_device.created_at,
        )

    sync_mode, sync_config = _checked_sync_settings(
        payload.client, payload.ip_address, payload.sync_mode, payload.sync_config
    )
    response.status_code = status.HTTP_201_CREATED
    device_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    device = Device(
        id=device_id,
        user_id=request.user.id,
        name=payload.name,
        platform=payload.platform,
        client=payload.client,
        client_version=payload.client_version,
        ip_address=payload.ip_address,
        mac_address=payload.mac_address,
        hostname=payload.hostname,
        sync_mode=sync_mode,
        sync_config=sync_config,
        capabilities=payload.capabilities,
        last_seen=now,
    )

    db_device = db_device_handler.add_device(device)
    log.info(f"Registered device {device_id} for user {request.user.username}")

    # Auto-create sync folders for file_transfer devices
    if sync_mode == SyncMode.FILE_TRANSFER:
        try:
            get_fs_sync_handler().ensure_device_directories(device_id)
        except Exception:
            log.warning(f"Failed to create sync directories for device {device_id}")

    return DeviceCreateResponse(
        device_id=db_device.id,
        name=db_device.name,
        created_at=db_device.created_at,
    )


class ConsoleProbePayload(BaseModel):
    client: ConsoleClient = Field(description="The kind of console to test.")
    ip_address: str = Field(
        description=(
            "The console's address, which must be on the local network and in the"
            " server's `SYNC_CONSOLE_HOSTS`."
        )
    )
    ftp_port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description="The FTP port. If left out, the console's default port is used.",
    )


@protected_route(
    router.post,
    "/console-probe",
    [Scope.DEVICES_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "`ip_address` is not on the local network or not in the server's"
                " `SYNC_CONSOLE_HOSTS`."
            )
        }
    },
)
async def probe_console_device(
    request: Request, payload: ConsoleProbePayload
) -> ConsoleProbeResponse:
    """Check that a console's FTP server answers, and list its user profiles."""
    # The same allowlist as a console device, so a probe can't scan other hosts.
    if not is_console_address(payload.ip_address):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "The console's IP address must be on the local network and in the"
                " server's SYNC_CONSOLE_HOSTS"
            ),
        )
    profile = CONSOLE_PROFILES[payload.client]
    result = await probe_console(
        profile, payload.ip_address, payload.ftp_port or profile.default_ftp_port
    )
    return ConsoleProbeResponse.model_validate(result)


@protected_route(router.get, "", [Scope.DEVICES_READ])
def get_devices(request: Request) -> list[DeviceSchema]:
    """List the caller's devices that the client token has access to."""
    devices = db_device_handler.get_devices(user_id=request.user.id)
    return [
        DeviceSchema.model_validate(device)
        for device in devices
        if token_reaches_device(request, device.id)
    ]


@protected_route(
    router.get,
    "/{device_id}",
    [Scope.DEVICES_READ],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no device with this ID that it can see."
        }
    },
)
def get_device(request: Request, device_id: str) -> DeviceSchema:
    """Get one of the caller's devices."""
    device = require_device(request, device_id)
    return DeviceSchema.model_validate(device)


@protected_route(
    router.put,
    "/{device_id}",
    [Scope.DEVICES_WRITE],
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": INVALID_SYNC_CONFIG},
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no device with this ID that it can see."
        },
    },
)
def update_device(
    request: Request,
    device_id: str,
    payload: DeviceUpdatePayload,
) -> DeviceSchema:
    """Update a device. Fields left out of the request keep their current values."""
    current = require_device(request, device_id)
    device: Device | None = current

    update_data = payload.model_dump(exclude_unset=True)
    if _SYNC_FIELDS & update_data.keys():
        sync_mode, sync_config = _checked_sync_settings(
            update_data.get("client", current.client),
            update_data.get("ip_address", current.ip_address),
            update_data.get("sync_mode", current.sync_mode),
            update_data.get("sync_config", current.sync_config),
        )
        if sync_mode == SyncMode.PUSH_PULL:
            update_data["sync_mode"] = sync_mode
            update_data["sync_config"] = sync_config
        try:
            check_console_move(
                current, update_data.get("client", current.client), sync_config
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
    if update_data:
        device = db_device_handler.update_device(
            device_id=device_id,
            user_id=request.user.id,
            data=update_data,
        )

    return DeviceSchema.model_validate(device)


@protected_route(
    router.delete,
    "/{device_id}",
    [Scope.DEVICES_WRITE],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller's permissions don't include deleting devices."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no device with this ID that it can see."
        },
    },
)
async def delete_device(request: Request, device_id: str) -> None:
    """Delete a device and the client tokens bound to it."""
    require_device(request, device_id)
    assert_can_delete_own(request, PermEntity.DEVICES)

    tokens = db_client_token_handler.get_tokens_by_device(device_id)
    db_device_handler.delete_device(device_id=device_id, user_id=request.user.id)
    log.info(f"Deleted device {device_id} for user {request.user.username}")
    for token in tokens:
        record_token_event(request, AuditAction.CLIENT_TOKEN_REVOKE, token)
    await close_client_token_sockets([token.id for token in tokens])
    await device_install_handler.discard_for_device(device_id)
