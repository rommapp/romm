import uuid
from typing import Annotated

from fastapi import HTTPException, Query, Request, status
from pydantic import Field

from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from handler.auth.constants import Scope
from handler.auth.dependencies import assert_can_delete_own
from islands.snapshots import retention
from islands.snapshots.db import db_snapshot_handler
from islands.snapshots.endpoints.snapshots import (
    FEED_DEVICE_DESCRIPTION,
    ChannelKeyPayload,
    channel_key_target,
    channels_on_keys,
    readable_channel,
    readable_channel_or_404,
    request_device,
    required_device,
)
from islands.snapshots.responses import (
    ChannelSchema,
    build_channel_schema,
    build_channel_schemas,
)
from models.channel import CHANNEL_LABEL_MAX_LENGTH, Channel
from models.permission import PermEntity
from utils.router import APIRouter
from utils.validation import QueryValues

router = APIRouter(prefix="/channels", tags=["channels"])

Label = Annotated[str, Field(min_length=1, max_length=CHANNEL_LABEL_MAX_LENGTH)]


class ChannelCreatePayload(ChannelKeyPayload):
    label: Label
    # A client may mint the id itself, so a channel it made offline keeps it.
    id: uuid.UUID | None = None


class ChannelUpdatePayload(BaseModel):
    label: Label | None = None
    is_public: bool | None = None


class ChannelAttachPayload(ChannelKeyPayload):
    pass


@protected_route(
    router.get,
    "",
    [Scope.ASSETS_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": (
                "The `device_id` is not the client token's device, and the caller"
                " lacks the `devices.write` scope."
            )
        },
        status.HTTP_404_NOT_FOUND: {
            "description": (
                "No rom file the caller can see has the ID in `rom_file_id`, no"
                " physical game the caller can see has the ID in `rom_id`, no"
                " channel the caller can read has the ID in `channel_id`, or the caller"
                " has no device with the ID in `device_id`."
            )
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "A game in `rom_id` is not a physical game, so name one of its files"
                " in `rom_file_id`."
            )
        },
    },
)
def get_channels(
    request: Request,
    rom_file_id: Annotated[
        QueryValues[int],
        Query(
            description=(
                "The ID of a rom file whose channels to list. Any file of a"
                " multi-disc game lists the whole game's channels. Repeat the"
                " parameter for several files. A file that is unknown or hidden"
                " returns 404."
            )
        ),
    ] = None,
    rom_id: Annotated[
        QueryValues[int],
        Query(
            description=(
                "The ID of a physical game whose channels to list. A physical game"
                " has no files. Repeat the parameter for several games. A game that"
                " is unknown or hidden returns 404, and one that is not physical"
                " returns 422."
            )
        ),
    ] = None,
    channel_id: Annotated[
        QueryValues[uuid.UUID],
        Query(
            description=(
                "The ID of a channel to include. Repeat the parameter for"
                " several channels. A channel you cannot read returns 404."
            )
        ),
    ] = None,
    detached_platform_id: Annotated[
        int | None,
        Query(description="Your channels on this platform whose ROM was removed."),
    ] = None,
    device_id: Annotated[str | None, Query(description=FEED_DEVICE_DESCRIPTION)] = None,
) -> list[ChannelSchema]:
    """List your channels on the given files and physical games, including empty ones, and the public channels given in `channel_id`, each with its current snapshot or null."""
    viewer = request.user
    device = request_device(request, device_id)
    channels: dict[uuid.UUID, Channel] = {}
    fed = channels_on_keys(request, rom_file_id or [], rom_id or [], channel_id or [])
    if detached_platform_id is not None:
        for channel in db_snapshot_handler.get_detached_channels(
            viewer.id, detached_platform_id
        ):
            if readable_channel(request, channel):
                channels[channel.id] = channel
    channels.update(fed)
    if device is not None:
        db_snapshot_handler.record_device_seen(
            device.id, {c.id: c.current_snapshot_id for c in fed.values()}
        )
    return build_channel_schemas(list(channels.values()), viewer)


