from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request, status
from pydantic import Field, model_validator

from decorators.auth import protected_route
from endpoints.responses.base import PAGE_QUERY, BaseModel, PageParams
from endpoints.responses.play_session import (
    PlaySessionIngestResponse,
    PlaySessionIngestResult,
    PlaySessionSchema,
)
from handler.auth.constants import Scope
from handler.auth.dependencies import get_permissions
from handler.database import db_play_session_handler
from handler.play_session_handler import ingest_play_sessions as _ingest
from logger.logger import log
from utils.auth import require_token_device, token_device_id
from utils.router import APIRouter

router = APIRouter(
    prefix="/play-sessions",
    tags=["play-sessions"],
)

MAX_BATCH_SIZE = 100


def assert_batch_size(count: int) -> None:
    if count > MAX_BATCH_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Batch size exceeds maximum of {MAX_BATCH_SIZE}",
        )


class PlaySessionEntry(BaseModel):
    rom_id: int | None = None
    save_slot: str | None = None
    start_time: datetime
    end_time: datetime
    duration_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_times(self) -> "PlaySessionEntry":
        self.start_time = self.start_time.replace(microsecond=0)
        self.end_time = self.end_time.replace(microsecond=0)
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        return self


class PlaySessionIngestPayload(BaseModel):
    device_id: str | None = None
    # Checked in the route, which answers an oversized batch with a 400.
    sessions: list[PlaySessionEntry] = Field(
        json_schema_extra={"maxItems": MAX_BATCH_SIZE}
    )


@protected_route(
    router.post,
    "",
    [Scope.ROMS_USER_WRITE],
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                f"The batch has no sessions or more than {MAX_BATCH_SIZE} of them."
            )
        },
        status.HTTP_404_NOT_FOUND: {
            "description": "The client token is bound to a device other than `device_id`."
        },
    },
)
def ingest_play_sessions(
    request: Request,
    payload: PlaySessionIngestPayload,
) -> PlaySessionIngestResponse:
    """Record a batch of play sessions reported by a client. The sessions are recorded for the payload's `device_id`, or for the client token's device when it is not set."""
    if not payload.sessions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload must contain at least one session",
        )
    assert_batch_size(len(payload.sessions))

    if payload.device_id:
        require_token_device(request, payload.device_id)
    device_id = payload.device_id or token_device_id(request)

    summary = _ingest(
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
            for s in payload.sessions
        ],
        device_id=device_id,
    )

    return PlaySessionIngestResponse(
        results=[
            PlaySessionIngestResult(
                index=r.get("index"),
                status=r.get("status"),
                id=r.get("id"),
                detail=r.get("detail"),
            )
            for r in summary["results"]
        ],
        created_count=summary["created_count"],
        skipped_count=summary["skipped_count"],
    )


@protected_route(
    router.get,
    "",
    [Scope.ROMS_USER_READ],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": (
                "The request does not set `device_id` to the client token's own"
                " device, and the caller lacks the `devices.read` scope."
            )
        }
    },
)
def get_play_sessions(
    request: Request,
    page: Annotated[PageParams, Depends(PAGE_QUERY)],
    rom_id: int | None = None,
    device_id: str | None = None,
    start_after: Annotated[
        datetime | None,
        Query(
            description=(
                "Only sessions that started at or after this time. When this or"
                " `end_before` is set, `limit` is ignored and every match after"
                " `offset` is returned."
            )
        ),
    ] = None,
    end_before: Annotated[
        datetime | None,
        Query(
            description=(
                "Only sessions that started at or before this time. The end time"
                " of a session is not considered."
            )
        ),
    ] = None,
) -> list[PlaySessionSchema]:
    """List the caller's play sessions. A client may read its own device's sessions with `roms.user.read`; any other device needs `devices.read`."""
    # A device-bound client may read its own device with roms.user.read alone.
    if (
        device_id is None or device_id != token_device_id(request)
    ) and Scope.DEVICES_READ not in request.auth.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
    sessions = db_play_session_handler.get_sessions(
        user_id=request.user.id,
        rom_id=rom_id,
        device_id=device_id,
        start_after=start_after,
        end_before=end_before,
        limit=page.limit if start_after is None and end_before is None else None,
        offset=page.offset,
        visibility=get_permissions(request).rom_visibility,
    )
    return [PlaySessionSchema.model_validate(s) for s in sessions]


@protected_route(
    router.delete,
    "/{session_id}",
    [Scope.ROMS_USER_WRITE],
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "The caller has no play session with this ID on a rom it can see."
        }
    },
)
def delete_play_session(
    request: Request,
    session_id: int,
) -> None:
    """Delete one of the caller's play sessions."""
    deleted = db_play_session_handler.delete_session(
        session_id=session_id,
        user_id=request.user.id,
        visibility=get_permissions(request).rom_visibility,
    )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Play session {session_id} not found",
        )
    log.info(f"Deleted play session {session_id} for user {request.user.username}")