@protected_route(
    router.post,
    "",
    [Scope.ASSETS_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": (
                "No rom file the caller can see has the ID in `rom_file_id`, or no"
                " physical game the caller can see has the ID in `rom_id`."
            )
        },
        status.HTTP_409_CONFLICT: {
            "description": "A channel with the requested `id` already exists."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "The game in `rom_id` is not a physical game, so name one of its files"
                " in `rom_file_id`."
            )
        },
    },
)
def create_channel(request: Request, payload: ChannelCreatePayload) -> ChannelSchema:
    """Create an empty channel on a ROM file or a physical game. A device's
    first push to an unknown channel ID also creates it, but creating it first
    is recommended."""
    viewer = request.user
    target = channel_key_target(request, payload.rom_file_id, payload.rom_id)
    if payload.id is not None and db_snapshot_handler.get_channel(payload.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="That channel id is taken"
        )
    channel = target.key.new_channel(
        viewer.id, target.rom.id, target.rom.platform_id, payload.label, id=payload.id
    )
    return build_channel_schema(db_snapshot_handler.add_channel(channel), viewer)


@protected_route(
    router.patch,
    "/{id}",
    [Scope.ASSETS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "No channel the caller owns and can see has this ID."
        }
    },
)
def update_channel(
    request: Request,
    id: uuid.UUID,
    payload: ChannelUpdatePayload,
) -> ChannelSchema:
    """Rename a channel or open it to every user. Owner only."""
    channel = readable_channel_or_404(request, id, owner_only=True)
    changes = payload.model_dump(exclude_none=True)
    if changes:
        channel = db_snapshot_handler.update_channel(channel.id, changes)
    return build_channel_schema(channel, request.user)


@protected_route(
    router.post,
    "/{id}/attach",
    [Scope.ASSETS_WRITE],
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": (
                "No channel the caller owns and can see has this ID, no rom file"
                " the caller can see has the ID in `rom_file_id`, or no physical"
                " game the caller can see has the ID in `rom_id`."
            )
        },
        status.HTTP_409_CONFLICT: {
            "description": "The channel is already attached to a rom."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "The game and the channel are on different platforms, or the game in"
                " `rom_id` is not a physical game, so name one of its files in"
                " `rom_file_id`."
            )
        },
    },
)
def attach_channel(
    request: Request,
    id: uuid.UUID,
    payload: ChannelAttachPayload,
) -> ChannelSchema:
    """Attach a channel whose ROM was removed to a file or physical game of the
    same platform. Owner only."""
    channel = readable_channel_or_404(request, id, owner_only=True)
    if channel.rom_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The channel is already attached to a ROM",
        )
    target = channel_key_target(request, payload.rom_file_id, payload.rom_id)
    if target.rom.platform_id != channel.platform_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The game and the channel are on different platforms",
        )
    attached = db_snapshot_handler.attach_channel(channel.id, target.rom.id, target.key)
    return build_channel_schema(attached, request.user)


@protected_route(
    router.delete,
    "/{id}/held",
    [Scope.ASSETS_READ],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "The request has no `device_id`, and the client token is not bound"
                " to a device."
            )
        },
        status.HTTP_403_FORBIDDEN: {
            "description": (
                "The `device_id` is not the client token's device, and the caller"
                " lacks the `devices.write` scope."
            )
        },
        status.HTTP_404_NOT_FOUND: {
            "description": (
                "No channel the caller can read has this ID, or the caller has no"
                " device with the ID in `device_id`."
            )
        },
    },
)
def clear_held(
    request: Request,
    id: uuid.UUID,
    device_id: Annotated[
        str | None,
        Query(
            description="The device to clear, which requires `devices.write`. Defaults to the client token's device."
        ),
    ] = None,
) -> None:
    """Forget what the device holds in the channel and the current it knows,
    so its next push without `expected_current_id` expects its parent."""
    device = required_device(request, device_id)
    channel = readable_channel_or_404(request, id)
    db_snapshot_handler.clear_device_sync(device.id, channel.id)


@protected_route(
    router.delete,
    "/{id}",
    [Scope.ASSETS_WRITE],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "The caller's permissions don't include deleting saves and states."
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "No channel the caller owns and can see has this ID."
        },
    },
)
async def delete_channel(
    request: Request,
    id: uuid.UUID,
) -> None:
    """Delete a channel. Its current and pinned snapshots stay as archival backups,
    except on a detached channel, whose ROM is gone, which keeps nothing."""
    channel = readable_channel_or_404(request, id, owner_only=True)
    assert_can_delete_own(request, PermEntity.ASSETS)
    released = db_snapshot_handler.delete_channel(channel.id)
    await retention.discard_content(released)
